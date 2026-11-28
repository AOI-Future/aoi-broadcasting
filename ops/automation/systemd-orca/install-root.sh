#!/usr/bin/env bash
# Install the orca-control Claude task timers. Run as root:
#   sudo bash /var/lib/orca-control/project/aoi-broadcasting/ops/automation/systemd-orca/install-root.sh
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for f in aoi-suno-reset-check.service aoi-suno-reset-check.timer \
         aoi-weekly-batch.service aoi-weekly-batch.timer; do
  install -m 0644 "$SRC/$f" "/etc/systemd/system/$f"
  echo "installed $f"
done
systemctl daemon-reload
systemctl enable --now aoi-suno-reset-check.timer aoi-weekly-batch.timer
systemctl list-timers 'aoi-*' --no-pager
