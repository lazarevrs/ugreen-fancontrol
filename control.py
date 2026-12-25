"""Fan control logic: curves, modes, persisted state and main loop."""

import fcntl
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque

from config import (
    INTERVAL,
    HYST,
    SAFE_PWM,
    CURVES,
    CRITICAL,
    FANS,
    MODE_FILE,
    CUSTOM_FILE,
    HISTORY_FILE,
    LOCK_FILE,
    LOG_LEVEL,
    LOG_FORMAT,
    LOG_DATE_FORMAT,
    MIN_PCT,
    MODES,
)
from hardware import Chip, devices, temperatures

log = logging.getLogger(__name__)

# Global state shared with the HTTP API
state = {
    "temps": {},
    "fans": [],
    "disks": [],
    "ram": None,
    "mode": "quiet",
    "updated": 0,
}
history = deque(maxlen=2880)  # one entry every 30 seconds = 24 hours
manual = {}  # fan id -> power %, only until restart
mode = "quiet"
wake = threading.Event()


def setup_logging(level=LOG_LEVEL):
    """Configure root logging to stdout (systemd journal captures it)."""
    logging.basicConfig(
        stream=sys.stdout,
        level=getattr(logging, str(level).upper(), logging.INFO),
        format=LOG_FORMAT,
        datefmt=LOG_DATE_FORMAT,
    )


