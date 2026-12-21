#!/usr/bin/env python3
"""CH3 loop streamer: one silent video loop + one long WAV, both looped forever.

main.py (CH1/CH2) is untouched. This process only:
  - loops the video (stream copy) and the WAV (encoded to AAC) independently
    with ``-stream_loop -1`` and sends them to one RTMP destination as FLV,
  - applies no loudness processing (the WAV is the master as delivered),
  - restarts ffmpeg with backoff when it exits,
  - restarts ffmpeg when ``-progress`` output time stops advancing
    (process liveness alone is not trusted),
  - keeps the stream key out of every log line and notification.

Configuration is environment-only (see loop/.env.loop.example).
"""

from __future__ import annotations

import collections
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("loop")

HEARTBEAT_FILE_DEFAULT = "/tmp/loop_heartbeat"
_CONTROL_RE = re.compile(r"[\x00-\x20\x7f]")


def env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, value)


def valid_stream_key(key: str) -> bool:
    """Stream keys must be non-empty and free of whitespace/control/slash."""
    return bool(key) and not _CONTROL_RE.search(key) and "/" not in key


@dataclass
class Config:
    video: str
    audio: str
    url: str
    key: str = field(repr=False)
    audio_bitrate: str = "192k"
    audio_rate: int = 44100
    stall_timeout: int = 30
    backoff_min: int = 5
    backoff_max: int = 60
    stable_after: int = 600
    alert_restarts_per_hour: int = 5
    rw_timeout_us: int = 15_000_000
    heartbeat_file: str = HEARTBEAT_FILE_DEFAULT
    realtime: bool = True
    webhook: str = field(default="", repr=False)

    @property
    def destination(self) -> str:
        if not self.key:
            return self.url
        return self.url.rstrip("/") + "/" + self.key

    @property
    def secrets(self) -> list[str]:
        return [s for s in (self.destination, self.key, self.webhook) if s]

    @classmethod
    def from_env(cls) -> "Config":
        e = os.environ.get
        return cls(
            video=e("LOOP_VIDEO", "/data/loop/video.mp4"),
            audio=e("LOOP_AUDIO", "/data/loop/audio.wav"),
            url=e("STREAM_URL", "").strip(),
            key=e("STREAM_KEY", "").strip(),
            audio_bitrate=e("LOOP_AUDIO_BITRATE", "192k").strip() or "192k",
            audio_rate=env_int("LOOP_AUDIO_RATE", 44100, minimum=8000),
            stall_timeout=env_int("LOOP_STALL_TIMEOUT", 30, minimum=5),
            backoff_min=env_int("LOOP_BACKOFF_MIN", 5, minimum=1),
            backoff_max=env_int("LOOP_BACKOFF_MAX", 60, minimum=1),
            stable_after=env_int("LOOP_STABLE_AFTER", 600, minimum=1),
            alert_restarts_per_hour=env_int("LOOP_ALERT_RESTARTS_PER_HOUR", 5, minimum=1),
            rw_timeout_us=env_int("LOOP_RW_TIMEOUT_US", 15_000_000, minimum=0),
            heartbeat_file=e("LOOP_HEARTBEAT_FILE", HEARTBEAT_FILE_DEFAULT),
            realtime=e("LOOP_REALTIME", "true").strip().lower() in ("1", "true", "yes"),
            webhook=e("DISCORD_WEBHOOK_URL", "").strip(),
        )

    def validate(self) -> list[str]:
        errors = []
        if not self.url:
            errors.append("STREAM_URL is not set")
        if self.key and not valid_stream_key(self.key):
            errors.append("STREAM_KEY contains forbidden characters")
        if not self.key and self.url.startswith(("rtmp://", "rtmps://")):
            errors.append("STREAM_KEY is not set")
        for label, path in (("LOOP_VIDEO", self.video), ("LOOP_AUDIO", self.audio)):
            if not Path(path).is_file():
                errors.append(f"{label} not found: {path}")
        if self.backoff_max < self.backoff_min:
            errors.append("LOOP_BACKOFF_MAX < LOOP_BACKOFF_MIN")
        return errors


def redact(text: str, secrets: list[str]) -> str:
    # Longest first so the full destination is replaced before the bare key.
    for s in sorted(secrets, key=len, reverse=True):
        if s:
            text = text.replace(s, "***")
    return text


def build_command(cfg: Config) -> list[str]:
    re_opt = ["-re"] if cfg.realtime else []
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-nostats",
        "-loglevel", "warning",
        "-progress", "pipe:1", "-stats_period", "1",
        # Video: silent loop, copied as-is (no re-encode).
        *re_opt, "-stream_loop", "-1", "-i", cfg.video,
        # Audio: the WAV master, looped and encoded fresh every lap.
        # Encoding from PCM keeps the lap boundary gapless; a pre-made AAC
        # would not divide into whole AAC frames.
        *re_opt, "-stream_loop", "-1", "-i", cfg.audio,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", cfg.audio_bitrate, "-ar", str(cfg.audio_rate), "-ac", "2",
        "-flvflags", "no_duration_filesize",
    ]
    if cfg.rw_timeout_us and cfg.destination.startswith(("rtmp://", "rtmps://")):
        cmd += ["-rw_timeout", str(cfg.rw_timeout_us)]
    cmd += ["-f", "flv", cfg.destination]
    return cmd


