#!/usr/bin/env python3
"""Make a copy of a recording that repeats without extra audio at the seam.

An AAC file starts with encoder priming (and ends with padding) that a player
skips. The recorded loop sends packets as they are (``-c copy``), so on every lap
the priming would be heard: about 70 ms of extra audio squeezed into the seam.
This drops those packets. Video and the remaining audio are copied bit for bit.

Usage:
  python3 ops/recorded-loop/make_loop_file.py rec.mp4 rec-loop.mp4

Exit code: 0 = written, 1 = the audio cannot loop cleanly, 2 = cannot run.
"""
import json
import subprocess
import sys
from pathlib import Path

FRAME = 1024  # samples in one AAC LC packet
MAX_RESIDUE = 512  # samples; half a packet is the best any packet cut can do


def audio_layout(path: Path) -> tuple[int, int, int, int]:
    """(packet count, samples skipped at the start, samples to be heard, sample rate).

    The length comes from the stream duration: ffprobe 7.1 does not report the
    padding in the last packet, while newer versions do.
    """
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=duration,sample_rate:packet=size:packet_side_data=skip_samples",
         "-of", "json", str(path)],
        check=True, capture_output=True, text=True).stdout
    data = json.loads(out)
    stream, packets = data["streams"][0], data["packets"]
    skip = sum(int(side.get("skip_samples", 0))
               for p in packets for side in p.get("side_data_list", []))
    rate = int(stream["sample_rate"])
    return len(packets), skip, round(float(stream["duration"]) * rate), rate


def plan(count: int, skip: int, content: int) -> tuple[int, int, int]:
    """(first packet kept, packets kept, samples the lap is off by)."""
    first = skip // FRAME
    keep = min(count - first, round(content / FRAME))
    return first, keep, keep * FRAME - content


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    source, target = map(Path, argv)
    if target.exists():
        print(f"{target} already exists", file=sys.stderr)
        return 2
    try:
        count, skip, content, rate = audio_layout(source)
        first, keep, residue = plan(count, skip, content)
        if keep <= 0 or abs(residue) > MAX_RESIDUE:
            print(f"cannot cut the audio on a packet boundary (off by {residue} samples)", file=sys.stderr)
            return 1
        subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-n", "-i", str(source),
             "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
             "-bsf:a", f"noise=drop='lt(n,{first})+gte(n,{first + keep})'",
             "-movflags", "+faststart", str(target)], check=True)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, IndexError) as e:
        print(f"cannot run: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(f"wrote {target}: kept {keep} audio packets from #{first}, "
          f"lap differs from the content by {residue} samples ({residue * 1000 / rate:.2f} ms)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
