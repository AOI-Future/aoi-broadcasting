#!/usr/bin/env bash
# Weekly safety-net for live AOI broadcasting automation.
#
# Does NOT run the +10 Prompt Composer / Suno MCP batch (that stays
# weekly_batch.sh + Cursor MCP). This script keeps the always-on drip
# (suno_feed / visual-rotation) healthy:
#   1) prune both catalogs to max_active_tracks (default 60)
#   2) refill rot_*.mp4 slots up to max_rotation_clips (--fill-to-max)
#   3) optional status report
#
# Usage (as shugo on VPS):
#   ~/services/aoi-broadcasting/ops/automation/weekly_pipeline.sh
#   ~/services/aoi-broadcasting/ops/automation/weekly_pipeline.sh --dry-run
#   ~/services/aoi-broadcasting/ops/automation/weekly_pipeline.sh --skip-visual

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OPS="$ROOT/ops"
LOG_DIR="$OPS/automation/logs"
mkdir -p "$LOG_DIR"
STAMP="$(date +%Y%m%d-%H%M%S)"
LOG="$LOG_DIR/weekly_pipeline-$STAMP.log"

DRY_RUN=0
SKIP_VISUAL=0
SKIP_PRUNE=0
LIMIT=60

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --skip-visual) SKIP_VISUAL=1; shift ;;
    --skip-prune) SKIP_PRUNE=1; shift ;;
    --limit) LIMIT="${2:?}"; shift 2 ;;
    -h|--help)
      sed -n '2,18p' "$0"
      exit 0
      ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

log() {
  local line="[$(date -Iseconds)] $*"
  printf '%s\n' "$line" | tee -a "$LOG"
}

run() {
  log "+ $*"
  "$@" 2>&1 | tee -a "$LOG"
}

log "weekly_pipeline start root=$ROOT dry_run=$DRY_RUN"

# --- 1. Catalog prune -------------------------------------------------------
if [[ "$SKIP_PRUNE" -eq 0 ]]; then
  DEPLOY="$OPS/suno-v6/scripts/deploy_tracks.py"
  if [[ ! -f "$DEPLOY" ]]; then
    # Live tree may keep deploy under ops-scripts or suno-v6 mirror
    if [[ -f "$ROOT/ops-scripts/deploy_tracks.py" ]]; then
      DEPLOY="$ROOT/ops-scripts/deploy_tracks.py"
    else
      log "WARN deploy_tracks.py missing; using inline prune via python"
      DEPLOY=""
    fi
  fi
  for ch in ch1 ch2; do
    if [[ -n "$DEPLOY" ]]; then
      EXTRA=()
      [[ "$DRY_RUN" -eq 1 ]] && EXTRA+=(--dry-run)
      run python3 "$DEPLOY" --channel "$ch" --prune-only --limit "$LIMIT" --no-manifest "${EXTRA[@]}"
    else
      MUSIC="/opt/suno-mcp/music_data/$ch"
      run python3 - "$MUSIC" "$LIMIT" "$DRY_RUN" <<'PY'
import sys
from pathlib import Path
music, limit, dry = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3] == "1"
exts = {".wav", ".flac", ".mp3"}
tracks = sorted(
    (p for p in music.iterdir() if p.is_file() and p.suffix.lower() in exts and not p.name.startswith(".")),
    key=lambda p: p.stat().st_mtime,
)
overflow = len(tracks) - limit
removed = []
for p in tracks[: max(0, overflow)]:
    removed.append(p.name)
    if not dry:
        p.unlink()
print(f"channel={music.name} active≈{len(tracks)-len(removed)} removed={len(removed)} {removed[:5]}")
PY
    fi
  done
else
  log "skip prune"
fi

# --- 2. Visual fill-to-max --------------------------------------------------
if [[ "$SKIP_VISUAL" -eq 0 ]]; then
  ROT="$OPS/visual-rotation/rotate_visuals.py"
  if [[ -x "$ROT" || -f "$ROT" ]]; then
    EXTRA=()
    [[ "$DRY_RUN" -eq 1 ]] && EXTRA+=(--dry-run)
    # fill-to-max recovers after replace-set wipe; interval still applies unless force
    run python3 "$ROT" --fill-to-max "${EXTRA[@]}"
  else
    log "WARN rotate_visuals.py missing at $ROT"
  fi
else
  log "skip visual"
fi

# --- 3. Snapshot counts -----------------------------------------------------
for ch in ch1 ch2; do
  mdir="/opt/suno-mcp/music_data/$ch"
  vdir="$mdir/video"
  if [[ -d "$mdir" ]]; then
    nac=$(find "$mdir" -maxdepth 1 -type f \( -iname '*.wav' -o -iname '*.flac' -o -iname '*.mp3' \) 2>/dev/null | wc -l | tr -d ' ')
  else
    nac="?"
  fi
  if [[ -d "$vdir" ]]; then
    nrot=$(find "$vdir" -maxdepth 1 -type f -name 'rot_*.mp4' 2>/dev/null | wc -l | tr -d ' ')
    nmp4=$(find "$vdir" -maxdepth 1 -type f -name '*.mp4' 2>/dev/null | wc -l | tr -d ' ')
  else
    nrot="?"; nmp4="?"
  fi
  log "status $ch tracks=$nac mp4=$nmp4 (rot=$nrot) cap=4"
done

# Success of visual rotation is one line here. Failures and near-miss skips
# are Discord posts from rotate_visuals.py, not a routine status.
VISUAL_DIR="$OPS/visual-rotation"
if [[ -f "$VISUAL_DIR/rotate_visuals.py" ]]; then
  line="$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import rotate_visuals as rv; line = rv.format_weekly_visual_line(rv.load_weekly_report()); rv.publish_weekly_line(line); print(line)' "$VISUAL_DIR")"
  log "$line"
else
  log "visual (rotate_visuals.py missing)"
fi

log "weekly_pipeline done log=$LOG"
