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

# --- weekly-batch gating: only the Mondays in weekly-batch-dates.txt ---------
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

PROMPT="$(cat "$PROMPT_FILE")"

# --- weekly-batch: Suno only fills what the local (ACE) tracks left open on CH1 -
# The count comes from ch1_topup.py, never from the model. Any failure means 7.
if [[ "$TASK" == "weekly-batch" ]]; then
  BATCH_START="$(date +%s)"
  COUNTS="$(python3 "$AUTO/ch1_topup.py" target --start "$BATCH_START" || true)"
  if [[ "$COUNTS" =~ ^([0-7])\ ([0-9]+|na)$ ]]; then
    CH1_SUNO="${BASH_REMATCH[1]}"
    CH1_LOCAL="${BASH_REMATCH[2]}"
  else
    CH1_SUNO=7
    CH1_LOCAL=na
  fi
  PROMPT+="

今回の曲数（スクリプトで確定済み。数え直さない・変えない）:
- Ch1: ${CH1_SUNO} 曲
- Ch2: 7 曲"
fi

CMD=(
  "$CLAUDE" -p "$PROMPT"
  --model claude-sonnet-5-5
  --allowedTools "mcp__suno__*" Bash Read Write Edit Glob Grep
  --output-format text
)

if [[ "$DRY_RUN" -eq 1 ]]; then
  printf '%q ' "${CMD[@]:0:1}"; echo "-p <$PROMPT_FILE> ${CMD[*]:3}"
  [[ "$TASK" != "weekly-batch" ]] || echo "ch1: local=$CH1_LOCAL suno=$CH1_SUNO"
  exit 0
fi

log "start task=$TASK repo=$REPO"
[[ "$TASK" != "weekly-batch" ]] || log "ch1: local=$CH1_LOCAL suno=$CH1_SUNO"
cd "$REPO"
set +e
"${CMD[@]}" 2>&1 | tee -a "$LOG"
rc=${PIPESTATUS[0]}
set -e
if [[ "$TASK" == "weekly-batch" ]]; then
  log "$(python3 "$AUTO/ch1_topup.py" summary --start "$BATCH_START" --local "$CH1_LOCAL" \
    || echo "CH1 週次結果: 集計失敗")"
fi
log "end rc=$rc"

if [[ "$TASK" == "weekly-batch" && "$rc" -eq 0 ]]; then
  : > "$STATE_DIR/weekly-batch-$TODAY.done"
fi
exit "$rc"
