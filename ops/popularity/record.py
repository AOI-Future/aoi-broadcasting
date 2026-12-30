#!/usr/bin/env python3
"""どの曲が人気かを後で調べるための記録係。配信の外側で動き、配信には何もしない。

1分ごとに次の2つを行い、ops/popularity/state/<局>/ に1行ずつ足す。
  plays.jsonl    収録を流し始めた時刻、収録名、sha256、曲目ファイル（再起動・切り替えのたび）。止まった時刻も残す
  viewers.jsonl  時刻と YouTube の同時視聴者数

docker は logs と inspect で読むだけ。コンテナの設定・環境変数・配信キーは読まない。
YouTube は今ある動画の管理用の認証で読むだけ。アクセストークンはメモリの中だけで受け取り、ファイルへ書き戻さない。
どちらかが失敗しても、もう片方は続ける。この係が止まっても、配信・見張り・切り替えの手順は変わらない。

usage: record.py ch2 [--once]
"""
import argparse
import hashlib
import json
import logging
import re
import socket
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOKENS = {"ch1": "token.json", "ch2": "token_ch2.json"}
INTERVAL = 60
GAP = timedelta(minutes=10)   # これより長く見ていなければ、ログを末尾だけでなく続きから全部読む
TAIL = "2000"                 # ふだん読む行数。ログ全体を毎分読まないため
FIND_EVERY = 600              # 配信中の枠を探し直す間隔（秒）
MAX_BACKOFF = 900             # YouTube の失敗が続くときの待ちの上限（秒）
FORMAT = '{{.State.StartedAt}}|{{range .Mounts}}{{if eq .Destination "/data/music"}}{{.Source}}{{end}}{{end}}'

# main.py が出す行。docker が付けた時刻（UTC）を使う
LINE = re.compile(r"^(\S+Z) .*?\[[A-Z]+\] (.*)$")
START = re.compile(r"^Recorded loop: (.+) \((\d+) play\(s\) per run\)$")
STOP = re.compile(r"^ffmpeg exited with code (-?\d+)$")
OTHER = re.compile(r"^Video source: ")   # 収録ではない、通常の再生

log = logging.getLogger("popularity")


def now():
    return datetime.now(timezone.utc)


def stamp(t):
    return t.isoformat(timespec="seconds").replace("+00:00", "Z")


def parse(t):
    """docker の時刻はナノ秒まであるので、マイクロ秒に切り詰める。"""
    whole, _, rest = t.rstrip("Z").partition(".")
    return datetime.fromisoformat(whole).replace(tzinfo=timezone.utc, microsecond=int((rest + "000000")[:6]))


def append(path, row):
    """1行足す。前の行が途中で切れていたら（ディスクが一杯など）、改行で区切ってから書く。続けて書くと両方読めなくなる。"""
    with open(path, "ab+") as f:
        cut = False
        if f.seek(0, 2):
            f.seek(-1, 2)
            cut = f.read(1) != b"\n"
        f.write(b"\n" * cut + json.dumps(row, ensure_ascii=False).encode() + b"\n")


def events(text, after=""):
    """ログから、流し始め・停止・通常の再生だけを取り出す。(出来事の一覧, 最後に見た時刻)"""
    found, last = [], after
    for line in text.splitlines():
        m = LINE.match(line)
        if not m or (after and parse(m[1]) <= parse(after)):
            continue
        last = m[1]
        if s := START.match(m[2]):
            found.append({"t": m[1], "event": "start", "recording": s[1], "plays": int(s[2])})
        elif s := STOP.match(m[2]):
            found.append({"t": m[1], "event": "stop", "code": int(s[1])})
        elif OTHER.match(m[2]):
            found.append({"t": m[1], "event": "other"})
    return found, last


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 22):
            h.update(block)
    return h.hexdigest()


