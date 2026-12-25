"""HTTP API for fan control web interface."""

import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import control
from config import HERE, WEB_PORT, MODES, CURVES, MIN_PCT, CUSTOM_FILE
from control import check_points, save_json, set_mode, to_pct, to_pwm
from hardware import temperatures

log = logging.getLogger(__name__)


class Handler(BaseHTTPRequestHandler):
    """HTTP request handler for the fan control API."""

    def reply(self, code, body, kind):
        """Send an HTTP response with body encoded as the given content type."""
        body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            try:
                with open(os.path.join(HERE, "dashboard.html")) as f:
                    html = f.read()
            except OSError:
                html = ""
            self.reply(
                200 if html else 500,
                html or "dashboard.html not found next to main.py",
                "text/html",
            )
        elif urlsplit(self.path).path == "/api/state":
            asked = parse_qs(urlsplit(self.path).query).get("hours", ["1"])[0]
            hours = int(asked) if asked in ("1", "6", "24") else 1
            curves = {
                name: {k: to_pct({**CURVES, **extra}[k]) for k in ("cpu", "hdd")}
                for name, extra in MODES.items()
            }
            data = {
                "temps": temperatures(),
                "fans": control.state["fans"],
                "disks": control.state["disks"],
                "ram": control.state["ram"],
                "mode": control.mode,
                "updated": control.state["updated"],
                "history": history_for(hours),
                "curves": curves,
            }
            self.reply(200, json.dumps(data), "application/json")
        elif self.path == "/metrics":
            self.reply(200, metrics(control.state), "text/plain")
        else:
            self.reply(404, "not found", "text/plain")

    def do_POST(self):
        # prevent outside sites from controlling via your browser
        if self.headers.get("X-Fanctl") != "1":
            return self.reply(403, "forbidden", "text/plain")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 2000:
                raise ValueError("bad Content-Length")
            data = json.loads(self.rfile.read(size))
            if self.path == "/api/mode":
                if data["mode"] not in MODES:
                    raise ValueError("unknown mode")
                control.manual.clear()  # mode selection resets manual values
                set_mode(data["mode"])
            elif self.path == "/api/manual":
                fan, pct = data["fan"], data["pct"]
                if fan not in ("fan2", "fan3", "fan4"):
                    raise ValueError("no such fan")
                if pct is None:
                    control.manual.pop(fan, None)
                else:
                    control.manual[fan] = max(MIN_PCT, min(100, int(pct)))
                control.wake.set()
            elif self.path == "/api/curves":
                points = {k: check_points(data[k]) for k in ("cpu", "hdd")}
                save_json(CUSTOM_FILE, points)
                MODES["custom"] = {k: to_pwm(v) for k, v in points.items()}
                control.manual.clear()
                set_mode("custom")
            else:
                return self.reply(404, "not found", "text/plain")
        except (ValueError, KeyError, TypeError, OverflowError) as e:
            return self.reply(400, str(e), "text/plain")
        self.reply(200, "ok", "text/plain")

    def log_message(self, *args):
        """Suppress default request logging."""
        pass


def start_web():
    """Start the HTTP web server."""
    server = ThreadingHTTPServer(("0.0.0.0", WEB_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Web interface on port %s", WEB_PORT)


def metrics(state):
    """Generate Prometheus metrics from state."""
    lines = [
        f'nas_temperature_celsius{{source="{g}"}} {t}'
        for g, t in state["temps"].items()
    ]
    lines += [
        f'nas_disk_temperature_celsius{{disk="{d["name"]}"}} {d["temp"]}'
        for d in state["disks"]
    ]
    for f in state["fans"]:
        lines += [
            f'nas_fan_rpm{{fan="{f["id"]}"}} {f["rpm"]}',
            f'nas_fan_pwm{{fan="{f["id"]}"}} {f["pwm"]}',
        ]
    return "\n".join(lines) + "\n"


def history_for(hours):
    """Return history points for given number of hours, limited for browser."""
    since = time.time() - hours * 3600
    points = [p for p in list(control.history) if p["t"] >= since]
    step = max(1, len(points) // 360)  # browser can handle ~360 points
    return points[::-1][::step][::-1]
