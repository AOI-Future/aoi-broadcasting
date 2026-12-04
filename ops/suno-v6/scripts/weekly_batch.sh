#!/usr/bin/env bash
# Weekly orchestration helper (compose → human/MCP generate → deploy → video).
# Does not call Suno MCP itself; Pair with suno-prompt-composer skill.
#
# Usage:
#   weekly_batch.sh ch1 2026-W48
#   weekly_batch.sh ch2 2026-W48 --compose-only

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
CHANNEL="${1:?ch1|ch2}"
WEEK="${2:?YYYY-Www}"
shift 2 || true
COMPOSE_ONLY=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --compose-only) COMPOSE_ONLY=1; shift ;;
    *) echo "unknown: $1" >&2; exit 2 ;;
  esac
done

DRAFT="$ROOT/ops/rotation/drafts/${CHANNEL}-${WEEK}"
mkdir -p "$DRAFT"

python3 "$ROOT/.cursor/skills/suno-prompt-composer/scripts/compose_prompt.py" \
  --channel "$CHANNEL" \
  --batch 10 \
  --week "$WEEK" \
  --out-dir "$DRAFT/prompts"

echo "composed 10 prompts -> $DRAFT/prompts"
echo "next: refine Ch1 Japanese lyrics + normalize_japanese_lyrics.py"
echo "next: this-thread suno MCP audio-create per mcp-audio-create.json"
echo "next: download WAVs into $DRAFT/wav"
echo "next: python3 ops/suno-v6/scripts/deploy_tracks.py --channel $CHANNEL --src-dir $DRAFT/wav --week $WEEK"
echo "next: ops/suno-v6/scripts/deploy_video.sh $CHANNEL <source.mp4> --week $WEEK"

if [[ "$COMPOSE_ONLY" -eq 1 ]]; then
  exit 0
fi

# prune preview always safe
python3 "$ROOT/ops/suno-v6/scripts/deploy_tracks.py" \
  --channel "$CHANNEL" \
  --prune-only \
  --limit 60 \
  --week "$WEEK" \
  --dry-run \
  --no-manifest || true
