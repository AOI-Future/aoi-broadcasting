#!/usr/bin/env python3
"""Measure the recorded loop's seam over a real RTMP connection, on this machine only.

Runs the exact command main.py builds against a receiver on 127.0.0.1, through a
byte-counting relay, then checks what arrived: one connection for the whole run,
no pause in the bytes, timestamps that only move forward, and an audio/video
offset that does not change from lap to lap. Nothing is sent to a broadcast
destination and no broadcast setting is read.

Usage:
  python3 ops/recorded-loop/seam_test.py rec.mp4 --plays 3 [--burst 5340 --seconds 240]

The received copy (about the size of what was played) goes to a temporary folder
that is removed at the end. Exit code: 0 = pass, 1 = fail, 2 = cannot measure.
"""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import main  # noqa: E402

FRAME_SLACK = 0.1  # seconds; the largest step allowed between packets
# An audio packet lasts 23.2 ms. A much shorter step means the encoder priming is
# being replayed at the seam; make_loop_file.py removes it.
MIN_AUDIO_STEP = 0.010


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Relay(threading.Thread):
    """Pass sender -> receiver traffic on, noting when bytes arrive."""

    def __init__(self, target_port: int) -> None:
        super().__init__(daemon=True)
        self.target_port = target_port
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.connections = 0
        self.bytes = 0
        self.first = self.last = 0.0
        self.gaps: list[tuple[float, float, int]] = []  # (length, seconds since first byte, bytes before)

    def run(self) -> None:
        while True:
            try:
                src, _ = self.server.accept()
            except OSError:
                return
            self.connections += 1
            dst = socket.create_connection(("127.0.0.1", self.target_port))
            threading.Thread(target=self.pump, args=(dst, src, False), daemon=True).start()
            self.pump(src, dst, True)

    def pump(self, src: socket.socket, dst: socket.socket, count: bool) -> None:
        try:
            while data := src.recv(65536):
                if count:
                    now = time.monotonic()
                    self.first = self.first or now
                    if self.last:
                        self.gaps.append((now - self.last, now - self.first, self.bytes))
                        if len(self.gaps) > 5000:
                            self.gaps = sorted(self.gaps, reverse=True)[:50]
                    self.last = now
                    self.bytes += len(data)
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            if count:
                src.close()
                dst.close()


