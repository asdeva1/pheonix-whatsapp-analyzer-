#!/bin/bash
# Run once, with sudo, after update.sh: the server then looks for a new version every 10 minutes.
# To stop: sudo systemctl disable --now phoenix-update.timer
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"

cat > /etc/systemd/system/phoenix-update.service <<UNIT
[Unit]
Description=Install a new Phoenix version when nobody is working
After=docker.service network-online.target

[Service]
Type=oneshot
Environment=HOME=/root
ExecStart=/bin/bash $here/auto-update.sh
UNIT

cat > /etc/systemd/system/phoenix-update.timer <<UNIT
[Unit]
Description=Look for a new Phoenix version

[Timer]
OnBootSec=5min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now phoenix-update.timer
echo "Automatic updates are on. See what happened with: journalctl -u phoenix-update"