class Plays:
    def __init__(self, channel, folder):
        self.container = f"aoi-broadcasting-{channel}"
        self.path, self.saved = folder / "plays.jsonl", folder / "plays-state.json"
        try:
            self.state = json.loads(self.saved.read_text())
        except (OSError, ValueError):
            self.state = {}

    def docker(self, *args):
        # stderr には ffmpeg の出力（配信先が混じる）が流れるので、受け取らずに捨てる
        return subprocess.run(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace", timeout=60, check=True).stdout

    def step(self):
        at = now()
        started, music = self.docker("inspect", "-f", FORMAT, self.container).strip().split("|", 1)
        since, checked = self.state.get("since", ""), self.state.get("checked", "")
        near = since and checked and at - parse(checked) < GAP
        text = self.docker("logs", "--timestamps", "--since", since or started, *(["--tail", TAIL] if near else []), self.container)
        found, last = events(text, since)
        for row in found:
            if row["event"] == "start":
                row.update(self.identify(Path(music) / "recorded" / row["recording"]))
            append(self.path, row)
        self.state.update(since=last or since, checked=stamp(at))
        draft = self.saved.with_suffix(".new")
        draft.write_text(json.dumps(self.state))
        draft.replace(self.saved)

    def identify(self, video):
        """sha256 と曲目ファイル。1GB を毎回読まないよう、大きさと更新時刻が同じなら前の値を使う。"""
        row = {"sha256": None, "tracks": None}
        try:
            tracks = video.with_name(f"{video.name}.tracks.json")
            row["tracks"] = tracks.name if tracks.is_file() else None
            st = video.stat()
            key = [str(video), st.st_size, st.st_mtime_ns]
            if self.state.get("key") != key:
                self.state.update(sha256=sha256(video), key=key)
            row["sha256"] = self.state["sha256"]
        except OSError as e:
            row["error"] = type(e).__name__
        return row


class Viewers:
    def __init__(self, channel, folder, connect=None):
        self.path, self.connect = folder / "viewers.jsonl", connect or (lambda: self.youtube(channel))
        self.api, self.ids, self.look_at, self.fails, self.wait_until = None, [], 0.0, 0, 0.0

    @staticmethod
    def youtube(channel):
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        creds = Credentials.from_authorized_user_file(str(HERE.parent / "credentials" / TOKENS[channel]))
        return build("youtube", "v3", credentials=creds, cache_discovery=False)

    def step(self):
        if time.monotonic() < self.wait_until:
            return
        at = now()
        try:
            rows = self.read()
            self.fails = 0
        except Exception as e:  # noqa: BLE001  何が起きても、放送の記録（Plays）は続ける
            self.fails += 1
            self.api, self.look_at = None, 0.0
            self.wait_until = time.monotonic() + min(INTERVAL * 2 ** min(self.fails - 1, 10), MAX_BACKOFF) - INTERVAL / 2
            # 例外の本文には URL などが入りうるので、種類と番号だけ残す
            rows = [{"error": f"{type(e).__name__} {getattr(getattr(e, 'resp', None), 'status', '')}".strip()}]
        for row in rows:
            append(self.path, {"t": stamp(at), **row})

    def read(self):
        self.api = self.api or self.connect()
        if not self.ids or time.monotonic() >= self.look_at:
            found = self.api.liveBroadcasts().list(part="id", broadcastStatus="active", maxResults=50).execute()
            self.ids, self.look_at = [b["id"] for b in found.get("items", [])], time.monotonic() + FIND_EVERY
        if not self.ids:
            return [{"video": None, "viewers": None}]
        found = self.api.videos().list(part="liveStreamingDetails", id=",".join(self.ids)).execute()
        rows = []
        for item in found.get("items", []):
            live = item.get("liveStreamingDetails", {})
            if "actualEndTime" in live:
                self.look_at = 0.0
                continue
            # 視聴者がいないときは項目ごと無い。0 とは決めつけず、null のまま残す
            count = live.get("concurrentViewers")
            rows.append({"video": item["id"], "viewers": None if count is None else int(count)})
        return rows or [{"video": None, "viewers": None}]


def step(parts):
    for part in parts:
        try:
            part.step()
        except Exception as e:  # noqa: BLE001
            log.warning("%s: %s", type(part).__name__, type(e).__name__)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("channel", choices=sorted(TOKENS))
    p.add_argument("--state", type=Path, default=HERE / "state")
    p.add_argument("--once", action="store_true")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    logging.getLogger("googleapiclient").setLevel(logging.CRITICAL)
    socket.setdefaulttimeout(30)
    folder = a.state / a.channel
    folder.mkdir(parents=True, exist_ok=True)
    parts = [Plays(a.channel, folder), Viewers(a.channel, folder)]
    while True:
        step(parts)
        if a.once:
            return
        time.sleep(INTERVAL - time.time() % INTERVAL)


if __name__ == "__main__":
    main()
