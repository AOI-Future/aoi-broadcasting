import os
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
