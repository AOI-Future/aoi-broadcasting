#!/usr/bin/env python3
"""Stop a recording that has not passed the measurements of the recording side.

nictia-studio's finish_loop.py measures the file that is going to be played
(beat, dropouts, picture) and writes the proof ``<name>.gate.json`` next to it only
when it passes. This checks that the proof is there, belongs to this very file, and has
what finish_loop.py writes: the measured values and the commit of the tool. A proof typed
by hand with only a few fields, or made with uncommitted code, is refused.
It is a guard against mistakes. There is no signature, so it cannot stop a proof that
copies every field on purpose.

Usage:
  python3 ops/recorded-loop/verify_proof.py rec-loop.mp4

Exit code: 0 = proven, 1 = no proof or it does not match, 2 = cannot run.
"""
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

# Planned black (dark) and silence (gap): the same limits as seam_gate.py of nictia-studio
MAX_PLANNED_S = 2.0
MAX_PLANNED_SHARE = 0.02


def gaps_in(data: dict, video: Path) -> str:
    """What a proof written by finish_loop.py has and this one lacks. KeyError/TypeError if a field is missing."""
    commit, measured = data["gate_commit"], data["measured"]
    if commit.endswith("-dirty"):
        return "証は、コミットしていない変更のある道具で作られている"
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return "証に照合の版（commit）が無い"
    datetime.fromisoformat(data["checked_at"])
    beat, picture = measured["beat"], measured["video"]
    if not (beat["checked"] > 0 and picture["ticks"] > 0 and picture["frames"] == measured["frames_planned"] > 0
            and beat["lost"] == 0 and measured["dropout"]["count"] == 0 and abs(measured["audio_over_ms"]) <= 5):
        return "証の計測値が合格の値でない"
    # A recording whose tempo changes is compared with its source, and its planned silence and black are limited
    if any(k in measured for k in ("level", "source", "planned")):
        planned = measured["planned"]
        if measured["level"]["count"] != 0:
            return "証の計測値が合格の値でない"
        for name in ("dark", "gap"):
            if not (0 <= planned[name]["longest_s"] <= MAX_PLANNED_S and 0 <= planned[name]["share"] <= MAX_PLANNED_SHARE):
                return f"証の {name}（わざとの黒・無音）が多すぎる。上限は1か所 {MAX_PLANNED_S}秒、1周の {MAX_PLANNED_SHARE:.0%}"
    if data["bytes"] != video.stat().st_size:
        return "大きさが証と違う"
    return ""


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
    try:
        why = gaps_in(data, video)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        return f"証の項目が足りない: {e}（finish_loop.py で作り直す）"
    if why:
        return why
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
