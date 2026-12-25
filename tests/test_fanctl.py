import json
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from unittest.mock import patch
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import api
import config
import control
import hardware


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(str(content))


class LoggingTest(unittest.TestCase):
    def test_setup_logging_levels(self):
        for level, expected in (("WARNING", logging.WARNING), ("bogus", logging.INFO)):
            with patch.object(control.logging, "basicConfig") as basic:
                control.setup_logging(level)
            kwargs = basic.call_args.kwargs
            self.assertEqual(kwargs["level"], expected)
            self.assertEqual(kwargs["format"], config.LOG_FORMAT)
            self.assertEqual(kwargs["datefmt"], config.LOG_DATE_FORMAT)


class HardwareTest(unittest.TestCase):
    def test_discovers_temperatures_disks_and_ram(self):
        with tempfile.TemporaryDirectory() as root:
            write(f"{root}/hwmon0/name", "coretemp")
            write(f"{root}/hwmon0/temp1_input", 45000)
            write(f"{root}/hwmon0/temp2_input", 72000)

            write(f"{root}/hwmon1/name", "drivetemp")
            write(f"{root}/hwmon1/temp1_input", 38000)
            write(f"{root}/hwmon1/device/model", "WD40EFPX")
            os.makedirs(f"{root}/hwmon1/device/block/sda")

            write(f"{root}/hwmon2/name", "spd5118")
            write(f"{root}/hwmon2/temp1_input", 35000)

            write(f"{root}/hwmon3/name", "enp1s0")
            write(f"{root}/hwmon3/temp1_input", 51000)

            write(f"{root}/nvme0/model", "Samsung SSD")
            write(f"{root}/hwmon4/name", "nvme")
            write(f"{root}/hwmon4/temp1_input", 41000)
            os.symlink("../nvme0", f"{root}/hwmon4/device")

            old = hardware.HWMON_ROOT
            hardware.HWMON_ROOT = root
            try:
                self.assertEqual(
                    hardware.temperatures(),
                    {"cpu": 72.0, "hdd": 38.0, "nvme": 41.0, "nic": 51.0},
                )
                disks, ram = hardware.devices()
                self.assertEqual(ram, 35.0)
                self.assertEqual(
                    [(d["name"], d["kind"], d["temp"], d["model"]) for d in disks],
                    [
                        ("sda", "hdd", 38.0, "WD40EFPX"),
                        ("nvme0", "nvme", 41.0, "Samsung SSD"),
                    ],
                )
            finally:
                hardware.HWMON_ROOT = old

    def test_chip_rpm_and_set_pwm(self):
        fan = config.FANS["fan2 (CPU)"]
        regs = {fan["lo"]: 0xE8, fan["hi"]: 0x03, fan["ctrl"]: 0x80}
        chip = object.__new__(hardware.Chip)
        chip.read = lambda reg: regs.get(reg, 0)
        chip.write = lambda reg, value: regs.__setitem__(reg, value)

        self.assertEqual(chip.rpm(fan), 675)
        chip.set_pwm(fan, 123)
        self.assertEqual(regs[fan["ctrl"]], 0)
        self.assertEqual(regs[fan["duty"]], 123)


class CurveTest(unittest.TestCase):
    def test_check_points(self):
        self.assertEqual(
            control.check_points([[20, 20], [80, 100]]), [[20, 20], [80, 100]]
        )
        self.assertEqual(
            control.check_points([[20, 100], [80, 20]]), [[20, 100], [80, 20]]
        )
        bad = [
            [[20, 20]],
            [[20, 20]] + [[20 + i, 20] for i in range(1, 9)],
            [[80, 20], [70, 50]],
            [[10, 20], [80, 50]],
            [[20, 10], [80, 50]],
            [[20, 20], [101, 50]],
        ]
        for points in bad:
            with self.assertRaises(ValueError):
                control.check_points(points)

    def test_curve_interpolation_and_clamps(self):
        points = [(40, 50), (80, 100)]
        self.assertEqual(control.curve(points, 30), 50)
        self.assertEqual(control.curve(points, 60), 75)
        self.assertEqual(control.curve(points, 90), 100)

    def test_target_hysteresis_and_emergency(self):
        curves = config.CURVES
        self.assertEqual(control.target(("cpu",), {}, None, curves), 255)
        self.assertEqual(control.target(("cpu",), {"cpu": 95}, None, curves), 255)
        self.assertEqual(control.target(("cpu",), {"cpu": 70}, None, curves), 140)
        self.assertEqual(control.target(("cpu",), {"cpu": 69}, 140, curves), 140)


class StateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = (
            control.MODE_FILE,
            control.CURVES_FILE,
            control.HISTORY_FILE,
            control.mode,
            {name: dict(extra) for name, extra in config.MODES.items()},
            dict(control.saved_curves),
        )
        control.MODE_FILE = os.path.join(self.tmp.name, "mode.txt")
        control.CURVES_FILE = os.path.join(self.tmp.name, "curves.json")
        control.HISTORY_FILE = os.path.join(self.tmp.name, "history.json")
        control.mode = "quiet"
        control.wake.clear()
        control.history.clear()

    def tearDown(self):
        (
            mode_file,
            curves_file,
            history_file,
            mode,
            modes,
            saved_curves,
        ) = self.saved
        control.MODE_FILE = mode_file
        control.CURVES_FILE = curves_file
        control.HISTORY_FILE = history_file
        control.mode = mode
        config.MODES.clear()
        config.MODES.update(modes)
        control.saved_curves.clear()
        control.saved_curves.update(saved_curves)
        control.wake.clear()
        control.history.clear()

    def test_mode_load_save_and_wake(self):
        self.assertEqual(control.load_mode(), "quiet")
        control.set_mode("balanced")
        self.assertEqual(control.mode, "balanced")
        self.assertTrue(control.wake.is_set())
        with open(control.MODE_FILE) as f:
            self.assertEqual(f.read(), "balanced")
        self.assertEqual(control.load_mode(), "balanced")
        for name in ("standard", "custom"):
            write(control.MODE_FILE, name)
            self.assertEqual(control.load_mode(), "balanced")
        write(control.MODE_FILE, "max")
        self.assertEqual(control.load_mode(), "quiet")
        write(control.MODE_FILE, "bogus")
        self.assertEqual(control.load_mode(), "quiet")
        with self.assertRaises(ValueError):
            control.set_mode("bogus")

    def test_load_curves_and_invalid(self):
        control.load_curves()
        self.assertEqual(config.MODES["quiet"], {})
        self.assertEqual(
            config.MODES["balanced"],
            {"hdd": [(30, 64), (38, 77), (44, 128), (50, 204), (55, 255)]},
        )

        write(
            control.CURVES_FILE,
            json.dumps({"cpu": [[20, 20], [80, 100]], "hdd": [[30, 30], [70, 90]]}),
        )
        control.load_curves()
        self.assertEqual(
            config.MODES["balanced"],
            {"cpu": [(20, 51), (80, 255)], "hdd": [(30, 76), (70, 230)]},
        )

        write(
            control.CURVES_FILE,
            json.dumps(
                {
                    "performance": {
                        "cpu": [[20, 100], [80, 20]],
                        "hdd": [[30, 30], [70, 90]],
                    },
                    "custom": {
                        "cpu": [[20, 20], [80, 100]],
                        "hdd": [[30, 30], [70, 90]],
                    },
                }
            ),
        )
        control.load_curves()
        self.assertEqual(config.MODES["performance"]["cpu"], [(20, 255), (80, 51)])
        self.assertEqual(config.MODES["quiet"], {})

        write(control.CURVES_FILE, "not json")
        with self.assertLogs(control.log, level="WARNING"):
            control.load_curves()
        self.assertEqual(config.MODES["quiet"], {})
        self.assertEqual(
            config.MODES["performance"]["cpu"],
            [(40, 89), (55, 128), (65, 179), (75, 230), (85, 255)],
        )

    def test_load_history_drops_old_points(self):
        now = time.time()
        write(
            control.HISTORY_FILE,
            json.dumps([{"t": now - 90000}, {"t": now - 60}]),
        )
        control.load_history()
        self.assertEqual(len(control.history), 1)
        self.assertGreater(control.history[0]["t"], now - 120)


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = (
            control.MODE_FILE,
            control.CURVES_FILE,
            control.HISTORY_FILE,
            control.state,
            control.mode,
            {name: dict(extra) for name, extra in config.MODES.items()},
            dict(control.saved_curves),
        )
        control.MODE_FILE = os.path.join(self.tmp.name, "mode.txt")
        control.CURVES_FILE = os.path.join(self.tmp.name, "curves.json")
        control.HISTORY_FILE = os.path.join(self.tmp.name, "history.json")
        control.mode = "quiet"
        control.history.clear()
        control.wake.clear()
        now = time.time()
        control.history.append({"t": now - 60, "cpu": 50.0})
        control.history.append({"t": now, "cpu": 51.0})
        control.state = {
            "temps": {"cpu": 50.0},
            "fans": [
                {
                    "id": "fan2",
                    "name": "fan2 (CPU)",
                    "rpm": 1000,
                    "pwm": 128,
                    "emergency": False,
                    "stalled": False,
                }
            ],
            "disks": [{"name": "sda", "temp": 35.0, "kind": "hdd", "model": "WD"}],
            "ram": 40.0,
            "mode": "quiet",
            "updated": now,
        }
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        (
            control.MODE_FILE,
            control.CURVES_FILE,
            control.HISTORY_FILE,
            control.state,
            control.mode,
            modes,
            saved_curves,
        ) = self.saved
        config.MODES.clear()
        config.MODES.update(modes)
        control.saved_curves.clear()
        control.saved_curves.update(saved_curves)
        control.history.clear()
        control.wake.clear()

    def request(self, path, method="GET", body=None, header=True):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-Fanctl": "1"} if header else {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req) as r:
                return r.status, r.read().decode()
        except HTTPError as e:
            body = e.read().decode()
            e.close()
            return e.code, body

    def test_get_dashboard_state_and_metrics(self):
        code, body = self.request("/")
        self.assertEqual(code, 200)
        self.assertIn("NAS Cooling", body)

        code, body = self.request("/api/state?hours=1")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "quiet")
        self.assertEqual(len(data["history"]), 2)
        self.assertEqual(data["fans"][0]["rpm"], 1000)

        code, body = self.request("/metrics")
        self.assertEqual(code, 200)
        self.assertIn('nas_fan_rpm{fan="fan2"} 1000', body)

    def test_post_requires_header(self):
        code, _ = self.request("/api/mode", "POST", {"mode": "balanced"}, False)
        self.assertEqual(code, 403)

    def test_rejects_invalid_content_length_and_infinity(self):
        req = Request(
            self.base + "/api/mode",
            data=b'{"mode":"balanced"}',
            headers={"X-Fanctl": "1", "Content-Length": "2001"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as cm:
            urlopen(req)
        self.assertEqual(cm.exception.code, 400)
        cm.exception.close()

        req = Request(
            self.base + "/api/curves",
            data=b'{"mode":"quiet","cpu":[[20,Infinity],[80,100]],"hdd":[[20,20],[80,100]]}',
            headers={"X-Fanctl": "1"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as cm:
            urlopen(req)
        self.assertEqual(cm.exception.code, 400)
        cm.exception.close()

    def test_mode_and_curves(self):
        code, _ = self.request("/api/manual", "POST", {"fan": "fan2", "pct": 50})
        self.assertEqual(code, 404)

        for mode in ("bogus", "standard", "max"):
            code, _ = self.request("/api/mode", "POST", {"mode": mode})
            self.assertEqual(code, 400)
        code, _ = self.request("/api/mode", "POST", {"mode": "balanced"})
        self.assertEqual(code, 200)
        self.assertEqual(control.mode, "balanced")
        with open(control.MODE_FILE) as f:
            self.assertEqual(f.read(), "balanced")

        points = {"cpu": [[20, 20], [80, 100]], "hdd": [[30, 30], [70, 90]]}
        code, _ = self.request("/api/curves", "POST", {"mode": "balanced", **points})
        self.assertEqual(code, 200)
        self.assertEqual(control.mode, "balanced")
        with open(control.CURVES_FILE) as f:
            self.assertEqual(json.load(f), {"balanced": points})
        self.assertEqual(config.MODES["balanced"]["cpu"], [(20, 51), (80, 255)])

        performance = {
            "cpu": [[20, 100], [80, 20]],
            "hdd": [[30, 30], [70, 90]],
        }
        code, _ = self.request(
            "/api/curves", "POST", {"mode": "performance", **performance}
        )
        self.assertEqual(code, 200)
        self.assertEqual(control.mode, "performance")
        with open(control.CURVES_FILE) as f:
            self.assertEqual(
                json.load(f), {"balanced": points, "performance": performance}
            )

        code, body = self.request("/api/state?hours=1")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(set(data["curves"]), {"quiet", "balanced", "performance"})
        self.assertEqual(data["curves"]["performance"]["cpu"], [[20, 100], [80, 20]])

    def test_save_failure_returns_500(self):
        before = {name: dict(extra) for name, extra in config.MODES.items()}
        points = {"cpu": [[20, 20], [80, 100]], "hdd": [[30, 30], [70, 90]]}
        with patch.object(control, "save_json", return_value=False):
            code, _ = self.request(
                "/api/curves", "POST", {"mode": "balanced", **points}
            )
        self.assertEqual(code, 500)
        self.assertEqual(config.MODES, before)
        self.assertFalse(os.path.exists(control.CURVES_FILE))


if __name__ == "__main__":
    unittest.main()
