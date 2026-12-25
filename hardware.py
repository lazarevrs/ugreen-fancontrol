"""Hardware I/O: IT8613E chip via /dev/port and hwmon temperature sensing."""

import glob
import os
from config import HWMON_ROOT, BASE


def read_text(path):
    """Read and strip text from a file, returning empty string on error."""
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


class Chip:
    """Direct access to IT8613E fan control chip."""

    def __init__(self):
        self.fd = os.open("/dev/port", os.O_RDWR)
        if self.read(0x58) != 0x90:
            import sys

            sys.exit("Chip IT8613E at address 0x0a30 not responding, nothing to change")

    def read(self, reg):
        """Read a byte from the chip register."""
        os.pwrite(self.fd, bytes([reg]), BASE + 5)
        return os.pread(self.fd, 1, BASE + 6)[0]

    def write(self, reg, value):
        """Write a byte to the chip register."""
        os.pwrite(self.fd, bytes([reg]), BASE + 5)
        os.pwrite(self.fd, bytes([value]), BASE + 6)

    def set_pwm(self, fan, value):
        """Set PWM duty cycle for a fan, disabling auto-mode if active."""
        ctrl = self.read(fan["ctrl"])
        if ctrl & 0x80:  # disable auto-mode
            self.write(fan["ctrl"], ctrl & 0x7F)
        self.write(fan["duty"], value)

    def rpm(self, fan):
        """Read fan RPM from tachometer registers."""
        count = self.read(fan["lo"]) | self.read(fan["hi"]) << 8
        return 0 if count in (0, 0x0FFF, 0xFFFF) else 1350000 // (2 * count)


def devices():
    """Discover disks and RAM temperature from hwmon interfaces.

    Returns sorted list of disks with name, temp, kind, and model,
    plus RAM temperature if available.
    """
    disks, ram = [], None
    for d in glob.glob(os.path.join(HWMON_ROOT, "hwmon*")):
        name = read_text(os.path.join(d, "name"))
        raw = read_text(os.path.join(d, "temp1_input"))
        if not raw.lstrip("-").isdigit():
            continue
        t = int(raw) / 1000
        if name == "spd5118":
            ram = max(t, ram or 0)
        elif name in ("drivetemp", "nvme"):
            dev = os.path.join(d, "device")
            if name == "drivetemp":
                block = glob.glob(os.path.join(dev, "block", "*"))
                disk = os.path.basename(block[0]) if block else os.path.basename(d)
            else:
                disk = os.path.basename(os.path.realpath(dev))
            disks.append(
                {
                    "name": disk,
                    "temp": t,
                    "kind": "hdd" if name == "drivetemp" else "nvme",
                    "model": read_text(os.path.join(dev, "model")),
                }
            )
    return sorted(disks, key=lambda x: (x["kind"], x["name"])), ram


def temperatures():
    """Read current temperatures from hwmon and coretemp interfaces.

    Returns dict mapping source name (cpu, hdd, nvme, nic) to temperature in °C.
    """
    result = {}
    for d in glob.glob(os.path.join(HWMON_ROOT, "hwmon*")):
        try:
            with open(os.path.join(d, "name")) as f:
                name = f.read().strip()
        except OSError:
            continue

        if name == "coretemp":
            group, pattern = "cpu", "temp*_input"
        elif name in ("drivetemp", "nvme"):
            group = "hdd" if name == "drivetemp" else "nvme"
            pattern = "temp1_input"
        elif name.startswith("enp"):
            group = "nic"
            pattern = "temp*_input"
        else:
            continue

        for path in glob.glob(os.path.join(d, pattern)):
            try:
                with open(path) as f:
                    t = int(f.read()) / 1000
            except (OSError, ValueError):
                continue
            if 0 < t < 120:
                result[group] = max(t, result.get(group, 0))
    return result
