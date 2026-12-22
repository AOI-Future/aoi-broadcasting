#!/usr/bin/env python3
"""CH1 の週次バッチで Suno に何曲作らせるかを数える。

ローカル（ACE）の合格曲は週内に ingest_clip.py --prefix ace_ で CH1 に入る。
「直前の月曜 10:00 JST からバッチ開始まで」に入った ace_ の曲数を 7 から引いた数が
Suno の担当分になる。バッチは月曜に走るので、「直前の月曜」は当日ではなく前の週の月曜。

取り込み時刻は ctime で見る。deploy_tracks.py の copy2 は mtime に生成側の時刻を残すため、
mtime では数えられない。一括の chmod / chown で ctime だけ新しくなった古い曲は、
ファイル名の取り込み日（YYYYMMDD）で除く。

  ch1_topup.py target  --start EPOCH            -> "<Suno の曲数> <ローカルの曲数|na>"
  ch1_topup.py summary --start EPOCH --local N  -> 週1行の結果
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import time
from pathlib import Path

JST = dt.timezone(dt.timedelta(hours=9))
WEEKLY_TARGET = 7
AUDIO_EXTS = {".wav", ".flac", ".mp3"}  # deploy_tracks.py と同じ
DEFAULT_DIR = "/opt/suno-mcp/music_data/ch1"
UNKNOWN = "na"
NAME_DATE_RE = re.compile(r"^[a-z0-9]+_(\d{8})_")


def window_start(start: float) -> float:
    """バッチの週の月曜から 7 日前の 10:00 JST。"""
    day = dt.datetime.fromtimestamp(start, JST).date()
    monday = day - dt.timedelta(days=day.weekday() + 7)
    return dt.datetime.combine(monday, dt.time(10), JST).timestamp()


def count_tracks(music_dir: Path, prefix: str, since: float, until: float) -> int:
    """[since, until) に取り込まれた prefix の曲数。フォルダが読めなければ OSError。"""
    first_day = dt.datetime.fromtimestamp(since, JST).strftime("%Y%m%d")
    count = 0
    for name in os.listdir(music_dir):
        if not name.startswith(prefix) or Path(name).suffix.lower() not in AUDIO_EXTS:
            continue
        dated = NAME_DATE_RE.match(name)
        if dated and dated.group(1) < first_day:
            continue
        try:
            ctime = (music_dir / name).stat().st_ctime
        except FileNotFoundError:  # 数えている間に prune された
            continue
        if since <= ctime < until:
            count += 1
    return count


def suno_target(local: int | None) -> int:
    return WEEKLY_TARGET if local is None else max(0, WEEKLY_TARGET - local)


def summary_line(local: int | None, suno: int | None) -> str:
    def show(n: int | None) -> str:
        return "取得不可" if n is None else f"{n}曲"

    # 不足は、数えられなかった分を 0 曲とみなした安全側の値。
    short = max(0, WEEKLY_TARGET - (local or 0) - (suno or 0))
    return f"CH1 週次結果: ローカル {show(local)}・Suno {show(suno)}・不足 {short}曲"


def _count_or_none(music_dir: Path, prefix: str, since: float, until: float) -> int | None:
    try:
        return count_tracks(music_dir, prefix, since, until)
    except OSError as exc:
        print(f"ch1_topup: {prefix} を数えられません: {exc}", file=sys.stderr)
        return None


def _local(value: str) -> int | None:
    return None if value == UNKNOWN else int(value)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CH1 weekly top-up count")
    ap.add_argument("command", choices=("target", "summary"))
    ap.add_argument("--start", type=float, required=True, help="batch start (epoch seconds)")
    ap.add_argument("--local", type=_local, default=None, help="summary: local count from target, or na")
    args = ap.parse_args(argv)
    music_dir = Path(os.environ.get("AOI_CH1_MUSIC_DIR", DEFAULT_DIR))

    if args.command == "target":
        local = _count_or_none(music_dir, "ace_", window_start(args.start), args.start)
        print(suno_target(local), UNKNOWN if local is None else local)
    else:
        suno = _count_or_none(music_dir, "suno_", args.start, time.time() + 1)
        print(summary_line(args.local, suno))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