def packets(path: Path, stream: str) -> list[tuple[float, float, int]]:
    """(dts, pts, size) of every packet of one stream."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream,
         "-show_entries", "packet=dts_time,pts_time,size", "-of", "json", str(path)],
        check=True, capture_output=True, text=True).stdout
    return [(float(p["dts_time"]), float(p["pts_time"]), int(p["size"]))
            for p in json.loads(out)["packets"]]


def analyse(recording: Path, received: Path) -> dict:
    """Compare what arrived with the recording repeated end to end."""
    result: dict = {}
    starts = {}
    for name, stream in (("video", "v:0"), ("audio", "a:0")):
        source, got = packets(recording, stream), packets(received, stream)
        n = len(source)
        steps = [b[0] - a[0] for a, b in zip(got, got[1:])]
        seams = [steps[i - 1] for i in range(n, len(got), n)]
        # Codec headers are not packets here, so sizes must repeat exactly.
        same = sum(g[2] == source[i % n][2] for i, g in enumerate(got))
        starts[name] = [got[i][1] for i in range(0, len(got), n)]
        result[name] = {
            "packets": len(got), "per_lap": n, "size_mismatches": len(got) - same,
            "min_step": round(min(steps), 4), "max_step": round(max(steps), 4),
            "seam_steps": [round(s, 4) for s in seams],
        }
    offsets = [round(v - a, 4) for v, a in zip(starts["video"], starts["audio"])]
    result["laps_seen"] = len(offsets)
    result["av_offset_per_lap"] = offsets
    result["av_drift"] = round(max(abs(o - offsets[0]) for o in offsets), 4)
    return result


def measure(recording: Path, plays: int, seconds: float | None = None,
            workdir: str | None = None, realtime: bool = True,
            ffmpeg: str = "ffmpeg", burst: float = 0) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="seam-", dir=workdir))
    receiver = sender = None
    relay = None
    try:
        received = tmp / "received.flv"
        port = free_port()
        receiver = subprocess.Popen(
            [ffmpeg, "-v", "error", "-nostdin", "-y", "-listen", "1", "-copyts",
             "-i", f"rtmp://127.0.0.1:{port}/live/test", "-c", "copy",
             "-f", "flv", str(received)], stderr=subprocess.PIPE, text=True)
        time.sleep(1)
        relay = Relay(port)
        relay.start()
        main.RECORDED_LOOP_PLAYS = plays
        cmd = main.build_recorded_cmd(
            recording, f"[f=flv:onfail=ignore]rtmp://127.0.0.1:{relay.port}/live/test")
        cmd = [ffmpeg, "-nostdin", "-nostats", "-v", "warning"] + [
            a for a in cmd[1:] if realtime or a != "-re"]
        if burst and realtime:
            at = cmd.index("-re") + 1
            cmd[at:at] = ["-readrate_initial_burst", str(burst)]
        with open(tmp / "sender.log", "w+") as log:
            started = time.monotonic()
            sender = subprocess.Popen(cmd, stderr=log)
            stopped = False
            try:
                sender.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                # ffmpeg may keep sending after SIGTERM; what arrived is enough.
                stopped = True
                sender.kill()
                sender.wait()
            took = time.monotonic() - started
            log.seek(0)
            warnings = [re.sub(r" @ 0x[0-9a-f]+", "", line.strip()) for line in log if line.strip()]
        receiver.communicate(timeout=60)
        gaps = sorted(relay.gaps, reverse=True)
        result = {
            "sender_exit": sender.returncode, "stopped_on_purpose": stopped,
            "wall_seconds": round(took, 1), "connections": relay.connections,
            "bytes": relay.bytes,
            "longest_pauses": [[round(g, 3), round(t, 1), n] for g, t, n in gaps[:5]],
            "sender_warnings": warnings[:10], "warning_count": len(warnings),
            **analyse(recording, received),
        }
        result["problems"] = problems(result, realtime)
        return result
    finally:
        for proc in (sender, receiver):
            if proc and proc.poll() is None:
                proc.kill()
                proc.wait()
        if relay:
            relay.server.close()
        shutil.rmtree(tmp, ignore_errors=True)


def problems(r: dict, realtime: bool) -> list[str]:
    bad = []
    if r["connections"] != 1:
        bad.append(f"{r['connections']} connections, expected 1")
    if r["laps_seen"] < 2:
        bad.append("no seam was crossed")
    if not r["stopped_on_purpose"] and r["sender_exit"] != 0:
        bad.append(f"ffmpeg exited with {r['sender_exit']}")
    if realtime and r["longest_pauses"] and r["longest_pauses"][0][0] > 1.0:
        bad.append(f"sending paused for {r['longest_pauses'][0][0]}s")
    for name in ("video", "audio"):
        if r[name]["min_step"] <= 0:
            bad.append(f"{name} timestamps do not always increase")
        if r[name]["max_step"] > FRAME_SLACK:
            bad.append(f"{name} timestamps jump by {r[name]['max_step']}s")
        if name == "audio" and 0 < r[name]["min_step"] < MIN_AUDIO_STEP:
            bad.append(f"audio packets overlap at the seam (step {r[name]['min_step']}s)")
        if r[name]["size_mismatches"]:
            bad.append(f"{r[name]['size_mismatches']} {name} packets differ from the recording")
    if r["av_drift"] > 0.002 * max(1, r["laps_seen"] - 1):
        bad.append(f"audio/video offset moves by {r['av_drift']}s")
    return bad


def cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("recording", type=Path)
    ap.add_argument("--plays", type=int, default=3)
    ap.add_argument("--seconds", type=float, help="stop the sender after this long")
    ap.add_argument("--burst", type=float, default=0,
                    help="send this many seconds at full speed first, then in real time")
    ap.add_argument("--workdir", help="where the received copy goes (default: the temp folder)")
    ap.add_argument("--fast", action="store_true", help="drop -re; checks timestamps, not pauses")
    ap.add_argument("--ffmpeg", default=os.environ.get("SEAM_FFMPEG", "ffmpeg"))
    a = ap.parse_args()
    try:
        r = measure(a.recording, a.plays, a.seconds, a.workdir, not a.fast, a.ffmpeg, a.burst)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as e:
        print(f"cannot measure: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 1 if r["problems"] else 0


if __name__ == "__main__":
    sys.exit(cli())
