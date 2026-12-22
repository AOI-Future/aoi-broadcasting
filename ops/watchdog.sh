#!/usr/bin/env bash
# aoi-broadcasting stream watchdog (multi-channel)
# Usage: watchdog.sh <channel>  (e.g., watchdog.sh ch1)
# cron:
#   */5 * * * * /home/shugo/services/aoi-broadcasting/ops/watchdog.sh ch1 >> /home/shugo/services/aoi-broadcasting/ops/watchdog-ch1.log 2>&1
#   */5 * * * * /home/shugo/services/aoi-broadcasting/ops/watchdog.sh ch2 >> /home/shugo/services/aoi-broadcasting/ops/watchdog-ch2.log 2>&1

set -uo pipefail

CHANNEL="${1:?Usage: watchdog.sh <channel> (e.g., ch1, ch2)}"
CONTAINER="aoi-broadcasting-${CHANNEL}"
COMPOSE_DIR="$HOME/services/aoi-broadcasting"
COMPOSE_SERVICE="$CHANNEL"
DISCORD_WEBHOOK_URL="$(grep DISCORD_WEBHOOK_URL "$HOME/clawd/.env" 2>/dev/null | cut -d= -f2-)"
LOG_PREFIX="[broadcasting-${CHANNEL}]"
YT_DLP="${YT_DLP:-/home/shugo/.local/share/yt-dlp-venv/bin/yt-dlp}"
YT_VENV_PYTHON="$COMPOSE_DIR/ops/yt-venv/bin/python3"
YT_GO_LIVE_PY="$COMPOSE_DIR/ops/yt_go_live.py"
YT_BOUND_PY="$COMPOSE_DIR/ops/yt_bound_broadcast.py"
YT_WATCH_PAGE_PY="$COMPOSE_DIR/ops/yt_watch_page.py"
# Discord への既存の通知経路。webhook はこのスクリプト側が持つので、ここでは値を扱わない
ALERT_RUNNER="${ALERT_RUNNER:-/home/shugo/ops/orca-fleet/bin/run-with-alert.sh}"

ENV_FILE="$COMPOSE_DIR/.env.${CHANNEL}"
YOUTUBE_WATCH_URL="$(grep YOUTUBE_WATCH_URL "$ENV_FILE" 2>/dev/null | cut -d= -f2-)"
YOUTUBE_CHANNEL_ID="$(grep YOUTUBE_CHANNEL_ID "$ENV_FILE" 2>/dev/null | cut -d= -f2-)"
KICK_CHANNEL_URL="$(grep KICK_CHANNEL_URL "$ENV_FILE" 2>/dev/null | cut -d= -f2-)"

ASSETS_DIR="$COMPOSE_DIR/assets/${CHANNEL}"

# ─── 0. 背景画像 PNG→JPG 自動変換 ───
# PNG背景はffmpegのloop動画生成でcolor_range=unknownになり
# YouTubeが映像として認識できない問題の根本対策
ensure_jpg_background() {
    local png_file jpg_file
    png_file=$(find "$ASSETS_DIR" -maxdepth 1 -name "*.png" ! -name "*.disabled" ! -name "*.bak*" -print -quit 2>/dev/null)
    jpg_file="$ASSETS_DIR/background.jpg"

    if [ -z "$png_file" ]; then return 0; fi

    # JPGが既に存在し、PNGより新しければスキップ
    if [ -f "$jpg_file" ] && [ "$jpg_file" -nt "$png_file" ]; then return 0; fi

    log "PNG背景を検知: $(basename "$png_file") → JPGに変換します"
    if python3 -c "
from PIL import Image
import sys
img = Image.open(sys.argv[1])
img.convert('RGB').save(sys.argv[2], quality=90)
" "$png_file" "$jpg_file" 2>/dev/null; then
        mv "$png_file" "${png_file}.disabled"
        log "背景画像を変換しました: $(basename "$png_file") → background.jpg"
        notify "🖼️ **NICTIA Radio ${CHANNEL}**: PNG背景をJPGに自動変換しました → コンテナ再作成します"
        do_restart "PNG→JPG background conversion"
        exit 0
    else
        log "WARNING: PNG→JPG変換に失敗しました"
    fi
}

