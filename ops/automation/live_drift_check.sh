#!/usr/bin/env bash
# Alert when the live checkout (~/services/aoi-broadcasting) is not clean.
#
# Runs from aoi-live-drift-check.timer. `git status --porcelain` must be empty:
# every runtime file is gitignored, so any output means someone edited or added
# files in the live tree instead of going through a PR (see
# ops/automation/README.md "配信用フォルダの運用").
#
# Notifies Discord only when the dirty set changes (and once a day while it
# stays dirty), plus once when the tree becomes clean again. If the alert runner
# is missing or times out, the state stays untouched so the next hourly run
# retries. The runner does not report a rejected webhook, so that case waits for
# the daily reminder.
#
# Usage:
#   bash ops/automation/live_drift_check.sh            # check + notify
#   bash ops/automation/live_drift_check.sh --dry-run  # print, never notify

set -euo pipefail

LIVE_ROOT="${LIVE_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
STATE_DIR="${AOI_DRIFT_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/aoi-live-drift}"
# Same delivery path as ops/watchdog.sh. The runner owns the webhook; this script never sees it.
ALERT_RUNNER="${ALERT_RUNNER:-/home/shugo/ops/orca-fleet/bin/run-with-alert.sh}"
REMIND_SEC="${AOI_DRIFT_REMIND_SEC:-86400}"
DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

log() { printf '[live_drift_check] %s\n' "$*"; }

notify() {
  local msg="$1"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "DRY notify: $msg"
    return 0
  fi
  if [[ -x "$ALERT_RUNNER" ]] \
      && timeout 30 "$ALERT_RUNNER" aoi-live-drift printf '%s\n' "$msg" </dev/null >/dev/null 2>&1; then
    return 0
  fi
  log "notify failed; state not updated so the next run retries"
  return 1
}

porcelain="$(git -C "$LIVE_ROOT" status --porcelain 2>&1)" || {
  notify "🚨 **aoi-broadcasting**: git status に失敗しました（${LIVE_ROOT}）"
  exit 1
}

mkdir -p "$STATE_DIR"
state="$STATE_DIR/last"
now="$(date +%s)"
prev_sig="" prev_ts=0
if [[ -f "$state" ]]; then
  read -r prev_sig prev_ts < "$state" || true
fi

if [[ -z "$porcelain" ]]; then
  log "clean"
  if [[ -n "$prev_sig" && "$prev_sig" != "clean" ]]; then
    notify "✅ **aoi-broadcasting**: 配信用フォルダが main と同じ状態に戻りました" || exit 0
  fi
  [[ "$DRY_RUN" -eq 1 ]] || printf 'clean %s\n' "$now" > "$state"
  exit 0
fi

if command -v sha256sum >/dev/null 2>&1; then
  sig="$(printf '%s' "$porcelain" | sha256sum | cut -c1-16)"
else
  sig="$(printf '%s' "$porcelain" | shasum -a 256 | cut -c1-16)"
fi
count="$(printf '%s\n' "$porcelain" | wc -l | tr -d ' ')"
log "dirty ($count entries, sig=$sig)"
printf '%s\n' "$porcelain"

if [[ "$sig" != "$prev_sig" ]] || (( now - ${prev_ts:-0} >= REMIND_SEC )); then
  # sed reads all input (head would close the pipe early -> SIGPIPE under pipefail)
  # Short lines keep the message inside the runner's 1600-byte limit.
  sample="$(printf '%s\n' "$porcelain" | sed -n '1,10p' | cut -c1-120)"
  notify "⚠️ **aoi-broadcasting**: 配信用フォルダ（${LIVE_ROOT}）に git 外の変更が ${count} 件あります。緊急の直接修正なら、その日のうちに PR にしてください。
\`\`\`
${sample}
\`\`\`" || exit 0
  [[ "$DRY_RUN" -eq 1 ]] || printf '%s %s\n' "$sig" "$now" > "$state"
fi
