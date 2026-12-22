#!/usr/bin/env python3
"""この局の stream key に紐づく配信中の枠を YouTube Data API で調べる（読み取りだけ）。

同じチャンネルに別の配信（CH3 など）があっても、自分の枠かどうかを確定できる。

Usage: yt_bound_broadcast.py --channel CH1 --env-file .env.ch1
stdout: 枠ごとに BOUND_ID=<id>。0件でも調べられたら exit 0。調べられなければ exit 1 以上。
"""

import argparse
import contextlib
import sys
from pathlib import Path


def bound_ids(items, stream_id):
    return [b["id"] for b in items if (b.get("contentDetails") or {}).get("boundStreamId") == stream_id]


def read_stream_key(env_file):
    for line in env_file.read_text().splitlines():
        if line.startswith("YOUTUBE_KEY="):
            return line.split("=", 1)[1].strip()
    return ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", required=True, choices=["CH1", "CH2"])
    parser.add_argument("--env-file", required=True, type=Path)
    args = parser.parse_args()

    with contextlib.redirect_stdout(sys.stderr):
        import yt_go_live

        key = read_stream_key(args.env_file)
        if not key:
            sys.exit("ERROR: YOUTUBE_KEY not found")
        youtube = yt_go_live.build("youtube", "v3", credentials=yt_go_live.load_credentials(args.channel))
        stream = yt_go_live.find_stream_by_key(youtube, key)
        if not stream:
            sys.exit("ERROR: liveStream not found")
        items = youtube.liveBroadcasts().list(
            part="id,contentDetails", broadcastStatus="active", maxResults=50,
        ).execute().get("items", [])
    for broadcast_id in bound_ids(items, stream["id"]):
        print(f"BOUND_ID={broadcast_id}")


if __name__ == "__main__":
    main()
