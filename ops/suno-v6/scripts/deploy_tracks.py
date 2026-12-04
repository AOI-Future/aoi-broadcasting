#!/usr/bin/env python3
"""Deploy WAV tracks into Ch1/Ch2 music dirs and prune to active catalog limit.

Must run as a user that can write MUSIC_ROOT (typically host user `shugo`).
Default MUSIC_ROOT=/opt/suno-mcp/music_data

Examples:
  python3 deploy_tracks.py --channel ch1 --src /path/to/new.wav --dry-run
  python3 deploy_tracks.py --channel ch2 --src-dir ./incoming --limit 60
  python3 deploy_tracks.py --channel ch1 --prune-only --limit 60 --dry-run
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

AUDIO_EXTS = {".wav", ".flac", ".mp3"}
DEFAULT_ROOT = Path("/opt/suno-mcp/music_data")
DEFAULT_LIMIT = 60
MANIFEST_DIR = Path(__file__).resolve().parents[2] / "rotation"  # ops/rotation


def list_tracks(music_dir: Path) -> list[Path]:
    tracks = [
        p
        for p in music_dir.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
    ]
    tracks.sort(key=lambda p: p.stat().st_mtime)
    return tracks


def _docker_rm(path: Path) -> None:
    import subprocess

    cmd = [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{path.parent.resolve()}:/data",
        "alpine:3.20",
        "rm",
        "-f",
        f"/data/{path.name}",
    ]
    subprocess.run(cmd, check=True)


def prune(music_dir: Path, limit: int, dry_run: bool, pending: int = 0) -> list[str]:
    """Remove oldest tracks beyond `limit`.

    `pending` counts additions not yet on disk (dry-run), so the preview
    matches what a real run would prune.
    """
    tracks = list_tracks(music_dir)
    removed: list[str] = []
    overflow = len(tracks) + pending - limit
    if overflow <= 0:
        return removed
    for path in tracks[:overflow]:
        removed.append(path.name)
        if dry_run:
            print(f"[dry-run] prune {path}")
        else:
            try:
                path.unlink()
            except OSError:
                _docker_rm(path)
            print(f"pruned {path.name}")
    return removed

def _docker_copy(src: Path, dest: Path) -> None:
    """Fallback when host FS is read-only but Docker can bind-mount RW."""
    import subprocess

    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{src.parent.resolve()}:/src:ro",
        "-v",
        f"{dest.parent.resolve()}:/data",
        "alpine:3.20",
        "sh",
        "-c",
        # Filenames are passed as positional args so spaces/metacharacters stay literal.
        'cp -- "/src/$1" "/data/$2" && chown 1000:1000 "/data/$2" && chmod 644 "/data/$2"',
        "sh",
        src.name,
        dest.name,
    ]
    subprocess.run(cmd, check=True)


def deploy_file(src: Path, music_dir: Path, dry_run: bool) -> str:
    if src.suffix.lower() not in AUDIO_EXTS:
        raise SystemExit(f"unsupported audio extension: {src}")
    # main.py source_tracks() globs lowercase extensions only.
    dest = music_dir / (src.stem + src.suffix.lower())
    if dest.exists() and dest.stat().st_size == src.stat().st_size:
        print(f"skip existing same-size {dest.name}")
        return dest.name
    if dry_run:
        print(f"[dry-run] copy {src} -> {dest}")
    else:
        try:
            shutil.copy2(src, dest)
            # copy2 keeps the source mode (often 0600); streamer runs as another UID.
            dest.chmod(0o644)
        except OSError:
            _docker_copy(src, dest)
        print(f"deployed {dest.name}")
    return dest.name

def write_manifest(channel: str, added: list[str], removed: list[str], active: int, week: str) -> Path:
    MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
    path = MANIFEST_DIR / f"{channel}-{week}.json"
    payload = {
        "channel": channel,
        "week": week,
        "added": added,
        "removed": removed,
        "active_count": active,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"manifest {path}")
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--channel", required=True, choices=("ch1", "ch2"))
    ap.add_argument("--music-root", type=Path, default=DEFAULT_ROOT)
    ap.add_argument("--src", type=Path, action="append", default=[], help="WAV/FLAC/MP3 file (repeatable)")
    ap.add_argument("--src-dir", type=Path, help="directory of audio files to deploy")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    ap.add_argument("--prune-only", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--week", default=datetime.now().strftime("%Y-W%W"))
    ap.add_argument("--no-manifest", action="store_true")
    args = ap.parse_args()

    music_dir = args.music_root / args.channel
    if not music_dir.is_dir():
        raise SystemExit(f"music dir missing: {music_dir}")

    added: list[str] = []
    if not args.prune_only:
        sources: list[Path] = list(args.src)
        if args.src_dir:
            if not args.src_dir.is_dir():
                raise SystemExit(f"src-dir missing: {args.src_dir}")
            sources.extend(
                sorted(
                    p
                    for p in args.src_dir.iterdir()
                    if p.is_file() and p.suffix.lower() in AUDIO_EXTS
                )
            )
        if not sources and not args.prune_only:
            print("no sources; use --src / --src-dir or --prune-only", file=sys.stderr)
        for src in sources:
            if not src.is_file():
                raise SystemExit(f"missing source: {src}")
            added.append(deploy_file(src, music_dir, args.dry_run))
    pending = 0
    if args.dry_run:
        pending = len({name for name in added if not (music_dir / name).exists()})
    removed = prune(music_dir, args.limit, args.dry_run, pending)
    active = len(list_tracks(music_dir)) if not args.dry_run else max(
        0, len(list_tracks(music_dir)) - len(removed) + len(added)
    )
    # dry-run active estimate
    if args.dry_run:
        current = list_tracks(music_dir)
        names = {p.name for p in current}
        names |= set(added)
        names -= set(removed)
        active = len(names)

    print(f"channel={args.channel} active≈{active} limit={args.limit} added={len(added)} removed={len(removed)}")
    if not args.no_manifest and not args.dry_run:
        write_manifest(args.channel, added, removed, active, args.week)
    elif args.dry_run and not args.no_manifest:
        print("manifest skipped on --dry-run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
