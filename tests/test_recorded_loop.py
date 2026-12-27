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
    {"codec_type": "video", "codec_name": "h264"},
    {"codec_type": "audio", "codec_name": "aac"},
]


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
        )

    def patch(self, **attrs):
        for name, value in attrs.items():
            p = mock.patch.object(main, name, value)
            p.start()
            self.addCleanup(p.stop)

    def probe(self, streams):
        done = subprocess.CompletedProcess([], 0, stdout=json.dumps({"streams": streams}), stderr="")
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
    def test_real_ffmpeg_keeps_audio_and_video_bits(self):
        def ff(*args):
            return subprocess.run(["ffmpeg", "-v", "error", "-y", *args],
                                  check=True, capture_output=True).stdout

        ff("-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=2",
           "-f", "lavfi", "-i", "sine=r=44100:d=2", "-ac", "2",
           "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", str(self.recording))
        self.assertEqual(main.recorded_loop_source(), self.recording)
        outs = [self.root / "a.flv", self.root / "b.flv"]
        tee = "|".join(f"[f=flv:onfail=ignore]{o}" for o in outs)
        cmd = main.build_recorded_cmd(self.recording, tee)
        subprocess.run([a for a in cmd if a != "-re"], check=True, capture_output=True)
        audio = ("-map", "0:a", "-c", "copy", "-f", "adts", "-")
        video = ("-map", "0:v", "-c", "copy", "-bsf:v", "h264_mp4toannexb", "-f", "h264", "-")
        for out in outs:
            for what in (audio, video):
                self.assertEqual(ff("-i", str(out), *what), ff("-i", str(self.recording), *what))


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
        self.patch(RESTART_DELAY=5, MAX_RESTART_DELAY=15)
        with self.probe(H264_AAC):
            _, sleep = self.run_main(sleeps=3, side_effect=lambda *a, **k: FakeProc([1]))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [10, 15, 15])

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
