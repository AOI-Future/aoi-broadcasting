#!/usr/bin/env python3
"""Check a recording against the CH2 broadcast spec, item by item.

The recorded-loop mode of main.py sends the file with ``-c copy``, so whatever
is in the file is what YouTube and Kick receive. The spec below is what main.py
encodes for normal playback plus what the live clips measured on 2026-12-27
(see README.md in this folder).

Usage:
  python3 ops/recorded-loop/check_recording.py rec.mp4

Needs ffprobe and ffmpeg in PATH; reads the file only, never writes or sends.
Exit code: 0 = every item passes, 1 = at least one fails, 2 = cannot check.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

FPS = 24
MAX_LEVEL = 31
MAX_REFS = 5            # libx264 -preset slow; also the level 3.1 limit at 720p
MAX_REORDER = 2
MAX_KEY_GAP = 2.0       # -g 48 at 24 fps
VIDEO_KBPS = (1200, 1650)   # -b:v 1500k; live clips measured 1530-1588
MAX_PEAK_KBPS = 3500    # live clips peak at 3518-6467 in the busiest second
AUDIO_RATE = 44100
AUDIO_KBPS = (150, 215)  # -b:a 192k
MIN_DURATION = 600      # RECORDED_LOOP_MIN_SEC default
UNSET = (None, "", "unknown", "unspecified")
HALF_FRAME = 0.5 / FPS
# Timestamps are rounded to 1 ms in FLV.
ROUNDING = 0.0021


class PacketStats:
    """Running totals over one stream's packets, in file order."""

    def __init__(self, step: float):
        self.step = step
        self.count = self.bytes = self.bad_steps = 0
        self.first = self.last = None
        self.first_pts = None
        self.first_is_key = False
        self.peak = 0
        self.key_gap = 0.0
        self._last_key = None
        self._window: list[tuple[float, int]] = []
        self._start = 0
        self._window_bytes = 0

    def add(self, dts: float, pts: float, size: int, key: bool) -> None:
        if self.first is None:
            self.first, self.first_pts, self.first_is_key = dts, pts, key
        elif abs(dts - self.last - self.step) > ROUNDING:
            self.bad_steps += 1
        self.last = dts
        self.count += 1
        self.bytes += size
        if key:
            if self._last_key is not None:
                self.key_gap = max(self.key_gap, pts - self._last_key)
            self._last_key = pts
        self._window.append((dts, size))
        self._window_bytes += size
        while dts - self._window[self._start][0] >= 1.0 - ROUNDING:
            self._window_bytes -= self._window[self._start][1]
            self._start += 1
        self.peak = max(self.peak, self._window_bytes)
        if self._start > 5000:
            del self._window[: self._start]
            self._start = 0

    @property
    def duration(self) -> float:
        return 0.0 if self.first is None else self.last - self.first + self.step

    @property
    def longest_key_gap(self) -> float:
        """Includes the tail: the next lap starts with a keyframe."""
        if self._last_key is None:
            return float("inf")
        return max(self.key_gap, self.first_pts + self.duration - self._last_key)

    @property
    def kbps(self) -> float:
        return self.bytes * 8 / self.duration / 1000 if self.duration else 0.0

    @property
    def peak_kbps(self) -> float:
        return self.peak * 8 / 1000


def probe_streams(path: str) -> dict:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        capture_output=True, text=True, check=True, timeout=60,
    )
    return json.loads(res.stdout)


def read_packets(path: str, steps: dict[int, float]) -> dict[int, PacketStats]:
    stats = {index: PacketStats(step) for index, step in steps.items()}
    with subprocess.Popen(
        ["ffprobe", "-v", "error", "-show_entries",
         "packet=stream_index,pts_time,dts_time,size,flags", "-of", "compact=p=0", path],
        stdout=subprocess.PIPE, text=True,
    ) as proc:
        for line in proc.stdout:
            row = dict(f.split("=", 1) for f in line.strip().split("|") if "=" in f)
            st = stats.get(int(row.get("stream_index", -1)))
            if st is not None:
                st.add(float(row["dts_time"]), float(row["pts_time"]), int(row["size"]),
                       "K" in row.get("flags", ""))
    if proc.returncode != 0:
        raise RuntimeError("ffprobe failed while reading packets")
    return stats


def read_sps(path: str) -> dict[str, int]:
    """refs from the SPS itself; ffprobe's `refs` prints 1 or nothing without decoding."""
    res = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-t", "0.1", "-i", path, "-map", "0:v:0",
         "-c", "copy", "-bsf:v", "trace_headers", "-f", "null", "-"],
        capture_output=True, text=True, check=True, timeout=60,
    )
    out = {}
    for name in ("max_num_ref_frames", "max_num_reorder_frames"):
        m = re.search(rf"\b{name}\b.*= (\d+)", res.stderr)
        if m:
            out[name] = int(m.group(1))
    return out