LV1_FAIL_STATE="$COMPOSE_DIR/ops/.watchdog-fail-lv1-${CHANNEL}"
LV2_FAIL_STATE="$COMPOSE_DIR/ops/.watchdog-fail-lv2-${CHANNEL}"
LV2_RESTART_COUNT_FILE="$COMPOSE_DIR/ops/.watchdog-lv2-restarts-${CHANNEL}"
COOLDOWN_FILE="$COMPOSE_DIR/ops/.watchdog-cooldown-${CHANNEL}"
LOG_TS_FILE="$COMPOSE_DIR/ops/.last-log-ts-${CHANNEL}"
LV2_INCONCLUSIVE_STATE="$COMPOSE_DIR/ops/.watchdog-lv2-inconclusive-${CHANNEL}"
WAS_LIVE_RECOVERY_FILE="$COMPOSE_DIR/ops/.watchdog-was-live-recovery-${CHANNEL}"
LV2_UNKNOWN_STATE="$COMPOSE_DIR/ops/.watchdog-lv2-unknown-${CHANNEL}"
CAP_NOTIFIED_FILE="$COMPOSE_DIR/ops/.watchdog-notified-cap-${CHANNEL}"
START_FAIL_NOTIFIED_FILE="$COMPOSE_DIR/ops/.watchdog-notified-start-${CHANNEL}"
LOG_STALE_SECS=600  # 10分
COOLDOWN_SECS=900   # 再起動後15分はLv2チェック抑制
LV2_MAX_RESTARTS=6  # Lv2起因の再起動は最大6回/日。超過後は通知のみ
LV2_RESTART_RESET_SECS=86400  # 24時間でカウンタリセット

log()    { echo "$(date '+%Y-%m-%d %H:%M:%S') $LOG_PREFIX $*"; }
notify() {
    local msg="$1"
    log "$msg"
    if [ -n "${DISCORD_WEBHOOK_URL:-}" ]; then
        local escaped
        escaped=$(printf '%s' "$msg" | sed 's/"/\\"/g' | tr '\n' ' ')
        curl -s -X POST -H "Content-Type: application/json" \
            -d "{\"content\": \"$escaped\"}" \
            "$DISCORD_WEBHOOK_URL" > /dev/null 2>&1 || true
    elif [ -x "${ALERT_RUNNER:-}" ]; then
        # 途中で切れた文字が混ざると Discord に拒否されるので落とす
        msg=$(printf '%s' "$msg" | iconv -c -f UTF-8 -t UTF-8 2>/dev/null)
        timeout 30 "$ALERT_RUNNER" "aoi-broadcasting-${CHANNEL}" printf '%s\n' "$msg" > /dev/null 2>&1 || true
    fi
}
# 同じ警告を繰り返さない: 前回から $2 秒たっていれば 0 を返し、時刻を記録する
notify_due() {
    local last now
    last=$(cat "$1" 2>/dev/null || echo 0)
    now=$(date +%s)
    [ $((now - last)) -ge "$2" ] || return 1
    echo "$now" > "$1"
}

get_fail_count() { cat "$1" 2>/dev/null || echo 0; }
set_fail_count() { echo "$2" > "$1"; }
reset_fail()     { rm -f "$1"; }

in_cooldown() {
    if [ ! -f "$COOLDOWN_FILE" ]; then return 1; fi
    local cooldown_ts now elapsed
    cooldown_ts=$(cat "$COOLDOWN_FILE" 2>/dev/null || echo 0)
    now=$(date +%s)
    elapsed=$((now - cooldown_ts))
    if [ "$elapsed" -lt "$COOLDOWN_SECS" ]; then
        log "In cooldown (${elapsed}s / ${COOLDOWN_SECS}s since last restart). Skipping Lv2."
        return 0
    fi
    rm -f "$COOLDOWN_FILE"
    return 1
}

start_cooldown() { date +%s > "$COOLDOWN_FILE"; }

