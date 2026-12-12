"""Due-window and alert policy for visual rotation.

The 2026-12-12 morning run was 7 minutes short of a strict 7 days and skipped
a cycle. Grace of 1 hour must treat that run as due. A skip that is still
inside the slip window notifies; an ordinary early day does not.
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops" / "visual-rotation"))

import rotate_visuals as rv  # noqa: E402

DEC12_LAST = datetime.fromisoformat("2026-12-04T20:46:27.933960+00:00").timestamp()
DEC12_NOW = datetime.fromisoformat("2026-12-12T05:39:34+09:00").timestamp()


class DueTests(unittest.TestCase):
    def test_shipped_grace_is_one_hour(self):
        cfg = json.loads((ROOT / "ops/visual-rotation/config.json").read_text())
        self.assertEqual(cfg["interval_grace_hours"], 1)
        self.assertEqual(rv.grace_hours_of(cfg), 1.0)
        self.assertEqual(rv.grace_hours_of({}), 1.0)

    def test_dec12_seven_minute_shortfall_runs(self):
        self.assertFalse(rv.rotation_due(DEC12_LAST, 7, DEC12_NOW, grace_hours=0))
        self.assertTrue(rv.rotation_due(DEC12_LAST, 7, DEC12_NOW, grace_hours=1))
        self.assertFalse(rv.skip_should_notify(DEC12_LAST, 7, DEC12_NOW, grace_hours=1))

    def test_grace_boundary_and_quiet_early_day(self):
        now = 1_000_000.0
        interval = 7 * 86400
        on_grace = now - (interval - 3600)
        just_early = now - (interval - 3601)
        two_hours = now - (interval - 2 * 3600)
        day_before = now - (interval - 23 * 3600)
        self.assertTrue(rv.rotation_due(on_grace, 7, now, 1))
        self.assertFalse(rv.rotation_due(just_early, 7, now, 1))
        self.assertTrue(rv.skip_should_notify(just_early, 7, now, 1))
        self.assertTrue(rv.skip_should_notify(two_hours, 7, now, 1))
        self.assertFalse(rv.rotation_due(day_before, 7, now, 1))
        self.assertFalse(rv.skip_should_notify(day_before, 7, now, 1))

    def test_never_run_is_due_and_not_a_skip(self):
        now = 1_000_000.0
        self.assertTrue(rv.rotation_due(0, 7, now, 1))
        self.assertFalse(rv.skip_should_notify(0, 7, now, 1))


class NotifyTests(unittest.TestCase):
    def test_undelivered_does_not_post(self):
        def opener(*_a, **_k):
            raise AssertionError("posted")

        self.assertFalse(rv.notify_discord("見送り", deliver=False, urlopen=opener))

    def test_missing_webhook_does_not_post(self):
        def opener(*_a, **_k):
            raise AssertionError("posted")

        with mock.patch.object(rv, "load_discord_webhook", return_value=""):
            self.assertFalse(rv.notify_discord("失敗", deliver=True, urlopen=opener))

    def test_post_body_has_the_message_and_not_the_webhook(self):
        class Resp:
            def read(self):
                return b"ok"

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        seen = {}

        def opener(req, timeout=10):
            seen["url"] = req.full_url
            seen["body"] = json.loads(req.data.decode())
            seen["timeout"] = timeout
            return Resp()

        secret = "https://discord.example/api/webhooks/123/secret-token"
        with mock.patch.object(rv, "load_discord_webhook", return_value=secret):
            ok = rv.notify_discord('visual say "hi"', deliver=True, urlopen=opener)
        self.assertTrue(ok)
        self.assertEqual(seen["url"], secret)
        self.assertEqual(seen["body"], {"content": 'visual say "hi"'})
        self.assertNotIn("secret-token", seen["body"]["content"])

    def test_failure_message_is_truncated(self):
        msg = rv.failure_message("ch1", RuntimeError("x" * 500))
        self.assertLessEqual(len(msg), 400)
        self.assertIn("入れ替えに失敗しました", msg)
        self.assertTrue(msg.endswith("…"))


class ChannelTests(unittest.TestCase):
    def _cfg(self, video: Path) -> tuple[dict, dict]:
        cfg = {"interval_days": 7, "interval_grace_hours": 1, "max_rotation_clips": 6}
        ccfg = {"video_dir": str(video), "prompts": ["a still"]}
        return cfg, ccfg

    def test_near_skip_notifies_only_outside_fill_to_max(self):
        now = 2_000_000.0
        last = now - (7 * 86400 - 2 * 3600)
        notes = []

        def capture(msg, **kwargs):
            notes.append((msg, kwargs))
            return False

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "video"
            video.mkdir()
            for i in range(6):
                (video / f"clip{i}.mp4").write_bytes(b"")
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "ch1.json").write_text(json.dumps({"last_success_ts": last}))
            cfg, ccfg = self._cfg(video)
            with (
                mock.patch.object(rv, "STATE_DIR", state_dir),
                mock.patch.object(rv, "notify_discord", side_effect=capture),
                mock.patch.object(rv.time, "time", return_value=now),
            ):
                rv.run_channel(cfg, "ch1", ccfg, False, False, False, alert_skips=True)
                self.assertEqual(len(notes), 1)
                self.assertIn("見送り", notes[0][0])
                self.assertIn("ch1", notes[0][0])
                self.assertTrue(notes[0][1]["deliver"])
                notes.clear()
                rv.run_channel(cfg, "ch1", ccfg, False, False, True, alert_skips=False)
                self.assertEqual(notes, [])

    def test_due_dry_run_does_not_notify_or_write_report(self):
        now = 2_000_000.0
        last = now - 7 * 86400
        notes = []
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "video"
            video.mkdir()
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "ch1.json").write_text(json.dumps({"last_success_ts": last}))
            cfg, ccfg = self._cfg(video)
            with (
                mock.patch.object(rv, "STATE_DIR", state_dir),
                mock.patch.object(rv, "notify_discord", side_effect=lambda *a, **k: notes.append(1)),
                mock.patch.object(rv.time, "time", return_value=now),
            ):
                rv.run_channel(cfg, "ch1", ccfg, False, True, False, alert_skips=True)
            self.assertEqual(notes, [])
            self.assertFalse((state_dir / rv.REPORT_NAME).exists())

    def test_weekly_line_is_one_success_line(self):
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            shared = state_dir / "out" / "visual-weekly-report.txt"
            with (
                mock.patch.object(rv, "STATE_DIR", state_dir),
                mock.patch.object(rv, "SHARED_REPORT_PATH", shared),
            ):
                rv.record_rotation("ch1", "rot_ch1_x.mp4", "2026-12-12T00:00:00+00:00")
                line = rv.format_weekly_visual_line(rv.load_json(rv.report_path(), {}))
            self.assertEqual(shared.read_text(encoding="utf-8"), line + "\n")
            self.assertEqual(shared.stat().st_mode & 0o777, 0o644)
        self.assertEqual(line, "visual ch1 2026-12-12T00:00:00+00:00 rot_ch1_x.mp4; ch2 none")
        self.assertEqual(line.count("\n"), 0)

    def test_weekly_batch_prompt_reads_shared_file(self):
        text = (ROOT / "ops/automation/prompts/weekly-batch.md").read_text()
        self.assertIn("/var/tmp/aoi-broadcasting/visual-weekly-report.txt", text)
        self.assertNotIn("ops/visual-rotation/state/", text)

    def test_weekly_line_falls_back_to_channel_state(self):
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            (state_dir / "ch2.json").write_text(
                json.dumps({"last_success_ts": DEC12_LAST, "last_clip": "rot_ch2_old.mp4"})
            )
            with mock.patch.object(rv, "STATE_DIR", state_dir):
                line = rv.format_weekly_visual_line(rv.load_weekly_report())
        self.assertIn("ch1 none", line)
        self.assertIn("rot_ch2_old.mp4", line)


if __name__ == "__main__":
    unittest.main()
