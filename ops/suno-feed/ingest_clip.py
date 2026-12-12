#!/usr/bin/env python3
"""This-thread ingest: stage a WAV then deploy into the live catalog.

Designed to run as orca-control in the aoi-broadcasting Cursor session.
Music dirs under /opt/suno-mcp/music_data are not writable by orca; deploy_tracks.py
copies via Docker as uid 1000 and prunes to the catalog cap.

usage:
  python3 ingest_clip.py --channel ch1 --src /path/to.wav --title "タイトル" --clip-id abcd1234
  python3 ingest_clip.py --channel ch2 --url "$DOWNLOAD_URL" --title "Dawn" --clip-id 920c5e8e
  python3 ingest_clip.py --channel ch1 --src /path/to.wav --title "Song" --clip-id ace00001 --prefix ace_
--prefix (default suno_) names the source: {prefix}{YYYYMMDD}_{title}_{clip8}{ext}.
Never print the download URL.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
REPO = BASE.parents[1]
DEPLOY = REPO / "ops" / "suno-v6" / "scripts" / "deploy_tracks.py"
STAGING = REPO / "ops" / "rotation" / "drafts" / "thread-ingest"
RUNLOG = BASE / "state" / "thread-runs.jsonl"
DEFAULT_LIMIT = 60
DEFAULT_PREFIX = "suno_"
PREFIX_RE = re.compile(r"[a-z0-9]+_")


def safe_name(title: str) -> str:
    s = re.sub(r"[^\w\-ー一-龯ぁ-んァ-ヶ ]+", "", title, flags=re.UNICODE).strip()
    s = re.sub(r"\s+", "_", s)
    return (s or "untitled")[:60]


def check_prefix(prefix: str) -> str:
    if not PREFIX_RE.fullmatch(prefix or ""):
        raise SystemExit(f"invalid --prefix {prefix!r}: use lowercase letters/digits ending with '_' (e.g. ace_)")
    return prefix


def fetch_url(url: str, dest: Path) -> None:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise SystemExit("download url missing or not https (redacted)")
    tmp = dest.with_name(f".{dest.name}.part")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "aoi-thread-ingest/1.0"})
        with urllib.request.urlopen(req, timeout=300) as r, tmp.open("wb") as f:
            shutil.copyfileobj(r, f)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise SystemExit("download failed (url redacted)") from None
    size = tmp.stat().st_size
    with tmp.open("rb") as f:
        head = f.read(12)
    if size < 1_000_000 or not (
        head.startswith(b"RIFF") or head[:3] == b"ID3" or head[:2] == b"\xff\xfb"
    ):
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"downloaded file invalid size={size} head={head[:4]!r}")
    os.chmod(tmp, 0o644)
    os.replace(tmp, dest)


def append_runlog(row: dict) -> None:
    RUNLOG.parent.mkdir(parents=True, exist_ok=True)
    with RUNLOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--channel", required=True, choices=("ch1", "ch2"))
    ap.add_argument("--src", type=Path, help="local wav/flac/mp3 already on disk")
    ap.add_argument("--url", help="https download URL from audio-download (never logged)")
    ap.add_argument("--title", default="untitled")
    ap.add_argument("--clip-id", default="noid")
    ap.add_argument(
        "--prefix",
        default=DEFAULT_PREFIX,
        help="filename prefix naming the source, lowercase letters/digits ending with '_' (default: suno_)",
    )
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    ap.add_argument("--week", default=dt.datetime.now().strftime("%G-W%V"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keep-staging", action="store_true")
    args = ap.parse_args()
    if bool(args.src) == bool(args.url):
        raise SystemExit("specify exactly one of --src or --url")

    prefix = check_prefix(args.prefix)
    source = prefix[:-1]
    now = dt.datetime.now()
    clip = re.sub(r"[^0-9a-zA-Z]", "", args.clip_id)[:8] or "noid"
    ext = (args.src.suffix.lower() if args.src else ".wav") or ".wav"
    if ext not in {".wav", ".flac", ".mp3"}:
        raise SystemExit(f"unsupported audio extension: {ext}")
    name = f"{prefix}{now:%Y%m%d}_{safe_name(args.title)}_{clip}{ext}"
    stage_dir = STAGING / args.channel
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged = stage_dir / name

    if args.src:
        src = args.src.expanduser().resolve()
        if not src.is_file():
            raise SystemExit(f"missing source: {src}")
        if args.dry_run:
            print(f"[dry-run] stage {src.name} -> {staged}")
        else:
            shutil.copy2(src, staged)
            os.chmod(staged, 0o644)
    else:
        if args.dry_run:
            print(f"[dry-run] fetch url -> {staged}")
        else:
            fetch_url(args.url, staged)

    if args.dry_run:
        print(
            json.dumps(
                {
                    "status": "dry-run",
                    "channel": args.channel,
                    "file": name,
                    "source": source,
                    "week": args.week,
                },
                ensure_ascii=False,
            )
        )
        return 0

    cmd = [
        sys.executable,
        str(DEPLOY),
        "--channel",
        args.channel,
        "--src",
        str(staged),
        "--limit",
        str(args.limit),
        "--week",
        args.week,
        "--no-manifest",
    ]
    proc = subprocess.run(cmd, cwd=str(REPO), capture_output=True, text=True)
    sys.stdout.write(proc.stdout)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        append_runlog(
            {
                "at": now.isoformat(timespec="seconds"),
                "channel": args.channel,
                "file": name,
                "clip_id": clip,
                "title": args.title,
                "source": source,
                "status": "deploy-failed",
                "rc": proc.returncode,
            }
        )
        return proc.returncode

    if not args.keep_staging:
        try:
            staged.unlink()
        except OSError:
            pass

    row = {
        "at": now.isoformat(timespec="seconds"),
        "channel": args.channel,
        "file": name,
        "clip_id": clip,
        "title": args.title,
        "source": source,
        "week": args.week,
        "status": "ok",
        "deploy_out": proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "",
    }
    append_runlog(row)
    print(json.dumps({k: row[k] for k in ("status", "channel", "file", "clip_id", "title")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
