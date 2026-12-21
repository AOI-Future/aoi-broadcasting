import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "loop"))
import stream  # noqa: E402

KEY = "abcd-1234-efgh-5678"


def make_cfg(**kw):
    base = dict(video="/v.mp4", audio="/a.wav", url="rtmp://a.rtmp.youtube.com/live2", key=KEY)
    base.update(kw)
    return stream.Config(**base)


class CommandTests(unittest.TestCase):
    def test_both_inputs_loop_and_video_is_copied(self):
        cmd = stream.build_command(make_cfg())
        self.assertEqual(cmd.count("-stream_loop"), 2)
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy")
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")
        self.assertEqual(cmd.count("-re"), 2)
        self.assertEqual(cmd[-2:], ["flv", "rtmp://a.rtmp.youtube.com/live2/" + KEY])
        self.assertIn("pipe:1", cmd)

    def test_no_loudness_processing(self):
        joined = " ".join(stream.build_command(make_cfg()))
        for word in ("loudnorm", "-af", "-filter", "volume"):
            self.assertNotIn(word, joined)

    def test_realtime_off_drops_re(self):
        self.assertNotIn("-re", stream.build_command(make_cfg(realtime=False)))

    def test_rw_timeout_only_for_rtmp(self):
        self.assertIn("-rw_timeout", stream.build_command(make_cfg()))
        self.assertNotIn("-rw_timeout",
                         stream.build_command(make_cfg(url="/tmp/out.flv", key="")))


class SecretTests(unittest.TestCase):
    def test_redact_masks_destination_and_key(self):
        cfg = make_cfg(webhook="https://discord.example/hook/secret")
        line = ("Error opening output rtmp://a.rtmp.youtube.com/live2/" + KEY
                + " key " + KEY + " hook https://discord.example/hook/secret")
        out = stream.redact(line, cfg.secrets)
        self.assertNotIn(KEY, out)
        self.assertNotIn("secret", out)
        self.assertIn("***", out)

    def test_repr_hides_key(self):
        self.assertNotIn(KEY, repr(make_cfg()))

    def test_valid_stream_key(self):
        self.assertTrue(stream.valid_stream_key(KEY))
        for bad in ("", "a b", "a\nb", "a/b"):
            self.assertFalse(stream.valid_stream_key(bad))

    def test_validate_errors_do_not_contain_key(self):
        with tempfile.TemporaryDirectory() as d:
            v, a = Path(d, "v.mp4"), Path(d, "a.wav")
            v.write_bytes(b"x")
            a.write_bytes(b"x")
            self.assertEqual(make_cfg(video=str(v), audio=str(a)).validate(), [])
            errs = make_cfg(video=str(v), audio=str(a), key="bad key").validate()
            self.assertEqual(len(errs), 1)
            self.assertNotIn("bad key", errs[0])
            self.assertTrue(make_cfg(key="").validate())

    def test_from_env(self):
        env = {"STREAM_URL": "rtmp://x/live2", "STREAM_KEY": KEY, "LOOP_STALL_TIMEOUT": "1",
               "LOOP_REALTIME": "false"}
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = stream.Config.from_env()
        self.assertEqual(cfg.destination, "rtmp://x/live2/" + KEY)
        self.assertEqual(cfg.stall_timeout, 5)  # clamped to minimum
        self.assertFalse(cfg.realtime)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class ProgressWatchTests(unittest.TestCase):
    def test_stall_measured_from_last_advance_not_last_line(self):
        clock = FakeClock()
        w = stream.ProgressWatch(clock=clock)
        self.assertTrue(w.feed("out_time_us=1000000\n"))
        clock.t = 10
        # ffmpeg keeps printing progress blocks while the muxer is blocked;
        # the same out_time must not count as progress.
        self.assertFalse(w.feed("out_time_us=1000000\n"))
        self.assertFalse(w.feed("speed=0.5x\n"))
        self.assertFalse(w.feed("out_time_us=N/A\n"))
        self.assertEqual(w.stalled_for(), 10)
        self.assertTrue(w.feed("out_time_us=2000000\n"))
        self.assertEqual(w.stalled_for(), 0)
        self.assertEqual(w.speed, "0.5x")

    def test_progress_end(self):
        w = stream.ProgressWatch()
        w.feed("progress=end")
        self.assertTrue(w.ended)


class BackoffTests(unittest.TestCase):
    def test_doubles_to_max_and_resets_after_stable_run(self):
        b = stream.Backoff(5, 60, 600)
        self.assertEqual([b.next_delay(1) for _ in range(6)], [5, 10, 20, 40, 60, 60])
        self.assertEqual(b.next_delay(601), 5)
        self.assertEqual(b.next_delay(1), 10)


class RestartAlarmTests(unittest.TestCase):
    def test_alerts_once_per_window(self):
        clock = FakeClock()
        alarm = stream.RestartAlarm(5, clock=clock)
        fired = []
        for i in range(8):
            clock.t = i * 60
            fired.append(alarm.record())
        self.assertEqual(fired, [False] * 4 + [True] + [False] * 3)

    def test_old_events_expire(self):
        clock = FakeClock()
        alarm = stream.RestartAlarm(3, clock=clock)
        for t in (0, 1000, 4000, 5000):
            clock.t = t
            self.assertFalse(alarm.record())


