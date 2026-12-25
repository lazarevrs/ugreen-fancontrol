# ugreen-fancontrol

Fan control for UGREEN DXP6800 Pro (TrueNAS) with IT8613E chip.

[![Python 3](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/)

## Preview

![NAS Cooling dashboard](docs/preview.png)

## Supported Devices

- **UGREEN DXP6800 Pro** TrueNAS systems with IT8613E chip at address `0x0a30`
- Generic Linux systems with hardware monitoring interfaces (`/sys/class/hwmon`)
- Supports temperature sources: `coretemp` (CPU), `drivetemp`/`nvme` (HDD/NVMe), `enp*` (network cards)

The script reads temperatures from kernel hwmon interfaces and controls fans directly
via the `/dev/port` I/O port interface, bypassing the `it87` kernel module.

## Architecture

| Module | Purpose |
|---|---|
| `config.py` | Constants, curves, critical temperatures, fan definitions, logging defaults |
| `hardware.py` | IT8613E chip I/O via `/dev/port`, hwmon temperature sensing and device discovery |
| `control.py` | Control loop, curve math, modes, persisted state |
| `api.py` | HTTP API, web server, Prometheus metrics |
| `main.py` | Entry point that runs the control loop |
| `dashboard.html` | Web interface for configuration and monitoring |

## Requirements

- TrueNAS / Linux with IT8613E chip (UGREEN DXP6800 Pro) or standard hwmon interfaces
- Python 3.8+, only standard library modules (tested on 3.11–3.13)
- Root access: required for `/dev/port` and lock file `/run/fanctl.lock`
- Detections in `/sys/class/hwmon`: `coretemp` (CPU), `drivetemp` (HDD), `nvme` (NVMe),
  `enp*` (network cards), `spd5118` (memory)

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/lazarevrs/ugreen-fancontrol/main/install.sh | sudo bash
```

The installer checks that the chip responds (`main.py --status`), stops any running fanctl
process gracefully, installs the files and starts the daemon. Re-running the same command
updates the files and restarts it.

On TrueNAS (`midclt` and `/mnt/apps` present) it installs to `/mnt/apps/ugreen-fancontrol`,
replaces the fancontrol TrueNAS POSTINIT init script (started with `setsid`), and logs to
`/mnt/apps/ugreen-fancontrol/fanctl.log`.

On other Linux systems it installs to `/opt/ugreen-fancontrol`, creates and starts the
`ugreen-fancontrol` systemd service.

TrueNAS management:

```bash
sudo tail -f /mnt/apps/ugreen-fancontrol/fanctl.log
curl -fsSL https://raw.githubusercontent.com/lazarevrs/ugreen-fancontrol/main/install.sh | sudo bash
```

Systemd management:

```bash
sudo systemctl status ugreen-fancontrol
sudo systemctl restart ugreen-fancontrol
sudo systemctl stop ugreen-fancontrol
sudo journalctl -u ugreen-fancontrol -f
```

Uninstall:

```bash
curl -fsSL https://raw.githubusercontent.com/lazarevrs/ugreen-fancontrol/main/uninstall.sh | sudo bash
```

The uninstaller stops the fanctl process, removes the fancontrol POSTINIT script on TrueNAS
(or the systemd service), deletes the install directory and `/run/fanctl.lock`. It only
removes what `install.sh` created.

## Usage

Show temperatures, PWM and RPM without changing fan speed:

```bash
sudo python3 main.py --status
```

Run in working mode with web interface on port 8085:

```bash
sudo python3 main.py
```

Open `http://<NAS>:8085` in your browser. For background execution without systemd:

```bash
sudo setsid -f python3 main.py >> fanctl.log 2>&1 < /dev/null
```

On start-up, `main.py` acquires the `/run/fanctl.lock` lock (so `--status` also refuses to
run while the daemon is active), unloads the `it87` module if loaded in daemon mode (two
masters on one chip are not allowed), and checks the chip responds at `0x0a30`. `--status`
does not write registers or unload modules. On `SIGTERM`/`SIGINT` the daemon saves history
and sets all fans to PWM 150 — this value remains after script termination.

## Configuration

Settings live in `config.py`: polling interval, hysteresis, safe PWM, port, curves,
critical temperatures, fan registers and logging defaults. Paths for state files
(`mode.txt`, `curves.json`, `history.json`) are resolved next to the script.

Environment variables:

- `HWMON_ROOT` — override hwmon root (default `/sys/class/hwmon`)
- `LOG_LEVEL` — logging level, e.g. `DEBUG`, `INFO`, `WARNING` (default `INFO`)

Usage modes and curves can be changed from the web UI or API. Each mode's curves are
edited directly in the dashboard and saved per mode in `curves.json`. Manual fan power is
not supported.

## Logging

Logging uses the Python standard library and writes to stdout with timestamp, level and
message. Under systemd output goes to journald automatically; on TrueNAS the installer
redirects output to `/mnt/apps/ugreen-fancontrol/fanctl.log`. No log rotation is managed by
the app. HTTP access logs are disabled. `--status` output stays plain text.

## Modes

| Mode | Behavior |
|---|---|
| `quiet` | Default basic curves (editable) |
| `balanced` | Default CPU curve, more aggressive HDD curve (editable) |
| `performance` | More aggressive CPU and HDD curves (editable) |

Each mode stores its edited CPU and HDD curves in `curves.json`. Old `mode.txt` values
`standard`/`custom` map to `balanced`; the old `{cpu, hdd}` `curves.json` format migrates
to `balanced`. Each curve accepts 2-8 points: temperature must strictly rise within
20-100°C, and power must be within 20-100% (power may go down). NVMe and NIC curves are
not editable; emergency overheat protection overrides any mode.

## API

All `POST` requests require header `X-Fanctl: 1` (protection from external site control via browser).

| Method and Path | Body / Parameters | Description |
|---|---|---|
| `GET /` | — | Returns `dashboard.html` |
| `GET /api/state?hours=1\|6\|24` | — | JSON: temperatures, fans (`rpm`, `pwm`, `emergency`, `stalled`),
  disks, RAM, mode, history, effective curves for each mode in percentages |
| `GET /metrics` | — | Prometheus metrics: `nas_temperature_celsius{source}`, `nas_disk_temperature_celsius{disk}`,
  `nas_fan_rpm{fan}`, `nas_fan_pwm{fan}` |
| `POST /api/mode` | `{"mode": "quiet"\|"balanced"\|"performance"}` | Change mode |
| `POST /api/curves` | `{"mode": "quiet"\|"balanced"\|"performance", "cpu": [[t, pct], ...], "hdd": [[t, pct], ...]}` | Save curves for that mode to `curves.json`, apply them, and select the mode |

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Constraints

- Register addresses and thresholds are hardened for UGREEN DXP6800 Pro (IT8613E)
- Web interface and API have no authentication; the `X-Fanctl` header is not an auth boundary
  (DNS-rebinding is possible) — do not expose port 8085 to untrusted networks
