#!/usr/bin/env bash
# One-command installer:
#   curl -fsSL https://raw.githubusercontent.com/lazarevrs/ugreen-fancontrol/main/install.sh | sudo bash
set -euo pipefail

REPO="${REPO:-https://github.com/lazarevrs/ugreen-fancontrol}"
BRANCH="${BRANCH:-main}"

TRUENAS=0
if command -v midclt >/dev/null 2>&1 && [ -d /mnt/apps ]; then
    TRUENAS=1
    DIR="${DIR:-/mnt/apps/ugreen-fancontrol}"
else
    DIR="${DIR:-/opt/ugreen-fancontrol}"
fi

[ "$(id -u)" -eq 0 ] || { echo "Run as root: pipe to sudo bash" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
if [ "$TRUENAS" -eq 0 ]; then
    command -v systemctl >/dev/null || { echo "systemd is required" >&2; exit 1; }
else
    command -v setsid >/dev/null || { echo "setsid is required on TrueNAS" >&2; exit 1; }
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL "$REPO/archive/refs/heads/$BRANCH.tar.gz" | tar -xz -C "$tmp" --strip-components=1

stop_running() {
    local pids pid i alive
    pids="$(pgrep -f "python[0-9.]* .*$DIR/main\.py" || true)"
    [ -n "$pids" ] || return 0
    for pid in $pids; do kill -TERM "$pid" 2>/dev/null || true; done
    for i in $(seq 1 10); do
        alive=0
        for pid in $pids; do
            kill -0 "$pid" 2>/dev/null && alive=1
        done
        [ "$alive" -eq 0 ] && return 0
        sleep 1
    done
    echo "fanctl did not stop" >&2
    exit 1
}

if [ "$TRUENAS" -eq 1 ]; then
    stop_running
else
    systemctl stop ugreen-fancontrol 2>/dev/null || true
fi

echo "Checking IT8613E chip..."
python3 "$tmp/main.py" --status

mkdir -p "$DIR"
cp "$tmp"/*.py "$tmp/dashboard.html" "$DIR/"

if [ "$TRUENAS" -eq 1 ]; then
    midclt call initshutdownscript.query | python3 -c '
import json, sys
needle = sys.argv[1]
for item in json.load(sys.stdin):
    if needle in (item.get("command") or ""):
        print(item["id"])
' "$DIR/main.py" | while read -r id; do
        midclt call initshutdownscript.delete "$id" >/dev/null
    done

    PYTHON="$(command -v python3)"
    SETSID="$(command -v setsid)"
    START="$SETSID -f $PYTHON \"$DIR/main.py\" >> \"$DIR/fanctl.log\" 2>&1 < /dev/null"
    PAYLOAD="$(python3 -c 'import json, sys; print(json.dumps({"type": "COMMAND", "command": sys.argv[1], "when": "POSTINIT", "enabled": True, "timeout": 10}))' "$START")"
    midclt call initshutdownscript.create "$PAYLOAD" >/dev/null

    rm -f /run/fanctl.lock
    "$SETSID" -f "$PYTHON" "$DIR/main.py" >> "$DIR/fanctl.log" 2>&1 < /dev/null
    sleep 2
    pgrep -f "$DIR/main.py" >/dev/null || {
        echo "fanctl did not start; log tail:" >&2
        tail -n 20 "$DIR/fanctl.log" >&2 || true
        exit 1
    }
    echo "Installed to $DIR and registered TrueNAS POSTINIT script. Web UI: http://<NAS>:8085"
else
    cat > /etc/systemd/system/ugreen-fancontrol.service <<EOF
[Unit]
Description=UGREEN NAS fan control
After=local-fs.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
WorkingDirectory="$DIR"
ExecStart=/usr/bin/env python3 "$DIR/main.py"
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

    systemctl daemon-reload
    systemctl enable ugreen-fancontrol
    systemctl restart ugreen-fancontrol
    echo "Installed to $DIR. Web UI: http://<NAS>:8085"
fi
