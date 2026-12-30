import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops" / "visual-rotation"))
import rotate_visuals  # noqa: E402

TEE = "[f=flv:onfail=ignore]rtmp://example.invalid/live/KEY"
H264_AAC = [
    {"codec_type": "video", "codec_name": "h264", "duration": "6180", "bit_rate": "1500000"},
    {"codec_type": "audio", "codec_name": "aac", "duration": "6180", "bit_rate": "192000"},
]
FORMAT = {"duration": "6180.0", "size": "1310000000"}


class FakeProc:
    def __init__(self, polls=(0,)):
        self._polls = list(polls)

    def poll(self):
        return self._polls.pop(0) if len(self._polls) > 1 else self._polls[0]


def snapshot(root: Path) -> dict:
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*") if p.is_file()
    }


class RecordedLoopBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.music = self.root / "music"
        self.recording = self.music / "recorded" / "rec.mp4"
        self.recording.parent.mkdir(parents=True)
        self.recording.write_bytes(b"recording")
        self.patch(
            MUSIC_DIR=self.music,
            NORMALIZED_DIR=self.root / "normalized",
            VIDEO_CACHE_DIR=self.root / "video_cache",
            HEALTHCHECK_FILE=self.root / "healthcheck",
            RECORDED_LOOP_FILE="rec.mp4",
            RECORDED_LOOP_PLAYS=1,
            # Fake ffmpeg processes end at once; count that as a full play
            # except in the tests about failed runs.
            RECORDED_SHORT_RUN_SEC=0,
        )

    def patch(self, **attrs):
        for name, value in attrs.items():
            p = mock.patch.object(main, name, value)
            p.start()
            self.addCleanup(p.stop)

    def probe(self, streams, **fmt):
        out = json.dumps({"streams": streams, "format": {**FORMAT, **fmt}})
        done = subprocess.CompletedProcess([], 0, stdout=out, stderr="")
        return mock.patch.object(main.subprocess, "run", return_value=done)


class DefaultCommandTests(RecordedLoopBase):
    """Without the setting, the ffmpeg arguments are exactly the previous ones."""

    AUDIO_AND_OUTPUT = [
        "-f", "concat", "-safe", "0", "-i", "/t/playlist.txt",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-shortest", "-f", "tee", "-map", "0:v", "-map", "1:a", TEE,
    ]

    def argv(self, video_playlist):
        with mock.patch.object(main.subprocess, "Popen", return_value=FakeProc()) as popen, \
                mock.patch.object(main, "_ensure_loop_video"):
            self.assertEqual(
                main.run_ffmpeg(Path("/t/playlist.txt"), TEE, video_playlist=video_playlist),
                (0, False),
            )
        return popen.call_args.args[0]

    def test_clip_playlist_arguments_unchanged(self):
        self.assertEqual(
            self.argv(Path("/t/video_playlist.txt")),
            ["ffmpeg", "-re", "-f", "concat", "-safe", "0", "-i", "/t/video_playlist.txt",
             *self.AUDIO_AND_OUTPUT],
        )

    def test_static_background_arguments_unchanged(self):
        self.assertEqual(
            self.argv(None),
            ["ffmpeg", "-re", "-stream_loop", "-1", "-i", "/tmp/loop.flv", *self.AUDIO_AND_OUTPUT],
        )

    def test_mode_is_off_without_the_setting(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("RECORDED_LOOP")}
        out = subprocess.run(
            [sys.executable, "-c",
             "import main; print(repr(main.RECORDED_LOOP_FILE), main.recorded_loop_source())"],
            cwd=ROOT, env=env, capture_output=True, text=True, check=True,
        )
        self.assertEqual(out.stdout.strip().splitlines()[-1], "'' None")