# RTMP接続状態を取得（診断情報用）
rtmp_status() {
    local connected
    connected=$(docker exec "$CONTAINER" python3 -c "
for fname in ['/proc/net/tcp', '/proc/net/tcp6']:
    try:
        with open(fname) as f:
            for line in f:
                p = line.split()
                if len(p) < 4: continue
                if p[3] == '01':
                    rport = int(p[2].split(':')[1], 16)
                    if rport in [1935, 443]:
                        print(f'port {rport}')
    except: pass
" 2>/dev/null | paste -sd ',' -)
    echo "${connected:-なし}"
}

# 最後のフレーム番号を取得（診断情報用）
last_frame() {
    docker logs --tail=5 "$CONTAINER" 2>&1 \
        | grep -oP 'frame=\s*\K[0-9]+' | tail -1 || echo "不明"
}

# コンテナ完全再作成（restart ではなく rm + up で RTMP 接続を新規確立）
# 配信枠を作り直す（yt_go_live.py は今の枠を終了させる）のは、今の枠の配信なしを確認できたときだけ。
# 枠が生きている・判断できないときは、枠を残してコンテナだけ作り直す。
# $2=if-dead: 枠の配信なしを確認できなければ、コンテナにも触らず中止する
# 戻り値: 0=再作成した, 1=再作成したがライブ未確認, 2=中止
do_restart() {
    local reason="$1" keep_frame=0
    if [ -n "${YOUTUBE_WATCH_URL:-}" ]; then
        own_frame_state
        if [ "$FRAME_STATE" != "offline" ]; then
            if [ "${2:-}" = "if-dead" ]; then
                log "Restart cancelled: frame is ${FRAME_STATE} (${FRAME_WHY})"
                return 2
            fi
            keep_frame=1
        fi
    fi
    log "Recreating container ($reason)..."

    # Step 1: コンテナ停止（RTMP切断）
    cd "$COMPOSE_DIR" \
        && docker compose rm -sf $COMPOSE_SERVICE >> "$COMPOSE_DIR/ops/watchdog-${CHANNEL}.log" 2>&1
    rm -f "$LOG_TS_FILE"

    # Step 2: YouTube Data API — 旧broadcast終了 + 新broadcast作成
    # ※ docker compose up -d の前に実行することが必須:
    #   up -d 後だとRTMPが旧broadcastに再接続し、enableAutoStartが発火しない
    if [ "$keep_frame" -eq 0 ] && [ -x "${YT_VENV_PYTHON:-}" ] && [ -f "${YT_GO_LIVE_PY:-}" ]; then
        log "Pre-start: calling yt_go_live.py (end old + create new broadcast)..."
        local api_output api_rc api_url
        local no_monetize_flag=""
        local yt_no_monetize
        yt_no_monetize="$(grep '^YT_NO_MONETIZE=' "$ENV_FILE" 2>/dev/null | cut -d= -f2-)"
        [ "$yt_no_monetize" = "true" ] && no_monetize_flag="--no-monetize"
        api_output=$("$YT_VENV_PYTHON" "$YT_GO_LIVE_PY" \
            --channel "${CHANNEL^^}" --env-file "$ENV_FILE" ${no_monetize_flag} 2>&1)
        api_rc=$?
        echo "$api_output" | tail -10 | while IFS= read -r line; do log "$line"; done
        if [ $api_rc -eq 0 ]; then
            api_url=$(echo "$api_output" | grep '^WATCH_URL=' | cut -d= -f2-)
            # Step 3: コンテナ起動（RTMP接続 → enableAutoStart → 自動Go Live）
            docker compose up -d $COMPOSE_SERVICE >> "$COMPOSE_DIR/ops/watchdog-${CHANNEL}.log" 2>&1
            start_cooldown
            notify "✅ **NICTIA Radio ${CHANNEL}**: YouTube Data API で broadcast 作成
📋 WATCH_URL: ${api_url:-不明}
⚡ enableAutoStart=True / 公開設定済み — RTMP active 後に自動 Go Live"
            if echo "$api_output" | grep -q '^SYNTHETIC_MEDIA=failed'; then
                notify "⚠️ **NICTIA Radio ${CHANNEL}**: 新しい配信枠に AI 開示を設定できませんでした（配信は継続）
📋 YouTube Studio で「改変または合成されたコンテンツ」を「はい」にしてください: ${api_url:-不明}"
            fi
            clear_was_live_recovery
            return 0
        fi
        log "WARNING: yt_go_live.py failed (rc=$api_rc) — falling back to yt-dlp polling..."
    fi

    # Step 3 (フォールバック): コンテナ起動
    docker compose up -d $COMPOSE_SERVICE >> "$COMPOSE_DIR/ops/watchdog-${CHANNEL}.log" 2>&1
    start_cooldown

    if [ "$keep_frame" -eq 1 ]; then
        notify "♻️ **NICTIA Radio ${CHANNEL}**: コンテナだけ作り直しました（配信枠はそのまま: ${FRAME_WHY}）"
        return 0
    fi

    # ── フォールバック: 今の枠が配信に戻るのを待つ ──
    # YouTube Data API 未設定時 or API 失敗時に使用
    # 別の枠を見つけても、自分の枠と確かめられないので WATCH_URL は書き換えない
    local own_id attempt max_attempts=20 poll_interval=30
    own_id=$(watch_id "${YOUTUBE_WATCH_URL:-}")
    if [ -n "$own_id" ]; then
        log "Post-restart: waiting for the current frame to go live (max $((max_attempts * poll_interval))s)..."
        for attempt in $(seq 1 $max_attempts); do
            sleep $poll_interval
            page_state "$own_id"
            if [ "$PAGE_STATE" = "live" ]; then
                notify "✅ **NICTIA Radio ${CHANNEL}**: コンテナ再作成後、今の枠の配信再開を確認（約$((attempt * poll_interval))秒）"
                clear_was_live_recovery
                return 0
            fi
        done
    fi
    notify "🚨 **NICTIA Radio ${CHANNEL}**: コンテナは作り直しましたが、配信枠を作れず、配信再開を確認できません
💡 YouTube の認証（yt_auth.py）と配信枠を確認してください"
    return 1
}

set_inconclusive_marker() { date +%s > "$LV2_INCONCLUSIVE_STATE"; }
clear_inconclusive_marker() { rm -f "$LV2_INCONCLUSIVE_STATE"; }
should_notify_inconclusive() {
    if [ ! -f "$LV2_INCONCLUSIVE_STATE" ]; then
        return 0
    fi
    local last_ts now
    last_ts=$(cat "$LV2_INCONCLUSIVE_STATE" 2>/dev/null || echo 0)
    now=$(date +%s)
    [ $((now - last_ts)) -ge 21600 ]
}

# was_live 復旧済みマーカー: 再作成後に旧 URL が stale なのは既知
# TTL: 30分後に自動解除（永続化防止）
WAS_LIVE_RECOVERY_TTL=1800
mark_was_live_recovery() { date +%s > "$WAS_LIVE_RECOVERY_FILE"; }
clear_was_live_recovery() { rm -f "$WAS_LIVE_RECOVERY_FILE"; }
in_was_live_recovery() {
    [ -f "$WAS_LIVE_RECOVERY_FILE" ] || return 1
    local marker_ts now elapsed
    marker_ts=$(cat "$WAS_LIVE_RECOVERY_FILE" 2>/dev/null || echo 0)
    now=$(date +%s)
    elapsed=$((now - marker_ts))
    if [ "$elapsed" -ge "$WAS_LIVE_RECOVERY_TTL" ]; then
        log "was_live recovery TTL expired (${elapsed}s >= ${WAS_LIVE_RECOVERY_TTL}s). Clearing marker."
        clear_was_live_recovery
        return 1
    fi
    return 0
}

# ─── 配信枠の確認 ───
# yt-dlp と視聴ページの2つの方法で見て、live / offline / unknown を決める。
#   live    どちらかで配信中と分かった
#   offline 両方で配信なしと分かった
#   unknown それ以外（片方しか分からない、食い違う、bot 確認、通信エラーなど）

watch_id() {
    printf '%s\n' "$1" | sed -nE 's#^.*(/live/|[?&]v=|youtu\.be/)([A-Za-z0-9_-]{11}).*$#\2#p' | head -1
}

# 視聴ページ → PAGE_STATE, PAGE_WHY
page_state() {
    local out
    out=$(curl -s -m 20 -H "Accept-Language: en" "https://www.youtube.com/watch?v=$1" \
        | python3 "$YT_WATCH_PAGE_PY" "$1" "${YOUTUBE_CHANNEL_ID:-}" 2>/dev/null)
    PAGE_STATE="${out%%$'\t'*}"
    PAGE_WHY="${out#*$'\t'}"
    case "$PAGE_STATE" in
        live|offline) ;;
        *) PAGE_STATE=unknown; PAGE_WHY="${PAGE_WHY:-視聴ページを読めない}" ;;
    esac
}

