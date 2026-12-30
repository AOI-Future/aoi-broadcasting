#!/usr/bin/env bash
# CH2 のコンテナを作り直す。その間だけ CH2 の見張り（watchdog の timer）を止め、終わったら必ず戻す。
# 止めないと、作り直しの十数秒に見張りの5分ごとの実行が重なり、「停止を検知→起動」と誤って知らせる。
# CH1 の見張り、healthcheck-restart.sh、container-events-handler.sh には触らない
# （後の2つは unhealthy のときだけ動くので、作り直しでは動かない）。
#
# Usage: bash ops/recorded-loop/recreate_ch2.sh [docker compose up に足す引数。例: --no-build]
# RESTORE_ENV=<控え> を付けると、コンテナに触る前に終わったとき（中断も含む）、見張りを戻す前に .env.ch2 を控えから戻す。
#   戻さないと、新しい設定だけが残り、次に見張りが作り直したときに使われる。
# PROOF_CHECKED=1 は、流す動画の合格の証を先に確かめた README 7-3 だけが付ける。無ければ警告を出す（止めはしない）。
# 終了コード: 0=作り直して見張りも戻した
#             1=作り直しに失敗した、または見張りか設定を戻せなかった（要確認）
#             2=始めていない（コンテナには触っていない）
set -uo pipefail

TIMER="aoi-broadcasting-watchdog@ch2.timer"
SERVICE="aoi-broadcasting-watchdog@ch2.service"
NET="aoi-ch2-watchdog-restore"   # このスクリプトごと消えたときに、見張りを戻す予約
NET_AFTER=15min
IDLE_TRIES="${IDLE_TRIES:-60}"   # 動いている最中の見張りを待つ回数（2秒ごと）

cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 2
sc() { systemctl --user "$@"; }

touched=0   # コンテナの作り直しを始めたか
paused=0    # 見張りを止めにいったか

finish() {
    local rc=$?
    trap - EXIT
    trap '' HUP INT TERM PIPE   # 戻している途中では止まらない。出力先が先に閉じても続ける
    if [ "$touched" -eq 0 ] && [ -n "${RESTORE_ENV:-}" ]; then
        # 隣に写してから置き換える。写しかけで失敗しても、今の .env.ch2 は壊れない
        if cp -p "$RESTORE_ENV" .env.ch2.restoring && mv -f .env.ch2.restoring .env.ch2; then
            echo "設定を控えから戻した"
        else
            rm -f .env.ch2.restoring
            echo "失敗: 設定を控えから戻せない。手で戻す: cp -p $RESTORE_ENV .env.ch2" >&2
            rc=1
        fi
    fi
    [ "$paused" -eq 1 ] || exit "$rc"
    # 見張りを戻し、動いていることを確かめてから予約を消す。戻せなければ予約は残す
    if sc start "$TIMER" && sc is-active --quiet "$TIMER"; then
        sc stop "$NET.timer" 2>/dev/null
        echo "OK: CH2 の見張りを戻した"
    else
        echo "失敗: CH2 の見張りを戻せない。手で戻す: systemctl --user start $TIMER" >&2
        rc=1
    fi
    exit "$rc"
}

if [ -n "${RESTORE_ENV:-}" ] && { [ ! -s "$RESTORE_ENV" ] || [ ! -r "$RESTORE_ENV" ]; }; then
    echo "中止: 控えが無いか、読めない: $RESTORE_ENV" >&2
    exit 2
fi
# 証を見るのは README 7-3 だけ。直接動かしたときは、確かめていないことを知らせる。急いで戻すこともあるので止めない
video=$(sed -n 's/^RECORDED_LOOP_FILE=//p' .env.ch2 2>/dev/null | tail -n 1)
if [ -n "$video" ] && [ "${PROOF_CHECKED:-}" != 1 ]; then
    echo "警告: 流す動画の合格の証を見ていない: ${video}。確かめるには: python3 ops/recorded-loop/verify_proof.py <置き場所>/${video}" >&2
fi
trap finish EXIT
trap '[ "$touched" -eq 1 ] && exit 1; echo "中断: コンテナは作り直していない" >&2; exit 2' HUP INT TERM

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
paused=1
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

touched=1
if docker compose up -d --no-deps --force-recreate "$@" ch2; then
    echo "OK: CH2 を作り直した"
else
    echo "失敗: CH2 を作り直せない" >&2
    exit 1
fi
