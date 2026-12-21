import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main


class StreamerSecurityTests(unittest.TestCase):
    def test_valid_stream_key_rejects_control_chars(self):
        self.assertFalse(main._valid_stream_key("abc\n123"))
        self.assertFalse(main._valid_stream_key(" bad"))
        self.assertTrue(main._valid_stream_key("abc123-OK"))

    def test_env_int_bounds_and_fallback(self):
        old = os.environ.get("TEST_INT")
        try:
            os.environ["TEST_INT"] = "0"
            self.assertEqual(main._env_int("TEST_INT", 10, minimum=1), 1)
            os.environ["TEST_INT"] = "5"
            self.assertEqual(main._env_int("TEST_INT", 10, minimum=1), 5)
            os.environ["TEST_INT"] = "NaN?"
            self.assertEqual(main._env_int("TEST_INT", 10, minimum=1), 10)
        finally:
            if old is None:
                os.environ.pop("TEST_INT", None)
            else:
                os.environ["TEST_INT"] = old

    def test_source_tracks_skips_unsafe_and_symlink(self):
        old_music = main.MUSIC_DIR
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            safe = root / "safe.wav"
            unsafe = root / "unsafe\nname.wav"
            safe.write_bytes(b"RIFF")
            unsafe.write_bytes(b"RIFF")
            (root / "link.wav").symlink_to(safe)

            main.MUSIC_DIR = root
            try:
                tracks = main.source_tracks()
            finally:
                main.MUSIC_DIR = old_music

        names = [p.name for p in tracks]
        self.assertEqual(names, ["safe.wav"])


    def test_archive_disabled_by_default(self):
        self.assertFalse(main.ARCHIVE_ENABLED)
        self.assertEqual(main.archive_old_files(), 0)
        self.assertEqual(main.prune_archive(), 0)


class MusicDirFingerprintTests(unittest.TestCase):
    def test_empty_directory(self):
        old_music = main.MUSIC_DIR
        with tempfile.TemporaryDirectory() as d:
            main.MUSIC_DIR = Path(d)
            try:
                fp = main._music_dir_fingerprint()
            finally:
                main.MUSIC_DIR = old_music
        self.assertIsInstance(fp, str)
        self.assertEqual(len(fp), 64)

    def test_stable_with_same_files(self):
        old_music = main.MUSIC_DIR
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.wav").write_bytes(b"RIFF" * 100)
            (root / "b.wav").write_bytes(b"RIFF" * 200)
            main.MUSIC_DIR = root
            try:
                fp1 = main._music_dir_fingerprint()
                fp2 = main._music_dir_fingerprint()
            finally:
                main.MUSIC_DIR = old_music
        self.assertEqual(fp1, fp2)

    def test_changes_on_file_add(self):
        old_music = main.MUSIC_DIR
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.wav").write_bytes(b"RIFF" * 100)
            main.MUSIC_DIR = root
            try:
                fp_before = main._music_dir_fingerprint()
                (root / "b.wav").write_bytes(b"RIFF" * 200)
                fp_after = main._music_dir_fingerprint()
            finally:
                main.MUSIC_DIR = old_music
        self.assertNotEqual(fp_before, fp_after)

    def test_ignores_symlinks(self):
        old_music = main.MUSIC_DIR
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            real = root / "real.wav"
            real.write_bytes(b"RIFF" * 100)
            main.MUSIC_DIR = root
            try:
                fp_before = main._music_dir_fingerprint()
                (root / "link.wav").symlink_to(real)
                fp_after = main._music_dir_fingerprint()
            finally:
                main.MUSIC_DIR = old_music
        self.assertEqual(fp_before, fp_after)


class VideoClipTests(unittest.TestCase):
    def test_source_video_clips_empty_when_no_video_dir(self):
        old_music = main.MUSIC_DIR
        with tempfile.TemporaryDirectory() as d:
            main.MUSIC_DIR = Path(d)
            try:
                clips = main.source_video_clips()
            finally:
                main.MUSIC_DIR = old_music
        self.assertEqual(clips, [])

    def test_source_video_clips_skips_unsafe_and_symlink(self):
        old_music = main.MUSIC_DIR
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            video_dir = root / "video"
            video_dir.mkdir()
            safe = video_dir / "clip.mp4"
            unsafe = video_dir / "bad\nname.mp4"
            safe.write_bytes(b"FTYP")
            unsafe.write_bytes(b"FTYP")
            (video_dir / "link.mp4").symlink_to(safe)

            main.MUSIC_DIR = root
            try:
                clips = main.source_video_clips()
            finally:
                main.MUSIC_DIR = old_music

        self.assertEqual([p.name for p in clips], ["clip.mp4"])

    def test_build_video_playlist_repeat_count(self):
        old_repeat = main.VIDEO_REPEAT_COUNT
        main.VIDEO_REPEAT_COUNT = 3
        try:
            with tempfile.TemporaryDirectory() as d:
                clips = [Path(d) / "a.mp4", Path(d) / "b.mp4"]
                for c in clips:
                    c.write_bytes(b"FTYP")
                playlist = main.build_video_playlist(clips, d)
                lines = playlist.read_text().strip().splitlines()
                self.assertEqual(len(lines), 6)  # 2 clips × 3 repeats
        finally:
            main.VIDEO_REPEAT_COUNT = old_repeat


