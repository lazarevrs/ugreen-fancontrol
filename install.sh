#!/usr/bin/env bash
# One-command installer:
#   curl -fsSL https://raw.githubusercontent.com/lazarevrs/ugreen-fancontrol/main/install.sh | sudo bash
set -euo pipefail

REPO="${REPO:-https://github.com/lazarevrs/ugreen-fancontrol}"
BRANCH="${BRANCH:-main}"
DIR="${DIR:-/opt/ugreen-fancontrol}"

[ "$(id -u)" -eq 0 ] || { echo "Run as root: pipe to sudo bash" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
command -v systemctl >/dev/null || { echo "systemd is required" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL "$REPO/archive/refs/heads/$BRANCH.tar.gz" | tar -xz -C "$tmp" --strip-components=1

systemctl stop ugreen-fancontrol 2>/dev/null || true

echo "Checking IT8613E chip..."
python3 "$tmp/main.py" --status

mkdir -p "$DIR"
cp "$tmp"/*.py "$tmp/dashboard.html" "$DIR/"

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