# yt-dlp → YTDLP_STATE, YTDLP_WHY
YTDLP_OFFLINE_RE="live stream recording is not available|video is unavailable|video isn.t available anymore|video unavailable|live event has ended|not currently live|begin in a few|live event will begin"
ytdlp_state() {
    local url="$1" id="$2" output rc live_status got_id got_channel
    YTDLP_STATE=unknown
    output=$(timeout 60 "$YT_DLP" --no-warnings -j "$url" 2>&1)
    rc=$?
    if [ $rc -ne 0 ]; then
        YTDLP_WHY=$(printf '%s\n' "$output" | grep -i "ERROR" | head -1 | cut -c1-80)
        YTDLP_WHY="${YTDLP_WHY:-取得失敗 rc=$rc}"
        if printf '%s\n' "$output" | grep -qiE "$YTDLP_OFFLINE_RE"; then YTDLP_STATE=offline; fi
        return
    fi
    read -r live_status got_id got_channel < <(printf '%s' "$output" | python3 -c "
import json, sys
d = json.load(sys.stdin)
print(d.get('live_status') or '-', d.get('id') or '-', d.get('channel_id') or '-')" 2>/dev/null)
    if [ "${got_id:-}" != "$id" ]; then
        YTDLP_WHY="yt-dlp が別の動画を返した"
        return
    fi
    if [ -n "${YOUTUBE_CHANNEL_ID:-}" ] && [ "$got_channel" != "-" ] && [ "$got_channel" != "$YOUTUBE_CHANNEL_ID" ]; then
        YTDLP_WHY="yt-dlp のチャンネルが一致しない"
        return
    fi
    YTDLP_WHY="live_status=${live_status}"
    case "$live_status" in
        is_live)
            # is_live でも映像が届いていない（ゴースト配信）ことがある
            check_hls_delivery "$url"
            if [ $? -eq 1 ]; then
                YTDLP_STATE=offline
                YTDLP_WHY="ゴースト配信（is_live だが映像未配信）"
            else
                YTDLP_STATE=live
            fi
            ;;
        was_live|post_live)
            YTDLP_STATE=offline
            YTDLP_WHY="ライブ終了 (live_status=${live_status})"
            ;;
    esac
}