class RecordedSourceTests(RecordedLoopBase):
    def test_usable_recording(self):
        with self.probe(H264_AAC):
            self.assertEqual(main.recorded_loop_source(), self.recording)

    def test_unusable_recordings_fall_back(self):
        for streams in (H264_AAC[:1], H264_AAC[1:], [],
                        [{"codec_type": "video", "codec_name": "hevc"}, H264_AAC[1]],
                        [H264_AAC[0], {"codec_type": "audio", "codec_name": "opus"}]):
            with self.subTest(streams=streams), self.probe(streams), \
                    self.assertLogs(main.log, "ERROR"):
                self.assertIsNone(main.recorded_loop_source())

    def test_missing_file_falls_back(self):
        self.recording.unlink()
        with self.assertLogs(main.log, "ERROR"):
            self.assertIsNone(main.recorded_loop_source())

    def test_is_file_permission_error_falls_back(self):
        # Python 3.11 (the container) raises here; newer versions return False.
        with mock.patch.object(Path, "is_file", side_effect=PermissionError(13, "denied")), \
                self.assertLogs(main.log, "ERROR"):
            self.assertIsNone(main.recorded_loop_source())

    @unittest.skipIf(os.geteuid() == 0, "root ignores permissions")
    def test_unsearchable_folder_falls_back(self):
        self.recording.parent.chmod(0)
        self.addCleanup(self.recording.parent.chmod, 0o755)
        with self.assertLogs(main.log, "ERROR"):
            self.assertIsNone(main.recorded_loop_source())

    def test_short_recording_falls_back(self):
        with self.probe(H264_AAC, duration="599.9"), self.assertLogs(main.log, "ERROR") as logs:
            self.assertIsNone(main.recorded_loop_source())
        self.assertIn("too short", logs.output[0])

    def test_truncated_recording_falls_back(self):
        with self.probe(H264_AAC, size="900000000"), self.assertLogs(main.log, "ERROR") as logs:
            self.assertIsNone(main.recorded_loop_source())
        self.assertIn("truncated", logs.output[0])

    def test_paths_are_rejected(self):
        # A cache or video/ path would put the file in reach of pruning/rotation.
        for name in ("/data/video_cache/rec.flv", "../video/rec.mp4", "..", "a\nb.mp4"):
            with self.subTest(name=name), mock.patch.object(main, "RECORDED_LOOP_FILE", name), \
                    self.assertLogs(main.log, "ERROR"):
                self.assertIsNone(main.recorded_loop_source())

    def test_probe_failure_falls_back(self):
        with mock.patch.object(main.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("ffprobe", 30)), \
                self.assertLogs(main.log, "ERROR"):
            self.assertIsNone(main.recorded_loop_source())