class ProgressWatch:
    """Tracks the ffmpeg -progress out_time and when it last advanced."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self.out_time_us = -1
        self.last_advance = clock()
        self.speed = ""
        self.ended = False

    def feed(self, line: str) -> bool:
        """Feed one progress line. Returns True when output time advanced."""
        key, sep, value = line.strip().partition("=")
        if not sep:
            return False
        if key == "speed":
            self.speed = value.strip()
        elif key == "progress" and value.strip() == "end":
            self.ended = True
        elif key in ("out_time_us", "out_time_ms"):
            try:
                us = int(value)
            except ValueError:
                return False
            with self._lock:
                if us > self.out_time_us:
                    self.out_time_us = us
                    self.last_advance = self._clock()
                    return True
        return False

    def stalled_for(self) -> float:
        with self._lock:
            return self._clock() - self.last_advance


class Backoff:
    def __init__(self, minimum: int, maximum: int, stable_after: int):
        self.minimum, self.maximum, self.stable_after = minimum, maximum, stable_after
        self.current = minimum

    def next_delay(self, ran_for: float) -> int:
        """Delay before the next start, given how long the last run lasted."""
        if ran_for >= self.stable_after:
            self.current = self.minimum
        delay = self.current
        self.current = min(self.maximum, self.current * 2)
        return delay


class RestartAlarm:
    """Fires once when restarts within the last hour reach the threshold."""

    def __init__(self, threshold: int, window: float = 3600.0, clock=time.monotonic):
        self.threshold, self.window, self._clock = threshold, window, clock
        self.events: collections.deque[float] = collections.deque()
        self.alerted_at: float | None = None

    def record(self) -> bool:
        now = self._clock()
        self.events.append(now)
        while self.events and now - self.events[0] > self.window:
            self.events.popleft()
        if len(self.events) >= self.threshold:
            if self.alerted_at is None or now - self.alerted_at > self.window:
                self.alerted_at = now
                return True
        return False


def notify(cfg: Config, message: str) -> None:
    log.warning("ALERT: %s", message)
    if not cfg.webhook:
        return
    try:
        req = urllib.request.Request(
            cfg.webhook,
            data=json.dumps({"content": message}).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10).close()
    except Exception as exc:  # never let notification break streaming
        log.warning("notify failed: %s", redact(str(exc), cfg.secrets))


def touch(path: str) -> None:
    try:
        Path(path).touch()
    except OSError:
        pass


class Streamer:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self.stopping = False
        self.backoff = Backoff(cfg.backoff_min, cfg.backoff_max, cfg.stable_after)
        self.alarm = RestartAlarm(cfg.alert_restarts_per_hour)

    def _pump_stderr(self, stream) -> None:
        for raw in iter(stream.readline, ""):
            line = raw.rstrip()
            if line:
                log.warning("ffmpeg: %s", redact(line, self.cfg.secrets))

    def run_once(self) -> str:
        """Run ffmpeg until it exits or stalls. Returns the reason."""
        cfg = self.cfg
        cmd = build_command(cfg)
        log.info("starting ffmpeg: %s", redact(" ".join(cmd), cfg.secrets))
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, text=True, bufsize=1,
        )
        watch = ProgressWatch()
        err_thread = threading.Thread(target=self._pump_stderr, args=(self.proc.stderr,), daemon=True)
        err_thread.start()

        def pump_progress():
            last_log = 0.0
            for line in iter(self.proc.stdout.readline, ""):
                if watch.feed(line):
                    touch(cfg.heartbeat_file)
                    now = time.monotonic()
                    if now - last_log >= 300:
                        last_log = now
                        log.info("progress out_time=%.1fs speed=%s",
                                 watch.out_time_us / 1e6, watch.speed)

        threading.Thread(target=pump_progress, daemon=True).start()

        while True:
            if self.proc.poll() is not None:
                err_thread.join(timeout=2)  # log ffmpeg's last error lines first
                return f"ffmpeg exited rc={self.proc.returncode}"
            if self.stopping:
                self._kill()
                return "stopping"
            stalled = watch.stalled_for()
            if stalled >= cfg.stall_timeout:
                self._kill()
                return f"output time did not advance for {stalled:.0f}s"
            time.sleep(1)

    def _kill(self) -> None:
        if not self.proc or self.proc.poll() is not None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()

    def stop(self, *_args) -> None:
        self.stopping = True

    def serve(self) -> None:
        while not self.stopping:
            started = time.monotonic()
            reason = self.run_once()
            if self.stopping:
                break
            ran_for = time.monotonic() - started
            delay = self.backoff.next_delay(ran_for)
            log.warning("stream ended after %.0fs (%s); reconnecting in %ds",
                        ran_for, reason, delay)
            if self.alarm.record():
                notify(self.cfg, f"CH3 loop: {len(self.alarm.events)} reconnects within 1h "
                                 f"(last: {reason})")
            for _ in range(delay):
                if self.stopping:
                    break
                time.sleep(1)
        log.info("stopped")


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = Config.from_env()
    errors = cfg.validate()
    if errors:
        for err in errors:
            log.error("config: %s", redact(err, cfg.secrets))
        return 2
    log.info("config: video=%s audio=%s url_host=%s key=%s",
             cfg.video, cfg.audio, re.sub(r"^(\w+://[^/]+).*", r"\1", cfg.url),
             "set" if cfg.key else "unset")
    streamer = Streamer(cfg)
    signal.signal(signal.SIGTERM, streamer.stop)
    signal.signal(signal.SIGINT, streamer.stop)
    streamer.serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
