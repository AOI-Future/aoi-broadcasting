#!/usr/bin/env bash
# Install the orca-control Claude task timers. Run as root:
#   sudo bash /var/lib/orca-control/project/aoi-broadcasting/ops/automation/systemd-orca/install-root.sh
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for f in aoi-suno-reset-check.service aoi-suno-reset-check.timer \
         aoi-weekly-batch.service aoi-weekly-batch.timer \
         aoi-task-failure-notify@.service \
         aoi-suno-reset-check.service.d/10-claude-tmpdir.conf \
         aoi-suno-reset-check.service.d/20-notify-on-failure.conf \
         aoi-weekly-batch.service.d/10-claude-tmpdir.conf \
         aoi-weekly-batch.service.d/20-notify-on-failure.conf; do
  install -D -m 0644 "$SRC/$f" "/etc/systemd/system/$f"
  echo "installed $f"
done
# CLAUDE_CODE_TMPDIR in 10-claude-tmpdir.conf
install -d -o orca-control -g orca-control -m 0700 /var/lib/orca-control/claude-tmp
systemctl daemon-reload
systemctl enable --now aoi-suno-reset-check.timer aoi-weekly-batch.timer
systemctl list-timers 'aoi-*' --no-pager