def save_json(path, data):
    """Save JSON data to file atomically using tmp + rename."""
    try:
        with open(path + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(path + ".tmp", path)
    except OSError as e:
        log.error("Not saved %s: %s", path, e)


def check_points(points):
    """Validate curve points: increasing temperature, power non-decreasing, 2-8 points.

    Each point is [temperature °C, power %].
    """
    if not isinstance(points, list) or not 2 <= len(points) <= 8:
        raise ValueError("need 2 to 8 points")
    result, last_t, last_p = [], 19, MIN_PCT
    for t, p in points:
        t, p = int(t), int(p)
        if not (last_t < t <= 100 and last_p <= p <= 100):
            raise ValueError("temperature must rise, power must not drop")
        result.append([t, p])
        last_t, last_p = t, p
    return result


def to_pwm(points):
    """Convert [°C, %] points to [°C, PWM 0..255] points."""
    return [(t, round(p * 255 / 100)) for t, p in points]


def to_pct(points):
    """Convert [°C, PWM 0..255] points to [°C, %] points."""
    return [[t, round(p * 100 / 255)] for t, p in points]


def curve(points, t):
    """Lookup PWM value for temperature using piecewise linear interpolation.

    points: sorted list of [°C, PWM] pairs
    t: temperature in °C
    """
    if t <= points[0][0]:
        return points[0][1]
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        if t <= t1:
            return round(p0 + (p1 - p0) * (t - t0) / (t1 - t0))
    return points[-1][1]


def emergency(groups, temps):
    """Check for missing main sensor or overheating.

    groups: expected source groups (e.g. ("cpu",) or ("hdd", "nvme", "nic"))
    temps: dict of current temperatures
    Returns True if emergency condition met.
    """
    if groups[0] not in temps:
        return True
    return any(temps.get(g, 0) >= CRITICAL[g] for g in groups)


def target(groups, temps, current, curves):
    """Calculate target PWM for a fan given temperature readings.

    If emergency condition: return 255 (100% PWM).
    Otherwise use curve interpolation with hysteresis.
    """
    if emergency(groups, temps):
        return 255
    known = [g for g in groups if g in temps]
    if not known:
        return 255
    up = max(curve(curves[g], temps[g]) for g in known)
    down = max(curve(curves[g], temps[g] + HYST) for g in known)
    if current is None or up > current:
        return up
    return min(current, down)


def load_mode():
    """Load the saved mode from mode.txt, defaulting to 'quiet'."""
    try:
        with open(MODE_FILE) as f:
            saved = f.read().strip()
    except OSError:
        return "quiet"
    return saved if saved in MODES else "quiet"


def set_mode(value):
    """Set the active mode, save to file, and wake the main loop."""
    global mode
    mode = value
    try:
        with open(MODE_FILE, "w") as f:
            f.write(value)
    except OSError as e:
        log.error("Mode not saved: %s", e)
    wake.set()
    log.info("mode: %s", value)


def load_custom():
    """Load custom curves from curves.json and add to MODES."""
    try:
        with open(CUSTOM_FILE) as f:
            saved = json.load(f)
        MODES["custom"] = {k: to_pwm(check_points(saved[k])) for k in ("cpu", "hdd")}
    except (OSError, ValueError, KeyError, TypeError):
        MODES["custom"] = {}  # not yet saved, equals quiet


def load_history():
    """Load history from history.json, keeping only last 24 hours."""
    try:
        with open(HISTORY_FILE) as f:
            old = json.load(f)
        history.extend(p for p in old if p["t"] > time.time() - 86400)
    except (OSError, ValueError, KeyError, TypeError):
        pass


def start_web():
    """Start the HTTP web server."""
    from api import start_web as api_start_web

    api_start_web()


def stop(*_):
    """Signal handler: exit main loop cleanly."""
    raise SystemExit(0)


def main():
    global mode, state, manual, wake

    setup_logging()
    status = "--status" in sys.argv
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if status:
            sys.exit("fanctl already running; stop the service to use --status")
        sys.exit("fanctl already running")
    if not status and os.path.exists("/sys/module/it87"):
        # two masters on one chip are not allowed
        try:
            result = subprocess.run(["modprobe", "-r", "it87"], capture_output=True)
        except OSError as e:
            log.warning("Could not unload it87: %s", e)
        else:
            if result.returncode != 0:
                err = result.stderr.decode().strip()
                log.warning("Could not unload it87: %s", err or result.returncode)

    chip = Chip()

    if status:
        print("Temperatures:", {k: round(v) for k, v in temperatures().items()})
        for name, fan in FANS.items():
            print(f"{name}: pwm={chip.read(fan['duty'])} rpm={chip.rpm(fan)}")
        return

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    load_custom()
    load_history()
    mode = load_mode()
    active = mode
    applied = MODES[active]
    last_save = time.time()
    current = {name: 0 for name in FANS}
    logged = {name: -100 for name in FANS}
    zero = {name: 0 for name in FANS}  # how many consecutive cycles at 0 RPM
    cpu_history = deque(maxlen=3)  # damp single CPU spikes
    last_point = 0
    started = False  # RPM readings valid from second cycle
    start_web()

    log.info("fanctl started, mode %s", mode)
    try:
        while True:
            wake.clear()
            if active != mode or applied is not MODES[mode]:  # apply immediately
                active, applied = mode, MODES[mode]
                current = {name: 0 for name in FANS}

            curves = {**CURVES, **MODES[active]}
            temps = temperatures()
            if "cpu" in temps:
                cpu_history.append(temps["cpu"])
                temps["cpu"] = sorted(cpu_history)[len(cpu_history) // 2]

            fans = []
            for name, fan in FANS.items():
                rpm = chip.rpm(fan)  # RPM from previous cycle value
                if started:
                    zero[name] = zero[name] + 1 if rpm < 100 else 0
                    if zero[name] == 4:
                        log.warning("%s not spinning", name)
                fan_id = name.split()[0]
                pct = manual.get(fan_id)
                hot = emergency(fan["src"], temps)
                if pct is None or hot:  # overheating takes priority over slider
                    value = target(fan["src"], temps, current[name], curves)
                    current[name] = value
                else:
                    value = round(pct * 255 / 100)
                    current[name] = None  # after manual, auto recalculates

                chip.set_pwm(fan, value)
                fans.append(
                    {
                        "id": fan_id,
                        "name": name,
                        "rpm": rpm,
                        "pwm": value,
                        "manual": pct,
                        "emergency": hot,
                        "stalled": zero[name] >= 4,
                    }
                )
                if abs(value - logged[name]) >= 8:
                    shown = {k: round(v) for k, v in temps.items()}
                    log.info("%s: pwm=%d %s", name, value, shown)
                    logged[name] = value

            started = True
            disks, ram = devices()
            now = time.time()
            state = {
                "temps": temps,
                "fans": fans,
                "disks": disks,
                "ram": ram,
                "mode": active,
                "updated": now,
            }
            if now - last_point >= 30:
                history.append(
                    {
                        "t": now,
                        "cpu": temps.get("cpu"),
                        "hdd": temps.get("hdd"),
                        "nvme": temps.get("nvme"),
                        **{f["id"]: f["rpm"] for f in fans},
                    }
                )
                last_point = now
            if now - last_save >= 600:
                save_json(HISTORY_FILE, list(history))
                last_save = now
            wake.wait(INTERVAL)
    finally:
        save_json(HISTORY_FILE, list(history))
        for fan in FANS.values():
            chip.set_pwm(fan, SAFE_PWM)
        log.info("fanctl stopped, fans at %s", SAFE_PWM)
