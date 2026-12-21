#!/usr/bin/env python3
"""Check a recorded CH3 loop output (FLV) for gaps and A/V drift.

Usage:
  python3 loop/verify_loop.py OUT.flv --fps 10 --video-frames 70 [--audio-rms]

Reports, as JSON:
  - video: packet interval min/max vs 1/fps, and the largest deviation of any
    packet time from its ideal time (index / fps)  -> gaps or drift
  - video_period: decoded frames repeat with the source period
    (frame i == frame i + video_frames), so no frame was dropped or doubled
    at a lap boundary
  - audio: packet interval min/max vs 1024/rate and deviation from ideal time
  - av_start_offset / av_drift: video-minus-audio time at the start, and how
    much that offset changed by the end (drift between the two)
  - video_dts / audio_dts: DTS strictly increases in file order (no step back
    at a lap boundary with -c:v copy)
  - max_keyframe_gap: longest time between keyframes (video is copied, so this
    comes straight from the source encode; YouTube wants <= 4 s)
  - audio_rms (optional): the quietest 20 ms window relative to the median,
    which exposes silent gaps when the source is a steady tone
Exit status 1 when any threshold is exceeded.
"""

from __future__ import annotations

import argparse
import array
import json
import math
import statistics
import subprocess
import sys


def packets(path: str, stream: str, tail: float = 0.0) -> list[float]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream,
         "-show_entries", "packet=pts_time", "-of", "csv=p=0", path],
        check=True, capture_output=True, text=True,
    ).stdout
    # Sorted: with B-frames, packets arrive in decode order, not pts order.
    ts = sorted(float(x) for x in out.split() if x and x != "N/A")
    # A recording cut with -t (or a killed stream) ends mid-GOP: the last
    # B-frames are missing, which is an artifact of the cut, not of a lap.
    return [t for t in ts if t <= ts[-1] - tail] if tail else ts