def evaluate(info: dict, video: dict, audio: dict, vs: PacketStats, aus: PacketStats,
             sps: dict[str, int]) -> list[tuple[str, str, str, bool]]:
    """Return (item, spec, measured, passed) rows."""
    rows: list[tuple[str, str, str, bool]] = []

    def row(item, spec, value, ok):
        rows.append((item, spec, str(value), bool(ok)))

    def exact(item, value, want):
        row(item, str(want), value, value == want)

    def tag(item, value, want):
        row(item, f"{want} か無指定", "無指定" if value in UNSET else value,
            value in UNSET or value == want)

    fmt = info.get("format", {})
    names = fmt.get("format_name", "")
    # ffprobe gives MP4 and QuickTime the same format_name; the brand tells them apart.
    brand = (fmt.get("tags") or {}).get("major_brand", "").strip()
    row("コンテナ", "mp4", f"{names} ({brand or 'brand なし'})",
        "mp4" in names.split(",") and brand not in ("", "qt"))
    exact("映像コーデック", video.get("codec_name"), "h264")
    exact("映像タグ", video.get("codec_tag_string"), "avc1")
    exact("profile", video.get("profile"), "High")
    level = int(video.get("level") or 0)
    row("level", f"{MAX_LEVEL} 以下", level, 0 < level <= MAX_LEVEL)
    exact("解像度", f"{video.get('width')}x{video.get('height')}", "1280x720")
    sar = video.get("sample_aspect_ratio")
    row("画素の縦横比", "1:1 か無指定", sar or "無指定", sar in (None, "1:1", "0:1"))
    exact("pix_fmt", video.get("pix_fmt"), "yuv420p")
    row("走査", "progressive", video.get("field_order", "無指定"),
        video.get("field_order") in (*UNSET, "progressive"))
    tag("色の範囲", video.get("color_range"), "tv")
    tag("色の行列", video.get("color_space"), "bt709")
    tag("色の伝達特性", video.get("color_transfer"), "bt709")
    tag("色の原色", video.get("color_primaries"), "bt709")
    exact("fps", f"{video.get('r_frame_rate')} {video.get('avg_frame_rate')}", f"{FPS}/1 {FPS}/1")
    refs = sps.get("max_num_ref_frames")
    row("refs", f"{MAX_REFS} 以下", refs, refs is not None and refs <= MAX_REFS)
    reorder = sps.get("max_num_reorder_frames", video.get("has_b_frames"))
    row("B フレームの並べ替え", f"{MAX_REORDER} 以下", reorder,
        reorder is not None and reorder <= MAX_REORDER)
    row("先頭がキーフレーム", "はい", "はい" if vs.first_is_key else "いいえ", vs.first_is_key)
    row("キーフレーム間隔の最大", f"{MAX_KEY_GAP:.3f}秒 以下", f"{vs.longest_key_gap:.3f}秒",
        vs.longest_key_gap <= MAX_KEY_GAP + HALF_FRAME)
    row("映像の平均", f"{VIDEO_KBPS[0]}-{VIDEO_KBPS[1]}kb/s", f"{vs.kbps:.0f}kb/s",
        VIDEO_KBPS[0] <= vs.kbps <= VIDEO_KBPS[1])
    row("映像の1秒窓の最大", f"{MAX_PEAK_KBPS}kb/s 以下", f"{vs.peak_kbps:.0f}kb/s",
        vs.peak_kbps <= MAX_PEAK_KBPS)
    row("映像の時刻の乱れ", "0 か所", f"{vs.bad_steps} か所", vs.count and vs.bad_steps == 0)
    exact("音声コーデック", f"{audio.get('codec_name')} {audio.get('profile')}", "aac LC")
    exact("標本化周波数", int(audio.get("sample_rate") or 0), AUDIO_RATE)
    exact("チャンネル数", audio.get("channels"), 2)
    row("音声の平均", f"{AUDIO_KBPS[0]}-{AUDIO_KBPS[1]}kb/s", f"{aus.kbps:.0f}kb/s",
        AUDIO_KBPS[0] <= aus.kbps <= AUDIO_KBPS[1])
    row("音声の時刻の乱れ", "0 か所", f"{aus.bad_steps} か所", aus.count and aus.bad_steps == 0)
    if vs.count and aus.count:
        # Video dts starts before pts when there are B-frames; compare presentation times.
        head = abs(vs.first_pts - aus.first_pts)
        row("映像と音の始まりの差", "0.1秒 以下", f"{head:.3f}秒", head <= 0.1)
        tail = abs((vs.first_pts + vs.duration) - (aus.first_pts + aus.duration))
        row("映像と音の終わりの差", "0.5秒 以下", f"{tail:.3f}秒", tail <= 0.5)
    row("尺", f"{MIN_DURATION}秒 以上", f"{vs.duration:.1f}秒", vs.duration >= MIN_DURATION)
    # A cut-off MP4 keeps its full index, so nb_frames counts packets it no longer has.
    for item, st, got in (("映像の欠け", video, vs), ("音声の欠け", audio, aus)):
        missing = int(st.get("nb_frames") or 0) - got.count
        row(item, "0 パケット", f"{missing} パケット", missing == 0)
    return rows


def check(path: str) -> list[tuple[str, str, str, bool]]:
    info = probe_streams(path)
    first: dict[str, dict] = {}
    for st in info.get("streams", []):
        first.setdefault(st.get("codec_type", ""), st)
    video, audio = first.get("video"), first.get("audio")
    if not video or not audio:
        raise RuntimeError("映像と音声の両方が要る")
    rate = int(audio.get("sample_rate") or AUDIO_RATE)
    stats = read_packets(path, {video["index"]: 1 / FPS, audio["index"]: 1024 / rate})
    sps = read_sps(path) if video.get("codec_name") == "h264" else {}
    return evaluate(info, video, audio, stats[video["index"]], stats[audio["index"]], sps)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv[1:] in (["-h"], ["--help"]) else 2
    try:
        rows = check(argv[1])
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"照合できない: {exc}", file=sys.stderr)
        return 2
    for item, spec, value, ok in rows:
        print(f"{'合格  ' if ok else '不合格'} {item}: {value}（仕様 {spec}）")
    failed = [r[0] for r in rows if not r[3]]
    print(f"\n{len(rows)}項目中 不合格 {len(failed)}" + (f": {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
