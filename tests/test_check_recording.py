import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops" / "recorded-loop"))
import check_recording as ck  # noqa: E402

VIDEO = {
    "index": 0, "codec_type": "video", "codec_name": "h264", "codec_tag_string": "avc1",
    "profile": "High", "level": 31, "width": 1280, "height": 720, "pix_fmt": "yuv420p",
    "field_order": "progressive", "sample_aspect_ratio": "1:1", "color_range": "tv",
    "color_space": "bt709", "color_transfer": "bt709", "color_primaries": "bt709",
    "r_frame_rate": "24/1", "avg_frame_rate": "24/1", "has_b_frames": 2,
}
AUDIO = {
    "index": 1, "codec_type": "audio", "codec_name": "aac", "profile": "LC",
    "sample_rate": "44100", "channels": 2,
}
SPS = {"max_num_ref_frames": 5, "max_num_reorder_frames": 2}


def video_stats(seconds=700, gop=48, size=7800, first_size=None, skip=()):
    st = ck.PacketStats(1 / 24)
    for n in range(seconds * 24):
        if n not in skip:
            key = n % gop == 0
            st.add(n / 24 - 2 / 24, n / 24, first_size if n == 0 and first_size else size, key)
    return st


def audio_stats(seconds=700, size=557, start=0.0, skip=()):
    st = ck.PacketStats(1024 / 44100)
    for n in range(int(seconds * 44100 / 1024)):
        if n not in skip:
            t = start + n * 1024 / 44100
            st.add(t, t, size, True)
    return st


class SpecTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vs, cls.aus = video_stats(), audio_stats()

    def failures(self, video=None, audio=None, vs=None, aus=None, sps=None, fmt="mov,mp4,m4a",
                 brand="isom"):
        vs, aus = vs or self.vs, aus or self.aus
        v = {**VIDEO, "nb_frames": str(vs.count), **(video or {})}
        a = {**AUDIO, "nb_frames": str(aus.count), **(audio or {})}
        rows = ck.evaluate({"format": {"format_name": fmt, "tags": {"major_brand": brand}}}, v, a, vs, aus,
                           copy.copy(SPS) if sps is None else sps)
        return [r[0] for r in rows if not r[3]]

    def test_matching_recording_passes_everything(self):
        self.assertEqual(self.failures(), [])

    def test_unset_colour_tags_pass(self):
        # The live rot_* clips carry no colour tags.
        unset = dict.fromkeys(("color_range", "color_space", "color_transfer", "color_primaries"))
        self.assertEqual(self.failures(video=unset), [])

    def test_each_stream_property_is_judged(self):
        for item, change in {
            "映像コーデック": {"codec_name": "hevc"},
            "映像タグ": {"codec_tag_string": "avc3"},
            "profile": {"profile": "High 4:2:2"},
            "level": {"level": 40},
            "解像度": {"width": 1920, "height": 1080},
            "画素の縦横比": {"sample_aspect_ratio": "4:3"},
            "pix_fmt": {"pix_fmt": "yuv444p"},
            "走査": {"field_order": "tt"},
            "色の範囲": {"color_range": "pc"},
            "色の行列": {"color_space": "bt2020nc"},
            "色の伝達特性": {"color_transfer": "iec61966-2-1"},
            "色の原色": {"color_primaries": "bt2020"},
            "fps": {"avg_frame_rate": "2997/125"},
        }.items():
            with self.subTest(item=item):
                self.assertEqual(self.failures(video=change), [item])
        for item, change in {
            "音声コーデック": {"profile": "HE-AAC"},
            "標本化周波数": {"sample_rate": "48000"},
            "チャンネル数": {"channels": 1},
        }.items():
            with self.subTest(item=item):
                self.assertEqual(self.failures(audio=change), [item])
        self.assertEqual(self.failures(fmt="matroska,webm"), ["コンテナ"])
        for brand in ("qt  ", ""):  # QuickTime, or an old .mov without a brand
            self.assertEqual(self.failures(brand=brand), ["コンテナ"])

    def test_sps_limits(self):
        self.assertEqual(self.failures(sps={**SPS, "max_num_ref_frames": 6}), ["refs"])
        self.assertEqual(self.failures(sps={**SPS, "max_num_reorder_frames": 3}), ["B フレームの並べ替え"])
        self.assertEqual(self.failures(sps={}), ["refs"])  # unreadable is not a pass

    def test_keyframe_gap(self):
        self.assertEqual(self.failures(vs=video_stats(gop=24)), [])
        self.assertEqual(self.failures(vs=video_stats(gop=49)), ["キーフレーム間隔の最大"])

    def test_bitrate_limits(self):
        self.assertEqual(self.failures(vs=video_stats(size=9000)), ["映像の平均"])
        self.assertEqual(self.failures(vs=video_stats(size=3000)), ["映像の平均"])
        self.assertEqual(self.failures(vs=video_stats(first_size=400000)), ["映像の1秒窓の最大"])
        self.assertEqual(self.failures(aus=audio_stats(size=200)), ["音声の平均"])

    def test_timestamp_gaps(self):
        self.assertEqual(self.failures(vs=video_stats(skip={100})), ["映像の時刻の乱れ"])
        self.assertEqual(self.failures(aus=audio_stats(skip={100, 101})), ["音声の時刻の乱れ"])

    def test_audio_video_alignment(self):
        self.assertEqual(self.failures(aus=audio_stats(start=0.3)), ["映像と音の始まりの差"])
        self.assertEqual(self.failures(aus=audio_stats(seconds=698)), ["映像と音の終わりの差"])

    def test_length_and_missing_packets(self):
        self.assertEqual(self.failures(vs=video_stats(500), aus=audio_stats(500)), ["尺"])
        self.assertEqual(self.failures(video={"nb_frames": "99999"}), ["映像の欠け"])
        self.assertEqual(self.failures(audio={"nb_frames": "99999"}), ["音声の欠け"])
        # Opposite differences must not cancel out.
        self.assertEqual(
            self.failures(video={"nb_frames": str(self.vs.count + 5)},
                          audio={"nb_frames": str(self.aus.count - 5)}),
            ["映像の欠け", "音声の欠け"])

    def test_peak_window_counts_one_second(self):
        st = ck.PacketStats(1 / 24)
        for n in range(240):
            st.add(n / 24, n / 24, 1000, n % 48 == 0)
        self.assertEqual(st.peak, 24000)
        self.assertAlmostEqual(st.duration, 10.0)