# 2つの方法を合わせる → FRAME_STATE, FRAME_WHY
frame_state() {
    local url="$1" id
    id=$(watch_id "$url")
    FRAME_STATE=unknown
    if [ -z "$id" ]; then
        FRAME_WHY="YOUTUBE_WATCH_URL から動画IDを読めない"
        return
    fi
    ytdlp_state "$url" "$id"
    if [ "$YTDLP_STATE" = "live" ]; then
        FRAME_STATE=live
        FRAME_WHY="yt-dlp で配信中"
        return
    fi
    page_state "$id"
    FRAME_WHY="yt-dlp: ${YTDLP_WHY} / 視聴ページ: ${PAGE_WHY}"
    if [ "$YTDLP_STATE" = "offline" ] && [ "$PAGE_STATE" = "offline" ]; then
        FRAME_STATE=offline
    elif [ "$YTDLP_STATE" = "unknown" ] && [ "$PAGE_STATE" = "live" ]; then
        FRAME_STATE=live
    fi
}

# 映像の配信先 URL を取れるか。returns: 0=配信中, 1=未到達, 2=判定不能
check_hls_delivery() {
    local output rc
    output=$(timeout 30 "$YT_DLP" --no-warnings -g "$1" 2>&1)
    rc=$?
    if [ $rc -eq 0 ] && printf '%s\n' "$output" | grep -q '^http'; then
        return 0
    fi
    if printf '%s\n' "$output" | grep -qiE "$YTDLP_OFFLINE_RE"; then
        return 1
    fi
    log "HLS delivery check: inconclusive (rc=$rc)"
    return 2
}

# 今の枠が配信していないとき、同じ stream key の新しい枠があるかを調べる。
# 書き換えるのは API で自分の枠と確定できたときだけ。
# returns: 0=自分の新しい枠に切り替えた, 1=配信なし, 2=判断できない
#   （別の配信があり自分のものか分からない、または API は自分の枠を配信中と返している）
resolve_offline_frame() {
    local own_id out ids id other own_active=0 own_page_why="$PAGE_WHY"
    own_id=$(watch_id "$YOUTUBE_WATCH_URL")
    if [ -x "$YT_VENV_PYTHON" ] && [ -f "$YT_BOUND_PY" ] \
        && out=$(timeout 60 "$YT_VENV_PYTHON" "$YT_BOUND_PY" --channel "${CHANNEL^^}" --env-file "$ENV_FILE" 2>/dev/null); then
        ids=$(printf '%s\n' "$out" | sed -nE 's/^BOUND_ID=([A-Za-z0-9_-]{11})$/\1/p')
        for id in $ids; do
            if [ "$id" = "$own_id" ]; then own_active=1; continue; fi
            page_state "$id"
            if [ "$PAGE_STATE" = "live" ]; then
                YOUTUBE_WATCH_URL="https://youtube.com/live/${id}"
                sed -i "s|^YOUTUBE_WATCH_URL=.*|YOUTUBE_WATCH_URL=${YOUTUBE_WATCH_URL}|" "$ENV_FILE"
                notify "🔄 **NICTIA Radio ${CHANNEL}**: 同じ stream key の新しい枠を確認し、YOUTUBE_WATCH_URL を更新しました
📋 ${own_id} → ${id}"
                return 0
            elif [ "$PAGE_STATE" = "unknown" ]; then
                FRAME_WHY="${FRAME_WHY} / 同じ stream key の別の枠 ${id} の状態が分からない"
                return 2
            fi
        done
        # API では配信中なのに「終了」「枠が無い」と見えるなら、見る側の誤りかもしれない。枠を終わらせない。
        # 映像が来ていないだけの枠（ゴースト配信）は API でも配信中のままなので、これまでどおり作り直す
        if [ "$own_active" -eq 1 ] && [[ "$YTDLP_WHY" != "ゴースト配信"* ]]; then
            case "$own_page_why" in
                "ライブ終了"*|"枠が無い"*)
                    FRAME_WHY="${FRAME_WHY} / API では自分の枠が配信中"
                    return 2
                    ;;
            esac
        fi
        return 1
    fi
    # API で確かめられない。チャンネルに別の配信があれば、それが自分の枠かもしれない
    [ -n "${YOUTUBE_CHANNEL_ID:-}" ] || return 1
    other=$(timeout 60 "$YT_DLP" --no-warnings --flat-playlist -j "https://www.youtube.com/channel/${YOUTUBE_CHANNEL_ID}/live" 2>/dev/null \
        | python3 -c "
import json, sys
d = json.load(sys.stdin)
print(d.get('id') or '' if d.get('live_status') == 'is_live' else '')" 2>/dev/null)
    if [ -n "$other" ] && [ "$other" != "$own_id" ]; then
        FRAME_WHY="${FRAME_WHY} / 同じチャンネルで別の配信 ${other} が動いているが、この局の枠か確かめられない（YOUTUBE_WATCH_URL は書き換えていない）"
        return 2
    fi
    return 1
}

