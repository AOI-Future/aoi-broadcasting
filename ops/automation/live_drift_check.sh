#!/usr/bin/env bash
# Alert when the live checkout (~/services/aoi-broadcasting) is not clean.
#
# Runs from aoi-live-drift-check.timer. `git status --porcelain` must be empty:
# every runtime file is gitignored, so any output means someone edited or added
# files in the live tree instead of going through a PR (see
# ops/automation/README.md "配信用フォルダの運用").
#
# Notifies Discord only when the dirty set changes (and once a day while it
# stays dirty), plus once when the tree becomes clean again. A failed delivery
# leaves the state untouched so the next hourly run retries.
#
# Usage:
#   bash ops/automation/live_drift_check.sh            # check + notify
#   bash ops/automation/live_drift_check.sh --dry-run  # print, never notify

set -euo pipefail

LIVE_ROOT="${LIVE_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
STATE_DIR="${AOI_DRIFT_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/aoi-live-drift}"
ENV_FILE="${AOI_NOTIFY_ENV_FILE:-$HOME/clawd/.env}"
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
  local url
  url="$(grep '^DISCORD_WEBHOOK_URL=' "$ENV_FILE" 2>/dev/null | cut -d= -f2- || true)"
  if [[ -z "$url" ]]; then
    log "no DISCORD_WEBHOOK_URL; message only logged"
    return 0
  fi
  if python3 -c 'import json,sys; print(json.dumps({"content": sys.argv[1]}))' "$msg" \
      | curl -fsS -m 15 -H 'Content-Type: application/json' -d @- "$url" >/dev/null 2>&1; then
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
  sample="$(printf '%s\n' "$porcelain" | sed -n '1,10p')"
  notify "⚠️ **aoi-broadcasting**: 配信用フォルダ（${LIVE_ROOT}）に git 外の変更が ${count} 件あります。緊急の直接修正なら、その日のうちに PR にしてください。
\`\`\`
${sample}
\`\`\`" || exit 0
  [[ "$DRY_RUN" -eq 1 ]] || printf '%s %s\n' "$sig" "$now" > "$state"
fi
