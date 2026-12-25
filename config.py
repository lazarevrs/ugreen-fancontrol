"""Configuration constants for fanctl."""

import os

# Polling interval in seconds
INTERVAL = 3

# Hysteresis: temperature difference before fan speed changes
HYST = 2

# Safe PWM value left running after script stops
SAFE_PWM = 150

# hwmon root directory
HWMON_ROOT = os.environ.get("HWMON_ROOT", "/sys/class/hwmon")

# Temperature-to-PWM curves (temperature °C, PWM 0..255)
CURVES = {
    "cpu": [(45, 55), (60, 90), (70, 140), (80, 200), (90, 255)],
    "hdd": [(35, 64), (40, 64), (45, 102), (50, 179), (55, 255)],
    "nvme": [(50, 60), (60, 100), (70, 180), (78, 255)],
    "nic": [(60, 60), (70, 130), (80, 255)],
}

# Critical temperatures (°C) - fans go to 100% at these temperatures
CRITICAL = {"cpu": 92, "hdd": 57, "nvme": 80, "nic": 90}

# Fan definitions: duty register, ctrl register, lo byte of tachometer, hi byte of tachometer, source groups
FANS = {
    "fan2 (CPU)": dict(duty=0x6B, ctrl=0x16, lo=0x0E, hi=0x19, src=("cpu",)),
    "fan3 (corpus)": dict(
        duty=0x73, ctrl=0x17, lo=0x0F, hi=0x1A, src=("hdd", "nvme", "nic")
    ),
    "fan4 (corpus)": dict(
        duty=0x7B, ctrl=0x1E, lo=0x80, hi=0x81, src=("hdd", "nvme", "nic")
    ),
}

BASE = 0x0A30
WEB_PORT = 8085

# File paths, stored next to the script
HERE = os.path.dirname(os.path.abspath(__file__))
MODE_FILE = os.path.join(HERE, "mode.txt")
CUSTOM_FILE = os.path.join(HERE, "curves.json")
HISTORY_FILE = os.path.join(HERE, "history.json")
LOCK_FILE = "/run/fanctl.lock"
MIN_PCT = 20  # minimum fan percentage

# Logging
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Modes: each mode overrides specific curves
MODES = {
    "quiet": {},
    "standard": {
        "cpu": [(45, 64), (60, 89), (70, 140), (80, 204), (88, 255)],
        "hdd": [(30, 64), (38, 77), (44, 128), (50, 204), (55, 255)],
    },
    "performance": {
        "cpu": [(40, 89), (55, 128), (65, 179), (75, 230), (85, 255)],
        "hdd": [(30, 89), (36, 115), (42, 166), (48, 230), (52, 255)],
    },
    "max": {
        "cpu": [(0, 255)],
        "hdd": [(0, 255)],
        "nvme": [(0, 255)],
        "nic": [(0, 255)],
    },
}