# この局の枠の状態 → FRAME_STATE, FRAME_WHY（監視先が古いだけなら、新しい枠に切り替えて live）
own_frame_state() {
    frame_state "${YOUTUBE_WATCH_URL:-}"
    [ "$FRAME_STATE" = "offline" ] || return 0
    resolve_offline_frame
    case $? in
        0) FRAME_STATE=live; FRAME_WHY="同じ stream key の新しい枠に切り替え" ;;
        2) FRAME_STATE=unknown ;;
    esac
}

# Migrate old fail state files
rm -f "$COMPOSE_DIR/ops/.watchdog-fail" "$COMPOSE_DIR/ops/.watchdog-fail-${CHANNEL}"


# ─── 0. PNG背景の自動変換 ───
ensure_jpg_background

# ─── 1. コンテナ起動確認 ───
STATUS=$(docker inspect -f '{{.State.Status}}' "$CONTAINER" 2>/dev/null || echo "missing")
if [ "$STATUS" != "running" ]; then
    log "Container is $STATUS. Starting..."
    cd "$COMPOSE_DIR" && docker compose up -d "$COMPOSE_SERVICE" >> "$COMPOSE_DIR/ops/watchdog-${CHANNEL}.log" 2>&1
    NEW_STATUS=$(docker inspect -f '{{.State.Status}}' "$CONTAINER" 2>/dev/null || echo "missing")
    if [ "$NEW_STATUS" = "running" ]; then
        notify "♻️ **NICTIA Radio ${CHANNEL}**: コンテナ停止を検知→起動しました