class ChunkPlaylistTests(unittest.TestCase):
    def test_chunk_playlist_single_repeat(self):
        with tempfile.TemporaryDirectory() as d:
            tracks = []
            for name in ("a.wav", "b.wav", "c.wav"):
                p = Path(d) / name
                p.write_bytes(b"RIFF")
                tracks.append(p)
            playlist = main.build_playlist(tracks, d, repeat=1)
            lines = playlist.read_text().strip().splitlines()
            self.assertEqual(len(lines), 3)

    def test_chunk_playlist_multi_repeat(self):
        with tempfile.TemporaryDirectory() as d:
            tracks = []
            for name in ("a.wav", "b.wav"):
                p = Path(d) / name
                p.write_bytes(b"RIFF")
                tracks.append(p)
            playlist = main.build_playlist(tracks, d, repeat=3)
            lines = playlist.read_text().strip().splitlines()
            self.assertEqual(len(lines), 6)


class VideoFadeTests(unittest.TestCase):
    """VIDEO_FADE_SEC: soft in/out fades burned into each cached clip."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.clip = root / "clip.mp4"
        self.clip.write_bytes(b"x")
        self._old = (main.VIDEO_FADE_SEC, main.VIDEO_CACHE_DIR)
        main.VIDEO_CACHE_DIR = root / "cache"

    def tearDown(self):
        main.VIDEO_FADE_SEC, main.VIDEO_CACHE_DIR = self._old
        self._tmp.cleanup()

    def _encode(self, fade, duration):
        """Run _encode_video_clip with ffprobe/ffmpeg mocked; return the -vf."""
        main.VIDEO_FADE_SEC = fade
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == "ffprobe":
                if duration is None:
                    raise subprocess.CalledProcessError(1, cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{duration}\n", stderr="")
            Path(cmd[-1]).write_bytes(b"flv")
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        out = main.VIDEO_CACHE_DIR / "out.flv"
        with mock.patch.object(main.subprocess, "run", side_effect=fake_run):
            self.assertTrue(main._encode_video_clip(self.clip, out))
        self.assertTrue(out.exists())
        ffmpeg = [c for c in calls if c[0] == "ffmpeg"]
        self.assertEqual(len(ffmpeg), 1)
        return ffmpeg[0][ffmpeg[0].index("-vf") + 1], [c[0] for c in calls]

    def test_default_is_1_5_seconds(self):
        env = {k: v for k, v in os.environ.items() if k != "VIDEO_FADE_SEC"}
        out = subprocess.run(
            [sys.executable, "-c", "import main; print(main.VIDEO_FADE_SEC)"],
            cwd=Path(__file__).resolve().parents[1], env=env,
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(out.stdout.strip().splitlines()[-1], "1.5")

    def test_long_clip_gets_fade_in_and_out(self):
        vf, _ = self._encode(1.5, 90.0)
        self.assertIn("fade=t=in:st=0:d=1.500", vf)
        self.assertIn("fade=t=out:st=88.500:d=1.500", vf)
        self.assertTrue(vf.endswith("format=yuv420p"))

    def test_ch1_short_clip_with_half_second_fade(self):
        # video.md: Ch1 15s clips use VIDEO_FADE_SEC=0.5
        vf, _ = self._encode(0.5, 15.0)
        self.assertIn("fade=t=in:st=0:d=0.500", vf)
        self.assertIn("fade=t=out:st=14.500:d=0.500", vf)

    def test_fade_capped_to_fifth_of_duration(self):
        vf, _ = self._encode(1.5, 5.0)
        self.assertIn("fade=t=in:st=0:d=1.000", vf)
        self.assertIn("fade=t=out:st=4.000:d=1.000", vf)

    def test_too_short_clip_keeps_hard_edges(self):
        vf, _ = self._encode(1.5, 3.0)
        self.assertNotIn("fade=", vf)

    def test_probe_failure_keeps_hard_edges(self):
        vf, _ = self._encode(1.5, None)
        self.assertNotIn("fade=", vf)

    def test_zero_disables_without_probe(self):
        vf, progs = self._encode(0.0, 90.0)
        self.assertNotIn("fade=", vf)
        self.assertNotIn("ffprobe", progs)

    def test_signature_changes_with_fade(self):
        main.VIDEO_FADE_SEC = 1.5
        a = main._video_signature(self.clip)
        main.VIDEO_FADE_SEC = 0.5
        b = main._video_signature(self.clip)
        self.assertNotEqual(a, b)
        main.VIDEO_FADE_SEC = 0.5
        self.assertEqual(b, main._video_signature(self.clip))

    def test_probe_media_duration_parses_ffprobe(self):
        done = subprocess.CompletedProcess([], 0, stdout="12.34\n", stderr="")
        with mock.patch.object(main.subprocess, "run", return_value=done):
            self.assertAlmostEqual(main._probe_media_duration(self.clip), 12.34)
        with mock.patch.object(main.subprocess, "run", side_effect=OSError("no ffprobe")):
            self.assertIsNone(main._probe_media_duration(self.clip))


if __name__ == "__main__":
    unittest.main()
