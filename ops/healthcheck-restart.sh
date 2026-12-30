#!/usr/bin/env bash
# Docker healthcheck-based auto-restart (案3: cron safety net)
# Watchdog (ops/watchdog.sh) とは独立した二重安全ネット
# cron: */3 * * * * /home/shugo/services/aoi-broadcasting/ops/healthcheck-restart.sh >> /home/shugo/services/aoi-broadcasting/ops/healthcheck-restart.log 2>&1
set -uo pipefail

COMPOSE_DIR="$HOME/services/aoi-broadcasting"
# Discord への既存の通知経路（watchdog.sh と同じ）。webhook はこのスクリプト側が持つので、ここでは値を扱わない
ALERT_RUNNER="${ALERT_RUNNER:-/home/shugo/ops/orca-fleet/bin/run-with-alert.sh}"

log() { echo "$(date "+%Y-%m-%d %H:%M:%S") [healthcheck] $*"; }
notify() {
    log "$1"
    if [ ! -x "$ALERT_RUNNER" ]; then
        log "通知の送信処理がありません: $ALERT_RUNNER"
        return 0
    fi
    # 途中で切れた文字が混ざると Discord に拒否されるので落とす
    local msg
    msg=$(printf '%s' "$1" | iconv -c -f UTF-8 -t UTF-8 2>/dev/null)
    timeout 30 "$ALERT_RUNNER" aoi-broadcasting-healthcheck printf '%s\n' "$msg" < /dev/null > /dev/null 2>&1 || true
}

NOTIFY_INTERVAL_SECS="${NOTIFY_INTERVAL_SECS:-3600}"  # 同じ通知は1時間に1回まで
NOTIFY_MAX_PER_DAY="${NOTIFY_MAX_PER_DAY:-6}"         # 24時間に6回まで
# 直らない故障で通知が続かないようにする。止めた分もログには残す。再作成は止めない
# 使い方: notify_limited <記録の名前> <通知文>
notify_limited() {
    local state="$COMPOSE_DIR/ops/.healthcheck-notified-$1" now start=0 count=0 last=0
    now=$(date +%s)
    read -r start count last 2>/dev/null < "$state" || true
    # 記録が壊れていたら、通知する側に倒す
    [[ "$start $count $last" =~ ^[0-9]+\ [0-9]+\ [0-9]+$ ]] || { start=0; count=0; last=0; }
    if [ $((now - start)) -ge 86400 ]; then start=$now; count=0; fi
    if [ $((now - last)) -lt "$NOTIFY_INTERVAL_SECS" ] || [ "$count" -ge "$NOTIFY_MAX_PER_DAY" ]; then
        log "$2"
        log "（通知は間隔・上限のため送らない）"
        return 0
    fi
    count=$((count + 1))
    echo "$start $count $now" > "$state"
    if [ "$count" -ge "$NOTIFY_MAX_PER_DAY" ]; then
        notify "$2
🔕 上限の${NOTIFY_MAX_PER_DAY}回に達したので、この通知は最初の通知から24時間たつまで止めます"
    else
        notify "$2"
    fi
}

for ch in ch1 ch2; do
    CONTAINER="aoi-broadcasting-${ch}"

    # コンテナが存在しない場合はスキップ
    STATUS=$(docker inspect -f {{.State.Status}} "$CONTAINER" 2>/dev/null || echo "missing")
    if [ "$STATUS" = "missing" ]; then
        continue
    fi

    HEALTH=$(docker inspect -f {{.State.Health.Status}} "$CONTAINER" 2>/dev/null || echo "none")

    case "$HEALTH" in
        healthy)
            log "${ch}: healthy ✅"
            ;;
        unhealthy)
            # unhealthy検知 → コンテナ再作成
            LAST_LOG=$(docker inspect -f '{{(index .State.Health.Log 0).Output}}' "$CONTAINER" 2>/dev/null | head -c 200)
            notify_limited "$ch" "🔧 **NICTIA Radio ${ch}**: Docker healthcheck unhealthy → コンテナ再作成します
📋 healthcheck出力: ${LAST_LOG:-N/A}
⚙️ 対応: docker compose rm -sf / up -d ${ch}"
            if ! { cd "$COMPOSE_DIR" \
                && docker compose rm -sf "$ch" >> "$COMPOSE_DIR/ops/healthcheck-restart.log" 2>&1 \
                && docker compose up -d "$ch" >> "$COMPOSE_DIR/ops/healthcheck-restart.log" 2>&1; }; then
                # コンテナが無くなると次の回からは飛ばすので、ここで知らせないと誰も気づけない
                notify_limited "$ch-failed" "🚨 **NICTIA Radio ${ch}**: コンテナの再作成に失敗しました。配信が止まっている可能性があります（手動確認が必要）
📋 詳細: ops/healthcheck-restart.log"
            fi
            ;;
        starting)
            log "${ch}: starting (waiting for healthcheck)"
            ;;
        none)
            log "${ch}: no healthcheck configured (container status: ${STATUS})"
            ;;
        *)
            log "${ch}: unknown health status: ${HEALTH}"
            ;;
    esac
done
