#!/usr/bin/env bash
# Put the CH3 (Tokyo WFH Radio) YouTube stream key into the VPS .env.loop.ch3.
#
# Run on the owner's Mac:   bash ops/ch3_set_key.sh
#
# - Asks for the key without echoing it (read -s).
# - Sends it to the VPS over ssh on STANDARD INPUT only. The key never appears
#   in any command line (local or remote), shell history, or log.
# - On the VPS, rewrites only the STREAM_KEY= line of
#   $CH3_REMOTE_DIR/.env.loop.ch3 (mode 600). Other files, including the
#   CH1/CH2 .env files, are not read or touched.
# - Prints only "入りました" on success. It does not start streaming.
#
# Overrides (optional): CH3_SSH_HOST (default contabo),
#                       CH3_REMOTE_DIR (default ~/services/aoi-loop-ch3)
set -euo pipefail

HOST="${CH3_SSH_HOST:-contabo}"
REMOTE_DIR="${CH3_REMOTE_DIR:-~/services/aoi-loop-ch3}"

case "$REMOTE_DIR" in
  *[!A-Za-z0-9_./~-]*) echo "CH3_REMOTE_DIR に使えない文字があります。何も書いていません。" >&2; exit 2 ;;
esac

if [ -t 0 ]; then
  IFS= read -r -s -p "CH3 のストリームキー（画面には出ません）: " KEY
  echo
else
  IFS= read -r KEY || true
fi

if [ -z "${KEY}" ]; then
  echo "キーが空です。何も書いていません。" >&2
  exit 1
fi
case "$KEY" in
  *[[:space:]]*|*/*|*\\*|*\"*|*\'*|*'$'*|*'`'*)
    unset KEY
    echo "キーに使えない文字（空白・/・引用符など）が入っています。何も書いていません。" >&2
    exit 1 ;;
esac

# The remote script is a fixed string; the key arrives as its first stdin line.
# shellcheck disable=SC2016
REMOTE_SCRIPT='
set -eu
umask 077
f='"$REMOTE_DIR"'/.env.loop.ch3
if [ ! -f "$f" ]; then
  echo "VPS に $f がありません。何も書いていません。" >&2
  exit 3
fi
IFS= read -r k
[ -n "$k" ] || { echo "キーが届きませんでした。何も書いていません。" >&2; exit 4; }
tmp="$(mktemp "$f.XXXXXX")"
found=0
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    STREAM_KEY=*) printf "STREAM_KEY=%s\n" "$k"; found=1 ;;
    *) printf "%s\n" "$line" ;;
  esac
done < "$f" > "$tmp"
[ "$found" = 1 ] || printf "STREAM_KEY=%s\n" "$k" >> "$tmp"
unset k
chmod 600 "$tmp"
mv "$tmp" "$f"
grep -q "^STREAM_KEY=..*" "$f" && echo "入りました"
'

printf '%s\n' "$KEY" | ssh -o BatchMode=yes "$HOST" "bash -c '$REMOTE_SCRIPT'"
unset KEY
