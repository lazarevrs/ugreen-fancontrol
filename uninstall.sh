#!/usr/bin/env bash
# One-command uninstaller:
#   curl -fsSL https://raw.githubusercontent.com/lazarevrs/ugreen-fancontrol/main/uninstall.sh | sudo bash
set -euo pipefail

TRUENAS=0
if command -v midclt >/dev/null 2>&1 && [ -d /mnt/apps ]; then
    TRUENAS=1
    DIR="${DIR:-/mnt/apps/ugreen-fancontrol}"
else
    DIR="${DIR:-/opt/ugreen-fancontrol}"
fi

[ "$(id -u)" -eq 0 ] || { echo "Run as root: pipe to sudo bash" >&2; exit 1; }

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
    command -v midclt >/dev/null || { echo "midclt is required on TrueNAS" >&2; exit 1; }
    command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
    midclt call initshutdownscript.query | python3 -c '
import json, sys
needle = sys.argv[1]
for item in json.load(sys.stdin):
    if needle in (item.get("command") or ""):
        print(item["id"])
' "$DIR/main.py" | while read -r id; do
        midclt call initshutdownscript.delete "$id" >/dev/null
    done
else
    command -v systemctl >/dev/null || { echo "systemd is required" >&2; exit 1; }
    systemctl disable --now ugreen-fancontrol 2>/dev/null || true
    rm -f /etc/systemd/system/ugreen-fancontrol.service
    systemctl daemon-reload
fi

rm -f /run/fanctl.lock
rm -rf "$DIR"
echo "Uninstalled from $DIR. Web UI on port 8085 is no longer served."