class RecordedCommandTests(RecordedLoopBase):
    def test_arguments(self):
        self.assertEqual(
            main.build_recorded_cmd(self.recording, TEE),
            ["ffmpeg", "-re", "-stream_loop", "0", "-i", str(self.recording),
             "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
             "-tag:v", "7", "-tag:a", "10", "-f", "tee", TEE],
        )

    def test_plays_per_run(self):
        self.patch(RECORDED_LOOP_PLAYS=3)
        cmd = main.build_recorded_cmd(self.recording, TEE)
        self.assertEqual(cmd[cmd.index("-stream_loop") + 1], "2")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class RealFfmpegTests(RecordedLoopBase):
    """A short clip with the recording's real shape: High, 24fps, -g 48, AAC 192k."""

    def setUp(self):
        super().setUp()
        self.patch(RECORDED_LOOP_MIN_SEC=1)
        self.ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=4",
                "-f", "lavfi", "-i", "sine=r=44100:d=4", "-ac", "2",
                "-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast",
                "-g", "48", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", str(self.recording))

    def ff(self, *args):
        return subprocess.run(["ffmpeg", "-v", "error", "-y", *args],
                              check=True, capture_output=True).stdout

    def stream(self, plays):
        """Run the real command (without real-time pacing) into two FLV files."""
        self.patch(RECORDED_LOOP_PLAYS=plays)
        outs = [self.root / "a.flv", self.root / "b.flv"]
        tee = "|".join(f"[f=flv:onfail=ignore]{o}" for o in outs)
        cmd = main.build_recorded_cmd(self.recording, tee)
        subprocess.run([a for a in cmd if a != "-re"], check=True, capture_output=True)
        return outs

    def dts(self, path, stream):
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", stream,
             "-show_entries", "packet=dts_time", "-of", "json", str(path)],
            check=True, capture_output=True, text=True).stdout
        return [float(p["dts_time"]) for p in json.loads(out)["packets"]]

    def test_keeps_audio_and_video_bits(self):
        self.assertEqual(main.recorded_loop_source(), self.recording)
        audio = ("-map", "0:a", "-c", "copy", "-f", "adts", "-")
        video = ("-map", "0:v", "-c", "copy", "-bsf:v", "h264_mp4toannexb", "-f", "h264", "-")
        for out in self.stream(plays=1):
            for what in (audio, video):
                self.assertEqual(self.ff("-i", str(out), *what),
                                 self.ff("-i", str(self.recording), *what))

    def test_seams_are_monotonic_and_small(self):
        out = self.stream(plays=3)[0]
        for stream in ("v:0", "a:0"):
            with self.subTest(stream=stream):
                times = self.dts(out, stream)
                self.assertEqual(len(times), 3 * len(self.dts(self.recording, stream)))
                steps = [b - a for a, b in zip(times, times[1:])]
                self.assertGreater(min(steps), 0)
                self.assertLess(max(steps), 0.1)

    def test_partly_copied_file_is_rejected(self):
        # ffmpeg itself exits 0 on such a file, and its duration looks complete.
        data = self.recording.read_bytes()
        self.recording.write_bytes(data[: len(data) // 2])
        with self.assertLogs(main.log, "ERROR") as logs:
            self.assertIsNone(main.recorded_loop_source())
        self.assertIn("truncated", logs.output[0])


class RecordedMainLoopTests(RecordedLoopBase):
    def setUp(self):
        super().setUp()
        # Files the normal cycle would prune or replace, next to the recording.
        for rel in ("music/track.wav", "music/video/clip.mp4",
                    "normalized/stale.wav", "video_cache/stale.flv"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(rel.encode())

    def run_main(self, sleeps=1, **popen):
        """Run main() until the given number of sleeps, then interrupt it."""
        effects = [None] * (sleeps - 1) + [KeyboardInterrupt]
        with mock.patch.object(main, "build_outputs", return_value=TEE), \
                mock.patch.object(main.time, "sleep", side_effect=effects) as sleep, \
                mock.patch.object(main.subprocess, "Popen", **popen) as p:
            main.main()
        return p, sleep

    def test_recorded_cycle_touches_no_media_or_cache(self):
        before = snapshot(self.root)
        with self.probe(H264_AAC) as run, \
                mock.patch.object(main, "run_idle_maintenance") as maintenance, \
                mock.patch.object(main, "source_tracks") as tracks, \
                mock.patch.object(main, "normalize_tracks") as normalize, \
                mock.patch.object(main, "ensure_video_cache") as cache, \
                mock.patch.object(main.BackgroundNormalizer, "start") as background:
            popen, _ = self.run_main(sleeps=3, side_effect=lambda *a, **k: FakeProc())
        self.assertEqual(popen.call_count, 3)
        for call in popen.call_args_list:
            self.assertEqual(call.args[0], main.build_recorded_cmd(self.recording, TEE))
        for skipped in (maintenance, tracks, normalize, cache, background):
            skipped.assert_not_called()
        self.assertEqual({c.args[0][0] for c in run.call_args_list}, {"ffprobe"})
        after = snapshot(self.root)
        after.pop("healthcheck")
        self.assertEqual(after, before)

    def test_no_normalization_while_recording_plays(self):
        self.patch(NORMALIZE_DURING_STREAM_INTERVAL=-1)  # due on every tick
        with mock.patch.object(main, "normalize_tracks", return_value=0) as normalize, \
                mock.patch.object(main.time, "sleep"):
            for maintain, calls in ((False, 0), (True, 1)):
                with mock.patch.object(main.subprocess, "Popen", return_value=FakeProc([None, 0])):
                    main._run_stream(["ffmpeg"], maintain_tracks=maintain)
                self.assertEqual(normalize.call_count, calls)

    def test_failures_back_off(self):
        self.patch(RESTART_DELAY=5, MAX_RESTART_DELAY=15, RECORDED_SHORT_RUN_SEC=60)
        with self.probe(H264_AAC):
            _, sleep = self.run_main(sleeps=3, side_effect=lambda *a, **k: FakeProc([1]))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [10, 15, 15])

    def run_failing(self, rc, sleeps):
        """Every ffmpeg run ends at once; normal playback finds no tracks and waits."""
        self.patch(RECORDED_SHORT_RUN_SEC=60, RESTART_DELAY=5, MAX_RESTART_DELAY=60, WAIT_NO_MUSIC=30)
        with self.probe(H264_AAC), \
                mock.patch.object(main, "run_idle_maintenance", return_value=(0, 0, 0, 0)) as normal, \
                mock.patch.object(main, "source_tracks", return_value=[]), \
                self.assertLogs(main.log, "ERROR") as logs:
            popen, sleep = self.run_main(sleeps=sleeps, side_effect=lambda *a, **k: FakeProc([rc]))
        return popen.call_count, [c.args[0] for c in sleep.call_args_list], normal.call_count, logs.output

    def test_repeated_short_runs_give_one_normal_cycle(self):
        for rc in (1, 0):
            with self.subTest(rc=rc):
                runs, sleeps, normal, errors = self.run_failing(rc, sleeps=6)
                # 5 failed runs, one normal cycle (30s wait), then the recording again.
                self.assertEqual(runs, main.RECORDED_MAX_FAILURES + 1)
                self.assertEqual(sleeps, [10, 20, 40, 60, 30, 10])
                self.assertEqual(normal, 1)
                self.assertEqual(len(errors), 1)
                self.assertIn("failed 5 times in a row", errors[0])

    def test_long_run_resets_the_failure_count(self):
        # Runs of 1, 1, 1, 1, 100, 1, 1, 1, 1 seconds never reach five in a row.
        self.patch(RECORDED_SHORT_RUN_SEC=60)
        clock = [0.0]
        lengths = iter([1, 1, 1, 1, 100, 1, 1, 1, 1])

        def fake_stream(cmd, **kwargs):
            clock[0] += next(lengths)
            return 1, False

        with self.probe(H264_AAC), \
                mock.patch.object(main, "_run_stream", side_effect=fake_stream), \
                mock.patch.object(main.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(main, "run_idle_maintenance") as normal:
            self.run_main(sleeps=9)
        normal.assert_not_called()
        self.assertIsNone(next(lengths, None))

    def test_lost_connections_after_long_runs_do_not_back_off(self):
        # Long runs that end with an error wait 5 s every time. Runs that fail at
        # once back off, and the next long run brings the wait down again.
        self.patch(RECORDED_SHORT_RUN_SEC=60, RESTART_DELAY=5, MAX_RESTART_DELAY=60)
        clock = [0.0]
        lengths = iter([86400] * 6 + [1, 1, 1, 86400, 1])

        def fake_stream(cmd, **kwargs):
            clock[0] += next(lengths)
            return 224, False

        with self.probe(H264_AAC), \
                mock.patch.object(main, "_run_stream", side_effect=fake_stream), \
                mock.patch.object(main.time, "monotonic", side_effect=lambda: clock[0]):
            _, sleep = self.run_main(sleeps=11)
        self.assertEqual([c.args[0] for c in sleep.call_args_list],
                         [5] * 6 + [10, 20, 40, 5, 10])

    def test_unreadable_folder_reaches_normal_playback(self):
        with mock.patch.object(Path, "is_file", side_effect=PermissionError(13, "denied")), \
                mock.patch.object(main, "run_idle_maintenance", return_value=(0, 0, 0, 0)) as normal, \
                mock.patch.object(main, "source_tracks", return_value=[]), \
                self.assertLogs(main.log, "ERROR"):
            self.run_main()
        normal.assert_called_once()

    def test_missing_recording_uses_normal_playback(self):
        self.recording.unlink()
        with mock.patch.object(main, "run_idle_maintenance", return_value=(0, 0, 0, 0)) as maintenance, \
                mock.patch.object(main, "source_tracks", return_value=[]), \
                self.assertLogs(main.log, "ERROR"):
            popen, _ = self.run_main()
        maintenance.assert_called_once()
        popen.assert_not_called()


class RecordingIsOutOfReachTests(RecordedLoopBase):
    """Pruning and rotation in normal playback must not touch recorded/ either."""

    def test_normal_maintenance_keeps_recording(self):
        for sub in ("normalized", "video_cache"):
            (self.root / sub).mkdir()
        (self.root / "normalized" / "stale.wav").write_bytes(b"x")
        (self.root / "video_cache" / "stale.flv").write_bytes(b"x")
        self.patch(ARCHIVE_ENABLED=True, ARCHIVE_DIR=self.root / "archive")
        os.utime(self.recording, (0, 0))
        self.assertEqual(main.run_idle_maintenance(), (0, 0, 1, 1))
        self.assertEqual(self.recording.read_bytes(), b"recording")
        self.assertEqual(main.source_tracks(), [])
        self.assertEqual(main.source_video_clips(), [])

    def test_visual_rotation_keeps_recording(self):
        video = self.music / "video"
        video.mkdir()
        for i in range(3):
            (video / f"c{i}.mp4").write_bytes(b"x")
        self.assertEqual(len(rotate_visuals.retire_old(video, 1, False)), 2)
        self.assertEqual(self.recording.read_bytes(), b"recording")

    def test_rotation_config_can_disable_ch2_only(self):
        cfg = {"interval_days": 7, "channels": {
            "ch1": {"enabled": True, "prompts": ["p"]},
            "ch2": {"enabled": False, "prompts": ["p"]},
        }}
        for argv in (["rotate_visuals.py"], ["rotate_visuals.py", "--fill-to-max"]):
            with self.subTest(argv=argv), mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(rotate_visuals, "LOG_FILE", self.root / "rotation.log"), \
                    mock.patch.object(rotate_visuals, "load_json", return_value=cfg), \
                    mock.patch.object(rotate_visuals.logging, "basicConfig"), \
                    mock.patch.object(rotate_visuals.logging, "FileHandler"), \
                    mock.patch.object(rotate_visuals, "run_channel") as run:
                self.assertEqual(rotate_visuals.main(), 0)
            self.assertEqual([c.args[1] for c in run.call_args_list], ["ch1"])


if __name__ == "__main__":
    unittest.main()
