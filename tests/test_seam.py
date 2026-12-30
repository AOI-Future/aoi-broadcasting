import importlib.util
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import main

OPS = Path(__file__).resolve().parents[1] / "ops" / "recorded-loop"


def load(name):
    spec = importlib.util.spec_from_file_location(name, OPS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


seam_test = load("seam_test")
make_loop_file = load("make_loop_file")


class PlanTests(unittest.TestCase):
    def test_content_on_a_packet_boundary(self):
        # Numbers of the 90-minute recording used on CH2.
        self.assertEqual(make_loop_file.plan(232562, 2112, 232559 * 1024), (2, 232559, 0))

    def test_residue_is_at_most_half_a_packet(self):
        for pad in range(0, 1024, 100):
            with self.subTest(pad=pad):
                first, keep, residue = make_loop_file.plan(1000, 1024, 999 * 1024 - pad)
                self.assertEqual(first, 1)
                self.assertLessEqual(first + keep, 1000)
                self.assertLessEqual(abs(residue), 512)


class RelayTests(unittest.TestCase):
    """Whose pause was it?"""

    def relay_pause(self, sender_sleep, receiver_sleep):
        with socket.create_server(("127.0.0.1", 0)) as server:
            def receive():
                conn, _ = server.accept()
                with conn:
                    time.sleep(receiver_sleep)
                    while conn.recv(65536):
                        pass

            thread = threading.Thread(target=receive)
            thread.start()
            relay = seam_test.Relay(server.getsockname()[1])
            relay.start()
            with socket.create_connection(("127.0.0.1", relay.port)) as sender:
                sender.sendall(bytes(16 << 20))  # more than the socket buffers hold
                time.sleep(sender_sleep)
                sender.sendall(b"end")
            thread.join()
            relay.server.close()
        return max(relay.pauses)

    def test_silent_sender(self):
        p = self.relay_pause(sender_sleep=1.5, receiver_sleep=0)
        self.assertGreater(p.seconds, 1.2)
        self.assertLess(p.receiver_wait, 0.5)

    def test_stuck_receiver(self):
        p = self.relay_pause(sender_sleep=0, receiver_sleep=1.5)
        self.assertGreater(p.receiver_wait, 1.2)
        self.assertLess(p.seconds - p.receiver_wait, 0.5)


class ProblemTests(unittest.TestCase):
    def result(self, **changes):
        stream = {"min_step": 0.0232, "max_step": 0.05, "size_mismatches": 0}
        return {"connections": 1, "laps_seen": 2, "stopped_on_purpose": True, "sender_exit": -9,
                "longest_pauses": [], "timestamps_rewritten": 0, "av_drift": 0,
                "video": {**stream, "min_step": 0.041}, "audio": stream, **changes}

    def test_good_run(self):
        self.assertEqual(seam_test.problems(self.result(), True), [])

    def test_tiny_video_step(self):
        video = {"min_step": 0.001, "max_step": 0.05, "size_mismatches": 0}
        self.assertEqual(len(seam_test.problems(self.result(video=video), True)), 1)

    def test_rewritten_timestamps(self):
        self.assertEqual(len(seam_test.problems(self.result(timestamps_rewritten=3), True)), 1)

    def test_pause_names_its_side(self):
        for wait, word in ((0.0, "sender"), (56.0, "receiver")):
            pause = {"seconds": 56.5, "receiver_wait": wait, "at": 66.9, "bytes_before": 1}
            bad = seam_test.problems(self.result(longest_pauses=[pause]), True)
            self.assertEqual(len(bad), 1)
            self.assertTrue(bad[0].startswith(word), bad)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class SeamTests(unittest.TestCase):
    """The command of main.py, sent over RTMP to a receiver on this machine."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.raw = Path(tmp.name) / "raw.mp4"
        cls.loop = Path(tmp.name) / "loop.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=4",
             "-f", "lavfi", "-i", "sine=r=44100:d=4", "-ac", "2",
             "-c:v", "libx264", "-profile:v", "high", "-g", "48", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", str(cls.raw)], check=True)
        assert make_loop_file.main([str(cls.raw), str(cls.loop)]) == 0

    def setUp(self):
        p = mock.patch.object(main, "RECORDED_LOOP_PLAYS", 1)
        p.start()
        self.addCleanup(p.stop)

    def test_sending_goes_on_across_the_seams(self):
        r = seam_test.measure(self.loop, plays=3)
        self.assertEqual(r["problems"], [])
        self.assertEqual((r["connections"], r["laps_seen"]), (1, 3))
        self.assertLess(r["longest_pauses"][0]["seconds"], 1.0)
        self.assertGreater(r["wall_seconds"], 10)  # real-time pace, not a burst

    def test_stopping_early_still_reports(self):
        r = seam_test.measure(self.loop, plays=99, seconds=8, burst=2)
        self.assertTrue(r["stopped_on_purpose"])
        self.assertEqual(r["problems"], [])

    def test_pause_that_lasts_until_the_end_is_reported(self):
        def freeze_later(sender):
            threading.Timer(5, sender.send_signal, [signal.SIGSTOP]).start()

        r = seam_test.measure(self.loop, plays=99, seconds=9, on_start=freeze_later)
        self.assertGreater(r["longest_pauses"][0]["seconds"], 3)
        self.assertTrue(any("sender was silent" in p for p in r["problems"]), r["problems"])

    def test_untrimmed_recording_is_reported(self):
        r = seam_test.measure(self.raw, plays=2, realtime=False)
        self.assertTrue(any("overlap" in p for p in r["problems"]), r["problems"])

    def test_video_is_untouched(self):
        sums = [subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-map", "0:v", "-c", "copy",
                                "-f", "md5", "-"], check=True, capture_output=True).stdout
                for f in (self.raw, self.loop)]
        self.assertEqual(*sums)

    def test_existing_file_is_not_overwritten(self):
        before = self.loop.read_bytes()
        self.assertEqual(make_loop_file.main([str(self.raw), str(self.loop)]), 2)
        self.assertEqual(self.loop.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
