#!/usr/bin/env bash
# Install / refresh AOI drip + weekly automation on the VPS (run as shugo).
#
# Run this from INSIDE the live git checkout (default:
# ~/services/aoi-broadcasting) after `git pull --ff-only`. It no longer copies
# scripts from another clone: the timers execute the tracked files in place,
# so the live tree stays identical to main.
#
# It installs the systemd --user units from ops/automation/systemd/ and
# enables:
#   aoi-suno-feed.timer
#   aoi-visual-rotation.timer
#   aoi-weekly-pipeline.timer
#   aoi-live-drift-check.timer   (alerts when `git status --porcelain` is not empty)
#
# Usage:
#   cd ~/services/aoi-broadcasting && git pull --ff-only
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
      sed -n '2,20p' "$0"
      exit 0
      ;;
    *) echo "unknown: $1" >&2; exit 2 ;;
  esac
done

log() { printf '[install_automation] %s\n' "$*"; }

if [[ ! -d "$LIVE_ROOT" ]]; then
  echo "LIVE_ROOT missing: $LIVE_ROOT" >&2
  exit 1
fi
LIVE_ROOT="$(cd "$LIVE_ROOT" && pwd)"

# Refuse to sync from a different clone into the live tree (that is how the
# live checkout drifted from main in 2026-11/12).
if [[ "$SRC_ROOT" != "$LIVE_ROOT" ]]; then
  echo "Run this script from inside the live checkout ($LIVE_ROOT)," >&2
  echo "not from $SRC_ROOT. Update the live tree with git pull --ff-only." >&2
  exit 1
fi
if ! git -C "$LIVE_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "LIVE_ROOT is not a git checkout: $LIVE_ROOT" >&2
  exit 1
fi
if [[ -n "$(git -C "$LIVE_ROOT" status --porcelain)" ]]; then
  log "WARNING: live checkout has local changes (see git status); continuing"
fi

log "live=$LIVE_ROOT"

install_unit() {
  local src="$1" dst="$2"
  if [[ ! -f "$src" ]]; then
    log "SKIP missing unit: $src"
    return 0
  fi
  if [[ -f "$dst" ]] && cmp -s "$src" "$dst"; then
    log "unchanged $(basename "$dst")"
    return 0
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "DRY would install $(basename "$src") -> $dst"
    return 0
  fi
  mkdir -p "$(dirname "$dst")"
  cp "$src" "$dst"
  log "installed $(basename "$src") -> $dst"
}

if [[ "$DRY_RUN" -eq 0 ]]; then
  mkdir -p "$LIVE_ROOT/ops/automation/logs"
fi

# --- systemd units ----------------------------------------------------------
UNIT_SRC="$LIVE_ROOT/ops/automation/systemd"
TIMERS=(aoi-suno-feed.timer aoi-visual-rotation.timer aoi-weekly-pipeline.timer aoi-live-drift-check.timer)
for t in "${TIMERS[@]}"; do
  base="${t%.timer}"
  install_unit "$UNIT_SRC/$base.service" "$UNIT_DST/$base.service"
  install_unit "$UNIT_SRC/$base.timer" "$UNIT_DST/$base.timer"
done

if [[ "$DRY_RUN" -eq 1 ]]; then
  log "dry-run complete (no daemon-reload / enable)"
  exit 0
fi

systemctl --user daemon-reload
for t in "${TIMERS[@]}"; do
  systemctl --user enable --now "$t"
  log "enabled $t"
done

log ""
log "=== timers ==="
systemctl --user list-timers 'aoi-*' --no-pager || true
log "done"