def dts_order(path: str, stream: str) -> dict:
    """DTS in file order must strictly increase. A lap boundary that steps
    DTS back makes the muxer clamp it ("Non-monotonic DTS ... changing to"),
    which shows up here as a repeated or backward DTS."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream,
         "-show_entries", "packet=dts_time", "-of", "csv=p=0", path],
        check=True, capture_output=True, text=True,
    ).stdout
    dts = [float(x.strip(",")) for x in out.split() if x.strip(",") not in ("", "N/A")]
    bad = [i for i in range(1, len(dts)) if dts[i] <= dts[i - 1]]
    return {"packets": len(dts), "non_increasing": len(bad),
            "first_at_s": round(dts[bad[0]], 3) if bad else None}


def max_keyframe_gap(path: str) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
         "-show_entries", "frame=pts_time", "-of", "csv=p=0", path],
        check=True, capture_output=True, text=True,
    ).stdout
    keys = sorted(float(x.strip(",")) for x in out.split() if x.strip(",") not in ("", "N/A"))
    return round(max((b - a for a, b in zip(keys, keys[1:])), default=0.0), 3)


def interval_stats(ts: list[float], step: float) -> dict:
    diffs = [b - a for a, b in zip(ts, ts[1:])]
    dev = [abs(t - (ts[0] + i * step)) for i, t in enumerate(ts)]
    return {
        "packets": len(ts),
        "first": round(ts[0], 4),
        "last": round(ts[-1], 4),
        "step_expected": round(step, 6),
        "step_min": round(min(diffs), 6),
        "step_max": round(max(diffs), 6),
        "max_dev_from_ideal": round(max(dev), 4),
        # Signed: positive means this stream ran ahead of its ideal clock.
        "end_offset_from_ideal": round(ts[-1] - (ts[0] + (len(ts) - 1) * step), 4),
    }


def video_period(path: str, period: int, tail_frames: int = 0) -> dict:
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-f", "framemd5", "-"],
        check=True, capture_output=True, text=True,
    ).stdout
    hashes = [ln.rsplit(",", 1)[1].strip() for ln in out.splitlines()
              if ln and not ln.startswith("#")]
    hashes = hashes[: len(hashes) - tail_frames] if tail_frames else hashes
    mismatches = [i for i in range(len(hashes) - period) if hashes[i] != hashes[i + period]]
    return {"frames": len(hashes), "laps": round(len(hashes) / period, 2),
            "period_mismatches": len(mismatches), "first_mismatch": mismatches[:1]}


def audio_rms(path: str, rate: int = 8000, window_ms: int = 20) -> dict:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", str(rate),
         "-f", "s16le", "-"],
        check=True, capture_output=True,
    ).stdout
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) // 2 * 2])
    n = rate * window_ms // 1000
    # Skip the encoder priming at the very start and the tail.
    rms = []
    for i in range(n * 5, len(samples) - n * 5, n):
        chunk = samples[i:i + n]
        rms.append(math.sqrt(sum(s * s for s in chunk) / len(chunk)))
    med = statistics.median(rms)
    low = min(rms)
    return {"windows": len(rms), "median": round(med, 1), "min": round(low, 1),
            "min_over_median": round(low / med, 3) if med else 0.0,
            "min_at_s": round((rms.index(low) + 5) * window_ms / 1000, 2)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--fps", type=float, required=True)
    ap.add_argument("--video-frames", type=int, required=True,
                    help="frame count of one lap of the source video")
    ap.add_argument("--audio-rate", type=int, default=44100)
    ap.add_argument("--audio-rms", action="store_true")
    ap.add_argument("--skip-period", action="store_true",
                    help="skip the frame-hash check (it decodes every frame; slow for 24 h)")
    ap.add_argument("--tail", type=float, default=1.0,
                    help="seconds at the end to ignore (cut point of the recording)")
    ap.add_argument("--max-keyframe-gap", type=float, default=4.0,
                    help="YouTube asks for a keyframe at least every 4 s")
    ap.add_argument("--max-drift", type=float, default=0.05,
                    help="seconds allowed between ideal and actual packet time")
    a = ap.parse_args()

    v = packets(a.path, "v:0", a.tail)
    au = packets(a.path, "a:0", a.tail)
    report = {
        "video": interval_stats(v, 1 / a.fps),
        "audio": interval_stats(au, 1024 / a.audio_rate),
        # Start offset between the streams, and how much it changed by the end.
        "av_start_offset": round(v[0] - au[0], 4),
        "av_drift": 0.0,
        "video_dts": dts_order(a.path, "v:0"),
        "audio_dts": dts_order(a.path, "a:0"),
        "max_keyframe_gap": max_keyframe_gap(a.path),
    }
    if not a.skip_period:
        report["video_period"] = video_period(a.path, a.video_frames,
                                              math.ceil(a.tail * a.fps))
    # Each stream is checked against its own ideal clock (index * step), so the
    # drift between them is the difference of their end offsets. Comparing the
    # last packets directly would mostly measure where -t cut each stream.
    report["av_drift"] = round(report["video"]["end_offset_from_ideal"]
                               - report["audio"]["end_offset_from_ideal"], 4)
    if a.audio_rms:
        report["audio_rms"] = audio_rms(a.path)

    problems = []
    vs, as_ = report["video"], report["audio"]
    # FLV stores milliseconds, so allow 1 ms rounding on every interval.
    if vs["step_max"] > vs["step_expected"] + 0.0015 or vs["step_min"] < vs["step_expected"] - 0.0015:
        problems.append("video interval irregular")
    if as_["step_max"] > as_["step_expected"] + 0.0015:
        problems.append("audio gap")
    if (vs["max_dev_from_ideal"] > a.max_drift or as_["max_dev_from_ideal"] > a.max_drift
            or abs(report["av_drift"]) > a.max_drift):
        problems.append("drift from ideal time")
    if report["video_dts"]["non_increasing"] or report["audio_dts"]["non_increasing"]:
        problems.append("DTS not strictly increasing")
    if not a.skip_period and report["video_period"]["period_mismatches"]:
        problems.append("video frames not periodic")
    if report["max_keyframe_gap"] > a.max_keyframe_gap:
        problems.append("keyframe interval too long for YouTube")
    if a.audio_rms and report["audio_rms"]["min_over_median"] < 0.5:
        problems.append("audio dropout")
    report["problems"] = problems
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
