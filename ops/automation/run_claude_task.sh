#!/usr/bin/env bash
# Run a scheduled Claude Code (Sonnet 5.5) task headlessly as orca-control.
#
# Used by the system units aoi-suno-reset-check / aoi-weekly-batch, which run
# User=orca-control so the suno MCP auth (~/.claude) and docker group
# (deploy_tracks.py) are the same as in the interactive thread.
#
# usage: run_claude_task.sh <task>     task = reset-check | weekly-batch
#        run_claude_task.sh <task> --dry-run   (print the command, don't run)

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
AUTO="$REPO/ops/automation"
TASK="${1:?task required}"
DRY_RUN=0
[[ "${2:-}" == "--dry-run" ]] && DRY_RUN=1
# nexus-outcome-record
_nexus_record_aoi() {
  rc=$?
  if [[ "${NEXUS_OUTCOME_SKIP:-}" == 1 || "${DRY_RUN:-0}" == 1 ]]; then
    return 0
  fi
  case "${TASK:-}" in
    weekly-batch) src=aoi-weekly-batch ;;
    reset-check) src=aoi-suno-reset-check ;;
    *) return 0 ;;
  esac
  ver=$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo na)
  /usr/local/bin/nexus-record-outcome "$src" "$rc" "git:${ver}" || true
}
trap _nexus_record_aoi EXIT

PROMPT_FILE="$AUTO/prompts/$TASK.md"
[[ -f "$PROMPT_FILE" ]] || { echo "no prompt: $PROMPT_FILE" >&2; exit 2; }

LOG_DIR="$AUTO/logs"
STATE_DIR="$AUTO/state"
mkdir -p "$LOG_DIR" "$STATE_DIR"
TODAY="$(date +%F)"
LOG="$LOG_DIR/$TASK-$(date +%Y%m%d-%H%M%S).log"

log() { printf '[%s] %s\n' "$(date -Iseconds)" "$*" | tee -a "$LOG"; }

# --- weekly-batch gating: only the Mondays listed in PLAN-2026-12 ------------
if [[ "$TASK" == "weekly-batch" ]]; then
  DATES="$AUTO/weekly-batch-dates.txt"
  if ! grep -qx "$TODAY" <(grep -v '^#' "$DATES"); then
    log "skip: $TODAY is not a batch Monday (see $DATES)"
    NEXUS_OUTCOME_SKIP=1
    exit 0
  fi
  MARK="$STATE_DIR/weekly-batch-$TODAY.done"
  if [[ -e "$MARK" ]]; then
    log "skip: already ran today ($MARK)"
    NEXUS_OUTCOME_SKIP=1
    exit 0
  fi
fi

export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
CLAUDE="$(command -v claude || true)"
[[ -n "$CLAUDE" ]] || { log "claude CLI not found"; exit 1; }

CMD=(
  "$CLAUDE" -p "$(cat "$PROMPT_FILE")"
  --model claude-sonnet-5-5
  --allowedTools "mcp__suno__*" Bash Read Write Edit Glob Grep
  --output-format text
)

if [[ "$DRY_RUN" -eq 1 ]]; then
  printf '%q ' "${CMD[@]:0:1}"; echo "-p <$PROMPT_FILE> ${CMD[*]:3}"
  exit 0
fi

log "start task=$TASK repo=$REPO"
cd "$REPO"
set +e
"${CMD[@]}" 2>&1 | tee -a "$LOG"
rc=${PIPESTATUS[0]}
set -e
log "end rc=$rc"

if [[ "$TASK" == "weekly-batch" && "$rc" -eq 0 ]]; then
  : > "$STATE_DIR/weekly-batch-$TODAY.done"
fi
exit "$rc"
