#!/usr/bin/env bash
# Install / refresh AOI drip + weekly automation on the VPS (run as shugo).
#
# Syncs scripts from this tree into the live services path (default:
# ~/services/aoi-broadcasting) and enables systemd --user timers:
#   aoi-suno-feed.timer
#   aoi-visual-rotation.timer
#   aoi-weekly-pipeline.timer
#
# Usage:
#   bash ops/automation/install_automation.sh
#   bash ops/automation/install_automation.sh --dry-run
#   LIVE_ROOT=/path/to/aoi-broadcasting bash ops/automation/install_automation.sh

set -euo pipefail

SRC_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIVE_ROOT="${LIVE_ROOT:-$HOME/services/aoi-broadcasting}"
UNIT_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --live-root) LIVE_ROOT="${2:?}"; shift 2 ;;
    -h|--help)
      sed -n '2,16p' "$0"
      exit 0
      ;;
    *) echo "unknown: $1" >&2; exit 2 ;;
  esac
done

log() { printf '[install_automation] %s\n' "$*"; }

copy_file() {
  local src="$1" dst="$2"
  if [[ ! -f "$src" ]]; then
    log "SKIP missing src: $src"
    return 0
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "DRY would copy $(basename "$src") -> $dst"
    return 0
  fi
  if [[ -e "$dst" && "$src" -ef "$dst" ]]; then
    log "SKIP same file (src == live): $dst"
    return 0
  fi
  mkdir -p "$(dirname "$dst")"
  cp -a "$src" "$dst"
  log "copied $(basename "$src") -> $dst"
}

if [[ ! -d "$LIVE_ROOT" ]]; then
  echo "LIVE_ROOT missing: $LIVE_ROOT" >&2
  exit 1
fi

log "src=$SRC_ROOT"
log "live=$LIVE_ROOT"

# --- scripts ----------------------------------------------------------------
copy_file "$SRC_ROOT/ops/suno-feed/suno_feed.py" "$LIVE_ROOT/ops/suno-feed/suno_feed.py"
copy_file "$SRC_ROOT/ops/suno-feed/config.json" "$LIVE_ROOT/ops/suno-feed/config.json"
copy_file "$SRC_ROOT/ops/visual-rotation/rotate_visuals.py" "$LIVE_ROOT/ops/visual-rotation/rotate_visuals.py"
copy_file "$SRC_ROOT/ops/visual-rotation/config.json" "$LIVE_ROOT/ops/visual-rotation/config.json"

mkdir -p "$LIVE_ROOT/ops/automation/logs" "$LIVE_ROOT/ops/automation/systemd"
copy_file "$SRC_ROOT/ops/automation/weekly_pipeline.sh" "$LIVE_ROOT/ops/automation/weekly_pipeline.sh"
copy_file "$SRC_ROOT/ops/automation/install_automation.sh" "$LIVE_ROOT/ops/automation/install_automation.sh"

# Prefer live suno-v6 deploy_tracks if present; else copy into ops-scripts
if [[ -f "$SRC_ROOT/ops/suno-v6/scripts/deploy_tracks.py" ]]; then
  mkdir -p "$LIVE_ROOT/ops/suno-v6/scripts" "$LIVE_ROOT/ops-scripts"
  copy_file "$SRC_ROOT/ops/suno-v6/scripts/deploy_tracks.py" "$LIVE_ROOT/ops/suno-v6/scripts/deploy_tracks.py"
  copy_file "$SRC_ROOT/ops/suno-v6/scripts/deploy_tracks.py" "$LIVE_ROOT/ops-scripts/deploy_tracks.py"
fi

if [[ "$DRY_RUN" -eq 0 ]]; then
  chmod +x \
    "$LIVE_ROOT/ops/suno-feed/suno_feed.py" \
    "$LIVE_ROOT/ops/visual-rotation/rotate_visuals.py" \
    "$LIVE_ROOT/ops/automation/weekly_pipeline.sh" \
    "$LIVE_ROOT/ops/automation/install_automation.sh" 2>/dev/null || true
fi

# --- systemd units ----------------------------------------------------------
UNIT_SRC="$SRC_ROOT/ops/automation/systemd"
for f in aoi-suno-feed.service aoi-suno-feed.timer \
         aoi-visual-rotation.service aoi-visual-rotation.timer \
         aoi-weekly-pipeline.service aoi-weekly-pipeline.timer; do
  copy_file "$UNIT_SRC/$f" "$UNIT_DST/$f"
done

if [[ "$DRY_RUN" -eq 1 ]]; then
  log "dry-run complete (no daemon-reload / enable)"
  exit 0
fi

systemctl --user daemon-reload
for t in aoi-suno-feed.timer aoi-visual-rotation.timer aoi-weekly-pipeline.timer; do
  systemctl --user enable --now "$t"
  log "enabled $t"
done

log ""
log "=== timers ==="
systemctl --user list-timers 'aoi-*' --no-pager || true
log "done"
