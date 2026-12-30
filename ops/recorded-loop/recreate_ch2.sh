#!/usr/bin/env bash
# CH2 のコンテナを作り直す。その間だけ CH2 の見張り（watchdog の timer）を止め、終わったら必ず戻す。
# 止めないと、作り直しの十数秒に見張りの5分ごとの実行が重なり、「停止を検知→起動」と誤って知らせる。
# CH1 の見張り、healthcheck-restart.sh、container-events-handler.sh には触らない
# （後の2つは unhealthy のときだけ動くので、作り直しでは動かない）。
#
# Usage: bash ops/recorded-loop/recreate_ch2.sh [docker compose up に足す引数。例: --no-build]
# 終了コード: 0=作り直して見張りも戻した
#             1=作り直しに失敗した、または見張りを戻せなかった（要確認）
#             2=始めていない（コンテナには触っていない）
set -uo pipefail

TIMER="aoi-broadcasting-watchdog@ch2.timer"
SERVICE="aoi-broadcasting-watchdog@ch2.service"
NET="aoi-ch2-watchdog-restore"   # このスクリプトごと消えたときに、見張りを戻す予約
NET_AFTER=15min
IDLE_TRIES="${IDLE_TRIES:-60}"   # 動いている最中の見張りを待つ回数（2秒ごと）

cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 2
sc() { systemctl --user "$@"; }

# 見張りを戻し、動いていることを確かめてから予約を消す。戻せなければ予約は残す
restore() {
    local rc=$?
    trap - EXIT
    trap '' HUP INT TERM   # 戻している途中では止まらない
    if sc start "$TIMER" && sc is-active --quiet "$TIMER"; then
        sc stop "$NET.timer" 2>/dev/null
        echo "OK: CH2 の見張りを戻した"
    else
        echo "失敗: CH2 の見張りを戻せない。手で戻す: systemctl --user start $TIMER" >&2
        rc=1
    fi
    exit "$rc"
}

if ! sc is-enabled --quiet "$TIMER"; then
    echo "中止: $TIMER が有効でない。見張りの動かし方を先に確かめる" >&2
    exit 2
fi

# 予約が先、停止が後。予約できなければ止めない
sc stop "$NET.timer" 2>/dev/null
if ! systemd-run --user --quiet --collect --unit="$NET" --on-active="$NET_AFTER" \
    systemctl --user start "$TIMER"; then
    echo "中止: 見張りを戻す予約ができない" >&2
    exit 2
fi
trap restore EXIT
trap 'exit 1' HUP INT TERM
if ! sc stop "$TIMER"; then
    echo "中止: 見張りを止められない" >&2
    exit 2
fi

# timer を止めても、始まっている1回は続く。終わるのを待つ
tries=0
while state=$(sc show -p ActiveState --value "$SERVICE"); [ "$state" != inactive ] && [ "$state" != failed ]; do
    tries=$((tries + 1))
    if [ "$tries" -gt "$IDLE_TRIES" ]; then
        echo "中止: 見張りの実行が終わらない（${state}）。コンテナは作り直していない" >&2
        exit 2
    fi
    sleep 2
done

if docker compose up -d --no-deps --force-recreate "$@" ch2; then
    echo "OK: CH2 を作り直した"
else
    echo "失敗: CH2 を作り直せない" >&2
    exit 1
fi