class RunOnceTests(unittest.TestCase):
    """run_once against a fake ffmpeg (a tiny Python child process)."""

    def run_fake(self, script, **kw):
        with tempfile.TemporaryDirectory() as d:
            cfg = make_cfg(stall_timeout=2, heartbeat_file=str(Path(d, "hb")), **kw)
            s = stream.Streamer(cfg)
            fake = [sys.executable, "-c", script]
            with mock.patch.object(stream, "build_command", return_value=fake), \
                    self.assertLogs("loop", level="INFO") as logs:
                reason = s.run_once()
            return reason, Path(d, "hb").exists(), "\n".join(logs.output)

    def test_stuck_process_is_restarted_even_though_it_is_alive(self):
        # Keeps printing progress with the same out_time, like a blocked muxer.
        script = ("import time,sys\n"
                  "for i in range(100):\n"
                  "    print('out_time_us=1000000', flush=True); time.sleep(0.2)\n")
        reason, hb, _ = self.run_fake(script)
        self.assertIn("did not advance", reason)
        self.assertTrue(hb)

    def test_exit_is_reported_and_stderr_is_redacted(self):
        script = ("import sys\n"
                  f"print('Error opening output rtmp://a.rtmp.youtube.com/live2/{KEY}', file=sys.stderr)\n"
                  "sys.exit(1)\n")
        reason, _, logs = self.run_fake(script)
        self.assertIn("rc=1", reason)
        self.assertNotIn(KEY, logs)
        self.assertIn("***", logs)


class RecentSpeedTests(unittest.TestCase):
    def test_speed_over_window_and_stall_reads_slow(self):
        clock = FakeClock()
        w = stream.ProgressWatch(clock=clock, window=10)
        for t in range(0, 21):
            clock.t = t
            w.feed(f"out_time_us={t * 1_000_000}")
        self.assertAlmostEqual(w.recent_speed(), 1.0, places=2)
        # Half speed for a full window.
        for t in range(21, 41):
            clock.t = t
            w.feed(f"out_time_us={int(20e6 + (t - 20) * 0.5e6)}")
        self.assertLess(w.recent_speed(), 0.6)

    def test_none_until_window_seen(self):
        clock = FakeClock()
        w = stream.ProgressWatch(clock=clock, window=10)
        w.feed("out_time_us=1")
        clock.t = 5
        self.assertIsNone(w.recent_speed())


FAKE_FFMPEG = r"""#!/usr/bin/env python3
import os, signal, sys, time
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "fail":
    print("Connection refused", file=sys.stderr)
    sys.exit(1)
def bye(*_):
    open(os.environ["FAKE_MARK"], "w").write("terminated")
    sys.exit(255)
signal.signal(signal.SIGTERM, bye)
rate = 0.5 if mode == "slow" else 1.0
t0 = time.time()
while True:
    us = int((time.time() - t0) * rate * 1e6) + 1
    print(f"out_time_us={us}\nspeed={rate}x\nprogress=continue", flush=True)
    time.sleep(0.2)
"""


class ServeProcessTests(unittest.TestCase):
    """Runs stream.py as a process with a fake ffmpeg first on PATH."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        fake = d / "ffmpeg"
        fake.write_text(FAKE_FFMPEG)
        fake.chmod(0o755)
        (d / "v.mp4").write_bytes(b"x")
        (d / "a.wav").write_bytes(b"x")
        self.env = {
            "PATH": f"{d}:{os.environ['PATH']}",
            "STREAM_URL": "rtmp://127.0.0.1:1/live", "STREAM_KEY": KEY,
            "LOOP_VIDEO": str(d / "v.mp4"), "LOOP_AUDIO": str(d / "a.wav"),
            "LOOP_HEARTBEAT_FILE": str(d / "hb"), "FAKE_MARK": str(d / "mark"),
            "LOOP_BACKOFF_MIN": "1", "LOOP_BACKOFF_MAX": "1",
        }
        self.d = d

    def tearDown(self):
        self.tmp.cleanup()

    def start(self, **extra):
        import subprocess
        script = Path(__file__).resolve().parent.parent / "loop" / "stream.py"
        return subprocess.Popen([sys.executable, str(script)], env={**self.env, **extra},
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def wait_for(self, path, timeout=10):
        end = time.time() + timeout
        while time.time() < end and not path.exists():
            time.sleep(0.1)
        return path.exists()

    def test_sigterm_stops_ffmpeg_and_exits_zero(self):
        import signal
        p = self.start()
        try:
            self.assertTrue(self.wait_for(self.d / "hb"), "heartbeat never written")
            p.send_signal(signal.SIGTERM)
            out, _ = p.communicate(timeout=15)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual((self.d / "mark").read_text(), "terminated")
        self.assertIn("stopped", out)
        self.assertNotIn(KEY, out)

    def test_consecutive_failures_exit_nonzero(self):
        p = self.start(FAKE_MODE="fail", LOOP_MAX_CONSECUTIVE_FAILURES="3")
        out, _ = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 1, out)
        self.assertEqual(out.count("starting ffmpeg"), 3)
        self.assertIn("3 failed starts in a row", out)
        self.assertNotIn(KEY, out)

    def test_slow_speed_alerts_once(self):
        import signal
        p = self.start(FAKE_MODE="slow", LOOP_SLOW_AFTER="2")
        try:
            end = time.time() + 15
            lines = []
            while time.time() < end:
                line = p.stdout.readline()
                lines.append(line)
                if "ALERT" in line:
                    break
            p.send_signal(signal.SIGTERM)
            rest, _ = p.communicate(timeout=15)
        finally:
            if p.poll() is None:
                p.kill()
        out = "".join(lines) + rest
        self.assertEqual(out.count("ALERT"), 1, out)
        self.assertIn("below 0.9x", out)


if __name__ == "__main__":
    unittest.main()