📋 検知内容: コンテナ状態 = \`$STATUS\`"
        reset_fail "$LV1_FAIL_STATE"
        reset_fail "$LV2_FAIL_STATE"
        clear_inconclusive_marker
        clear_was_live_recovery
        rm -f "$LOG_TS_FILE" "$START_FAIL_NOTIFIED_FILE"
        start_cooldown
    elif notify_due "$START_FAIL_NOTIFIED_FILE" 3600; then
        notify "🚨 **NICTIA Radio ${CHANNEL}**: コンテナ起動失敗。手動確認が必要です"
    fi
    exit 0
fi

# ─── 2. ffmpegハング検知（ログ更新停止チェック） ───
RECENT_LOG=$(docker logs --since="${LOG_STALE_SECS}s" "$CONTAINER" 2>&1 | wc -c)

if [ "$RECENT_LOG" -gt 0 ]; then
    echo "$(date +%s)" > "$LOG_TS_FILE"
    log "ffmpeg OK (log active, ${RECENT_LOG} bytes in last ${LOG_STALE_SECS}s)"
    reset_fail "$LV1_FAIL_STATE"
else
    LAST_TS=$(cat "$LOG_TS_FILE" 2>/dev/null || echo 0)
    NOW=$(date +%s)
    ELAPSED=$((NOW - LAST_TS))
    FAIL_COUNT=$(get_fail_count "$LV1_FAIL_STATE")

    if [ "$FAIL_COUNT" -eq 0 ]; then
        log "ffmpeg log stale (${ELAPSED}s). Will recheck next cycle."
        set_fail_count "$LV1_FAIL_STATE" 1
        exit 0
    fi

    # 診断情報を収集してから再起動
    RTMP=$(rtmp_status)
    FRAME=$(last_frame)
    ELAPSED_MIN=$(( ELAPSED / 60 ))

    notify "⚠️ **NICTIA Radio ${CHANNEL}**: ffmpegが応答停止 → コンテナ再作成します
📋 検知内容: ffmpegログが約${ELAPSED_MIN}分間 無更新（閾値: ${LOG_STALE_SECS}秒×2サイクル）
🔌 RTMP接続: ${RTMP}（TCP keepaliveで維持されていても内部ハングの可能性あり）
🎞️ 最終フレーム: ${FRAME}
⚙️ 対応: docker compose rm -sf / up -d $COMPOSE_SERVICE"
    do_restart "ffmpeg log stale"
    reset_fail "$LV1_FAIL_STATE"
    reset_fail "$LV2_FAIL_STATE"
    clear_inconclusive_marker
    clear_was_live_recovery
    exit 0
fi

# ─── 3. Lv2: 視聴者側到達確認（URLが設定済みの場合のみ） ───
# クールダウン中はスキップ
if in_cooldown; then
    exit 0
fi

LV2_FAIL=0
LV2_INCONCLUSIVE=0
LV2_DETAILS=""
LV2_INCONCLUSIVE_DETAILS=""

check_kick() {
    local url="$1"
    if [ -z "$url" ]; then return 0; fi
    local output
    output=$("$YT_DLP" --no-warnings --simulate --playlist-items 1 "$url" 2>&1)
    local rc=$?
    if [ $rc -eq 0 ]; then
        log "Lv2 Kick: stream reachable ✅"
        return 0
    else
        local reason
        reason=$(echo "$output" | grep -i "ERROR\|not live\|offline" | head -1 | cut -c1-80)
        # Kick 側が配信なしと答え、手元でも Kick への接続（443）だけが切れているときに限り停止とみなす
        if echo "$output" | grep -qiE "not currently live|not live|offline" \
            && [[ "$RTMP" == *"port 1935"* && "$RTMP" != *"port 443"* ]]; then
            LV2_DETAILS="${LV2_DETAILS}Kick: ❌ ${reason:-取得失敗}・接続なし / "
            log "Lv2 Kick: offline ❌ ($reason)"
            return 1
        fi
        LV2_INCONCLUSIVE_DETAILS="${LV2_INCONCLUSIVE_DETAILS}Kick: ⚠️ ${reason:-取得失敗} / "
        log "Lv2 Kick: inconclusive ⚠️ ($reason)"
        return 2
    fi
}

RTMP="$(rtmp_status)"
YT_OFFLINE=0

if [ -n "${YOUTUBE_WATCH_URL:-}" ] || [ -n "${YOUTUBE_CHANNEL_ID:-}" ]; then
    own_frame_state
    if [ "$FRAME_STATE" = "offline" ] && in_was_live_recovery; then
        # 直前に作り直したが新しい枠を作れなかった。すぐ繰り返しても直らない
        FRAME_STATE=unknown
        FRAME_WHY="${FRAME_WHY} / 作り直した直後のため様子見"
    fi
    case "$FRAME_STATE" in
        live)
            log "Lv2 YouTube: live ✅ (${FRAME_WHY})"
            clear_was_live_recovery
            ;;
        offline)
            log "Lv2 YouTube: offline ❌ (${FRAME_WHY})"
            YT_OFFLINE=1
            LV2_FAIL=$((LV2_FAIL + 1))
            LV2_DETAILS="${LV2_DETAILS}YouTube: ❌ ${FRAME_WHY} / "
            ;;
        *)
            log "Lv2 YouTube: unknown ⚠️ (${FRAME_WHY})"
            LV2_INCONCLUSIVE=$((LV2_INCONCLUSIVE + 1))
            LV2_INCONCLUSIVE_DETAILS="${LV2_INCONCLUSIVE_DETAILS}YouTube: ⚠️ ${FRAME_WHY} / "
            ;;
    esac
fi
if [ -n "${KICK_CHANNEL_URL:-}" ]; then
    check_kick "$KICK_CHANNEL_URL"
    case $? in
        1) LV2_FAIL=$((LV2_FAIL + 1)) ;;
        2) LV2_INCONCLUSIVE=$((LV2_INCONCLUSIVE + 1)) ;;
    esac
fi

# 不明: 作り直さない。3サイクル続いたら警告し、以後は6時間に1回
if [ "$LV2_FAIL" -eq 0 ] && [ "$LV2_INCONCLUSIVE" -gt 0 ]; then
    reset_fail "$LV2_FAIL_STATE"
    UNKNOWN_COUNT=$(( $(get_fail_count "$LV2_UNKNOWN_STATE") + 1 ))
    set_fail_count "$LV2_UNKNOWN_STATE" "$UNKNOWN_COUNT"
    log "Lv2 unknown count: ${UNKNOWN_COUNT} (RTMP: ${RTMP}). Not restarting."
    if [ "$UNKNOWN_COUNT" -ge 3 ] && should_notify_inconclusive; then
        UNKNOWN_WHAT="配信中かどうか"
        UNKNOWN_HINT="視聴ページで配信を確認し、枠が変わっていれば YOUTUBE_WATCH_URL を直してください"
        if [ "${FRAME_STATE:-}" != "unknown" ]; then
            # YouTube は配信中か対象外で、分からないのは Kick だけ
            UNKNOWN_WHAT="Kick の配信状態"
            UNKNOWN_HINT="Kick の配信ページを確認してください"
            [ "${FRAME_STATE:-}" = "live" ] && UNKNOWN_HINT="${UNKNOWN_HINT}（YouTube は配信中）"
        fi
        notify "⚠️ **NICTIA Radio ${CHANNEL}**: ${UNKNOWN_WHAT}を${UNKNOWN_COUNT}回続けて確認できません（作り直しはしていません）
📋 検知内容: ${LV2_INCONCLUSIVE_DETAILS}
🔌 RTMP接続: ${RTMP}
💡 ${UNKNOWN_HINT}"
        set_inconclusive_marker
    fi
    exit 0
fi

if [ "$LV2_FAIL" -gt 0 ]; then
    reset_fail "$LV2_UNKNOWN_STATE"
    FAIL_COUNT=$(get_fail_count "$LV2_FAIL_STATE")
    FAIL_COUNT=$((FAIL_COUNT + 1))
    set_fail_count "$LV2_FAIL_STATE" "$FAIL_COUNT"

    # Lv2再起動カウンタを確認（無限再起動ループ防止）
    LV2_RESTART_TS=0
    LV2_RESTARTS=0
    if [ -f "$LV2_RESTART_COUNT_FILE" ]; then
        LV2_RESTART_TS=$(head -1 "$LV2_RESTART_COUNT_FILE" 2>/dev/null || echo 0)
        LV2_RESTARTS=$(tail -1 "$LV2_RESTART_COUNT_FILE" 2>/dev/null || echo 0)
        # 24時間経過でリセット
        NOW_TS=$(date +%s)
        if [ $((NOW_TS - LV2_RESTART_TS)) -ge "$LV2_RESTART_RESET_SECS" ]; then
            LV2_RESTARTS=0
            LV2_RESTART_TS=$NOW_TS
        fi
    fi

    if [ "$FAIL_COUNT" -lt 3 ]; then
        # 初回のみ通知、2回目はサイレント。上限到達中は再起動しないので、初回も通知しない
        if [ "$FAIL_COUNT" -eq 1 ] && [ "$LV2_RESTARTS" -lt "$LV2_MAX_RESTARTS" ]; then
            notify "👁️ **NICTIA Radio ${CHANNEL}**: 視聴者側チェックで異常を検知（様子見中）
📋 検知内容: ${LV2_DETAILS}
🔌 RTMP接続: ${RTMP}
⏳ 3サイクル連続（約15分）で異常なら再起動します"
        else
            log "Lv2 fail count: $FAIL_COUNT/3 (waiting)"
        fi
        exit 0
    fi

    # 3サイクル連続失敗 → コンテナ再作成（ただし上限あり）
    FRAME=$(last_frame)

    if [ "$LV2_RESTARTS" -ge "$LV2_MAX_RESTARTS" ]; then
        # 再起動上限到達 → 通知のみ（再起動しない）。通知は6時間に1回
        log "Lv2 restart limit reached (${LV2_RESTARTS}/${LV2_MAX_RESTARTS}): ${LV2_DETAILS}"
        notify_due "$CAP_NOTIFIED_FILE" 21600 && notify "🔇 **NICTIA Radio ${CHANNEL}**: 視聴者側から到達不可が継続中（再起動上限${LV2_MAX_RESTARTS}回/日に到達済み）
📋 検知内容: ${LV2_DETAILS}
🔌 RTMP接続: ${RTMP}
🎞️ 最終フレーム: ${FRAME}
💡 RTMP接続が確立中の場合、YouTube/Kick側のライブイベント設定を確認してください"
        reset_fail "$LV2_FAIL_STATE"
    else
        # コンテナ再作成実行
        # 成否にかかわらず1日の上限に数える。途中で落ちても数え漏れないよう、先に記録する
        COUNT_BEFORE=$(cat "$LV2_RESTART_COUNT_FILE" 2>/dev/null)
        LV2_RESTARTS=$((LV2_RESTARTS + 1))
        printf '%s\n%s\n' "$(date +%s)" "$LV2_RESTARTS" > "$LV2_RESTART_COUNT_FILE"

        notify "🚨 **NICTIA Radio ${CHANNEL}**: 視聴者側から3サイクル連続で到達不可 → コンテナ再作成します（24時間で${LV2_RESTARTS}/${LV2_MAX_RESTARTS}回目）
📋 検知内容: ${LV2_DETAILS}
🔌 RTMP接続: ${RTMP}
🎞️ 最終フレーム: ${FRAME}
⚙️ 対応: docker compose rm -sf / up -d $COMPOSE_SERVICE"
        # YouTube が原因のときは、直前にもう一度見て配信なしのままの場合だけ作り直す
        RESTART_MODE=""
        [ "$YT_OFFLINE" -eq 1 ] && RESTART_MODE="if-dead"
        do_restart "viewer-side unreachable" "$RESTART_MODE"
        restart_rc=$?
        reset_fail "$LV2_FAIL_STATE"
        clear_inconclusive_marker

        if [ $restart_rc -eq 2 ]; then
            # 何も触っていないので、数えた分を戻す
            if [ -n "$COUNT_BEFORE" ]; then
                printf '%s\n' "$COUNT_BEFORE" > "$LV2_RESTART_COUNT_FILE"
            else
                rm -f "$LV2_RESTART_COUNT_FILE"
            fi
            notify "ℹ️ **NICTIA Radio ${CHANNEL}**: 直前の確認で配信なしと言い切れなくなったため、作り直しを中止しました（${FRAME_WHY}）"
        else
            [ $restart_rc -eq 1 ] && mark_was_live_recovery
            log "Restart done (rc=${restart_rc}). Restart count: ${LV2_RESTARTS}/${LV2_MAX_RESTARTS}"
        fi
    fi
else
    # Lv2 OK → カウンタリセット
    reset_fail "$LV2_FAIL_STATE"
    reset_fail "$LV2_UNKNOWN_STATE"
    clear_inconclusive_marker
    rm -f "$CAP_NOTIFIED_FILE"
fi
