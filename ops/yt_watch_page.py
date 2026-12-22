#!/usr/bin/env python3
"""YouTube の視聴ページ（HTML）から配信状態を読む。watchdog.sh が yt-dlp の裏付けに使う。

Usage: curl -s https://www.youtube.com/watch?v=ID | yt_watch_page.py ID [CHANNEL_ID]

stdout に「状態<TAB>理由」を1行出す。
  live     その枠が配信中
  offline  その枠は配信していない（終了・削除・開始前）
  unknown  判断できない（bot 確認・エラーページ・別の動画など）
"""

import json
import re
import sys

PLAYER = re.compile(r"ytInitialPlayerResponse\s*=\s*(?=\{)")
# 「あとで試して」系の一時的な拒否もERRORで返るため、消えたと言い切る文言だけを offline にする
GONE = re.compile(r"video is unavailable|video has been removed|isn't available anymore|no longer available", re.I)


def player_response(html):
    for match in PLAYER.finditer(html):
        try:
            data, _ = json.JSONDecoder().raw_decode(html, match.end())
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def classify(html, video_id, channel_id=""):
    data = player_response(html)
    if data is None:
        return "unknown", "視聴ページを読めない"
    playability = data.get("playabilityStatus") or {}
    details = data.get("videoDetails") or {}
    micro = (data.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    broadcast = micro.get("liveBroadcastDetails") or {}
    status = playability.get("status")
    reason = " ".join(str(playability.get("reason") or "").replace("’", "'").split())[:60]

    if not details:
        if status == "ERROR" and GONE.search(reason):
            return "offline", f"枠が無い ({reason})"
        return "unknown", f"視聴ページで確認できない ({status}: {reason})"
    if details.get("videoId") != video_id:
        return "unknown", "視聴ページが別の動画を返した"
    if channel_id and details.get("channelId") != channel_id:
        return "unknown", "視聴ページのチャンネルが一致しない"
    # 終了した枠の status は OK とは限らない（録画が無いと UNPLAYABLE）ので、status より先に見る
    if broadcast.get("isLiveNow") is False and broadcast.get("endTimestamp"):
        return "offline", "ライブ終了"
    if status == "LIVE_STREAM_OFFLINE":
        return "offline", f"映像が来ていない ({reason})"
    if status != "OK":
        return "unknown", f"視聴ページで確認できない ({status}: {reason})"
    if broadcast.get("isLiveNow") is True:
        return "live", "視聴ページで配信中"
    return "unknown", "視聴ページに配信状態が無い"


if __name__ == "__main__":
    page = sys.stdin.buffer.read().decode("utf-8", "replace")
    print("\t".join(classify(page, sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "")))
