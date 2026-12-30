#!/usr/bin/env python3
"""Stop a recording that has not passed the measurements of the recording side.

nictia-studio's finish_loop.py measures the file that is going to be played
(beat, dropouts, picture) and writes the proof ``<name>.gate.json`` next to it only
when it passes. This checks that the proof is there and belongs to this very file.

Usage:
  python3 ops/recorded-loop/verify_proof.py rec-loop.mp4

Exit code: 0 = proven, 1 = no proof or it does not match, 2 = cannot run.
"""
import hashlib
import json
import sys
from pathlib import Path


def problem(video: Path) -> str:
    """Why the video must not be used, or an empty string."""
    proof = video.with_name(video.name + ".gate.json")
    if not proof.is_file():
        return f"証が無い: {proof.name}"
    try:
        data = json.loads(proof.read_text(encoding="utf-8"))
        name, digest, passed, bad = data["file"], data["sha256"], data["passed"], data["measured"]["bad"]
    except (ValueError, KeyError, TypeError) as e:
        return f"証を読めない: {proof.name} ({type(e).__name__})"
    if passed is not True or bad != []:
        return "証が合格になっていない"
    if name != video.name:
        return f"証は別の動画のもの: {name}"
    actual = hashlib.sha256()
    with video.open("rb") as f:
        while block := f.read(1 << 20):
            actual.update(block)
    if actual.hexdigest() != digest:
        return "sha256 が証と違う"
    return ""


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    video = Path(argv[0])
    try:
        why = problem(video)
    except OSError as e:
        print(f"中止: 動画か証を読めない: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    if why:
        print(f"中止: {why}（{video.name}）", file=sys.stderr)
        return 1
    print(f"証と一致: {video.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