class SpecMatchesBroadcastTests(unittest.TestCase):
    """The checker must follow main.py if the broadcast settings change."""

    def test_encoder_arguments(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(main, "VIDEO_CACHE_DIR", Path(d)), \
                mock.patch.object(main, "VIDEO_FADE_SEC", 0.0), \
                mock.patch.object(main.subprocess, "run") as run:
            main._encode_video_clip(Path(d) / "in.mp4", Path(d) / "out.flv")
        cmd = run.call_args.args[0]

        def value(flag):
            return cmd[cmd.index(flag) + 1]

        self.assertIn("scale=1280:720", value("-vf"))
        self.assertTrue(value("-vf").endswith("format=yuv420p"))
        self.assertEqual(int(value("-r")), ck.FPS)
        self.assertEqual(int(value("-g")) / ck.FPS, ck.MAX_KEY_GAP)
        self.assertEqual(value("-color_range"), "tv")
        kbps = int(value("-b:v").rstrip("k"))
        self.assertTrue(ck.VIDEO_KBPS[0] < kbps < ck.VIDEO_KBPS[1])
        self.assertEqual(ck.MIN_DURATION, main.RECORDED_LOOP_MIN_SEC)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class RealFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = Path(tmp.name)
        cls.srgb = cls.dir / "srgb.mp4"
        cls.ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=4,noise=alls=6:allf=t",
               "-f", "lavfi", "-i", "anoisesrc=r=44100:d=4:a=0.2", "-ac", "2",
               "-vf", "format=yuv420p,setparams=range=tv:color_primaries=bt709"
                      ":color_trc=iec61966-2-1:colorspace=bt709",
               "-c:v", "libx264", "-preset", "medium", "-profile:v", "high", "-level:v", "3.1",
               "-b:v", "1500k", "-maxrate", "1600k", "-bufsize", "1600k", "-g", "48",
               "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(cls.srgb))

    @staticmethod
    def ff(*args):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True)

    def failures(self, path):
        return [r[0] for r in ck.check(str(path)) if not r[3]]

    def test_retag_command_fixes_the_transfer_tag(self):
        self.assertEqual(self.failures(self.srgb), ["色の伝達特性", "尺"])
        out = self.dir / "retag.mp4"
        # Command A in ops/recorded-loop/README.md.
        self.ff("-i", str(self.srgb), "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
                "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                "-bsf:v", "h264_metadata=colour_primaries=1:transfer_characteristics=1"
                          ":matrix_coefficients=1",
                "-movflags", "+faststart", str(out))
        self.assertEqual(self.failures(out), ["尺"])

    def test_partly_copied_file(self):
        cut = self.dir / "cut.mp4"
        data = self.srgb.read_bytes()
        cut.write_bytes(data[: len(data) * 3 // 4])
        self.assertLessEqual({"映像の欠け", "音声の欠け"}, set(self.failures(cut)))

    def test_quicktime_container(self):
        mov = self.dir / "rec.mov"
        self.ff("-i", str(self.srgb), "-c", "copy", str(mov))
        self.assertIn("コンテナ", self.failures(mov))

    def test_exit_codes(self):
        script = ROOT / "ops" / "recorded-loop" / "check_recording.py"
        for args, code in (([str(self.srgb)], 1), ([str(self.dir / "none.mp4")], 2), ([], 2)):
            with self.subTest(args=args):
                res = subprocess.run([sys.executable, str(script), *args], capture_output=True)
                self.assertEqual(res.returncode, code)
        with mock.patch.object(ck, "check", return_value=[("a", "b", "c", True)]), \
                mock.patch("builtins.print"):
            self.assertEqual(ck.main(["x", "rec.mp4"]), 0)


if __name__ == "__main__":
    unittest.main()
