"""CH1 weekly top-up: Suno makes 7 minus the ace_ tracks ingested since last Monday."""
import datetime as dt
import importlib.util
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUTO = ROOT / "ops" / "automation"
SPEC = importlib.util.spec_from_file_location("ch1_topup", AUTO / "ch1_topup.py")
topup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(topup)


def _jst(*args):
    return dt.datetime(*args, tzinfo=topup.JST).timestamp()


def _today():
    return dt.datetime.now(topup.JST).strftime("%Y%m%d")


class WindowTests(unittest.TestCase):
    def test_window_starts_on_the_previous_monday_not_today(self):
        self.assertEqual(topup.window_start(_jst(2027, 1, 11, 10, 7)), _jst(2027, 1, 4, 10))

    def test_first_january_batch_counts_from_dec_28(self):
        self.assertEqual(topup.window_start(_jst(2027, 1, 4, 10, 12)), _jst(2026, 12, 28, 10))

    def test_late_run_in_the_same_week_keeps_the_window(self):
        self.assertEqual(topup.window_start(_jst(2027, 1, 13, 3, 0)), _jst(2027, 1, 4, 10))


class CountTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.now = time.time()

    def _add(self, name):
        path = self.dir / name
        path.write_bytes(b"x")
        return path

    def _count(self, since=-3600, until=3600):
        return topup.count_tracks(self.dir, "ace_", self.now + since, self.now + until)

    def test_counts_only_ace_audio_files(self):
        for name in ("a.wav", "b.FLAC", "c.mp3", "d.json"):
            self._add(f"ace_{_today()}_{name}")
        self._add(f"suno_{_today()}_e.wav")
        (self.dir / "video").mkdir()
        self.assertEqual(self._count(), 3)

    def test_old_mtime_does_not_hide_a_fresh_ingest(self):
        path = self._add(f"ace_{_today()}_a.wav")
        os.utime(path, (0, 0))  # deploy_tracks.py keeps the generator's mtime
        self.assertEqual(self._count(), 1)

    def test_window_is_half_open(self):
        path = self._add(f"ace_{_today()}_a.wav")
        ctime = path.stat().st_ctime
        self.assertEqual(topup.count_tracks(self.dir, "ace_", ctime, ctime + 1), 1)
        self.assertEqual(topup.count_tracks(self.dir, "ace_", ctime - 1, ctime), 0)

    def test_old_track_with_refreshed_ctime_is_not_counted(self):
        self._add("ace_20261212_old.wav")
        since = _jst(2026, 12, 14, 10)
        self.assertEqual(topup.count_tracks(self.dir, "ace_", since, self.now + 3600), 0)

    def test_target(self):
        self.assertEqual([topup.suno_target(n) for n in (None, 0, 3, 7, 9)], [7, 7, 4, 0, 0])

    def test_summary(self):
        self.assertEqual(topup.summary_line(3, 2),
                         "CH1 週次結果: ローカル 3曲・Suno 2曲・不足 2曲")
        self.assertEqual(topup.summary_line(None, 7),
                         "CH1 週次結果: ローカル 取得不可・Suno 7曲・不足 0曲")
        self.assertIn("不足 0曲", topup.summary_line(9, 0))


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class RunnerTests(unittest.TestCase):
    """run_claude_task.sh with a fake claude that ingests two Suno tracks."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.auto = base / "repo" / "ops" / "automation"
        (self.auto / "prompts").mkdir(parents=True)
        for name in ("run_claude_task.sh", "ch1_topup.py", "prompts/weekly-batch.md",
                     "prompts/reset-check.md"):
            shutil.copy(AUTO / name, self.auto / name)
        days = [dt.date.today() + dt.timedelta(days=n) for n in (0, 1)]
        (self.auto / "weekly-batch-dates.txt").write_text("".join(f"{d}\n" for d in days))
        self.music = base / "ch1"
        self.music.mkdir()
        self.prompt = base / "prompt.txt"
        claude = base / "home" / ".local" / "bin" / "claude"
        claude.parent.mkdir(parents=True)
        claude.write_text(
            '#!/bin/sh\nprintf %s "$2" > "$PROMPT_OUT"\n'
            'if [ -d "$AOI_CH1_MUSIC_DIR" ]; then for n in 1 2; do '
            ': > "$AOI_CH1_MUSIC_DIR/suno_$(date +%Y%m%d)_$n.wav"; done; fi\n'
            'exit "${FAKE_RC:-0}"\n')
        claude.chmod(0o755)
        self.env = {**os.environ, "HOME": str(base / "home"), "PROMPT_OUT": str(self.prompt),
                    "AOI_CH1_MUSIC_DIR": str(self.music)}

    def _run(self, *args, **env):
        return subprocess.run(["bash", str(self.auto / "run_claude_task.sh"), *args],
                              env={**self.env, **env}, capture_output=True, text=True)

    def _ace(self, count):
        for n in range(count):
            (self.music / f"ace_{_today()}_{n}.wav").write_bytes(b"x")
        # The runner's start time has one-second resolution; ingest strictly before it.
        time.sleep(1.1)

    def _log(self):
        return "".join(p.read_text() for p in (self.auto / "logs").glob("weekly-batch-*.log"))

    def test_prompt_gets_the_remainder_and_log_gets_one_result_line(self):
        self._ace(3)
        res = self._run("weekly-batch")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("- Ch1: 4 曲\n- Ch2: 7 曲", self.prompt.read_text())
        self.assertEqual(self._log().count("CH1 週次結果: ローカル 3曲・Suno 2曲・不足 2曲"), 1)

    def test_enough_local_tracks_means_no_suno_on_ch1(self):
        self._ace(8)
        self._run("weekly-batch")
        self.assertIn("- Ch1: 0 曲\n- Ch2: 7 曲", self.prompt.read_text())

    def test_unreadable_folder_falls_back_to_seven(self):
        res = self._run("weekly-batch", AOI_CH1_MUSIC_DIR=str(self.music / "missing"))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("- Ch1: 7 曲", self.prompt.read_text())
        self.assertIn("ローカル 取得不可", self._log())

    def test_broken_counter_falls_back_to_seven(self):
        (self.auto / "ch1_topup.py").write_text("raise SystemExit(1)\n")
        res = self._run("weekly-batch")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("- Ch1: 7 曲", self.prompt.read_text())
        self.assertIn("集計失敗", self._log())

    def test_failed_batch_keeps_its_exit_code_and_still_records(self):
        res = self._run("weekly-batch", FAKE_RC="3")
        self.assertEqual(res.returncode, 3)
        self.assertIn("CH1 週次結果", self._log())
        self.assertFalse(list((self.auto / "state").glob("*.done")))

    def test_dry_run_shows_the_count_without_running_claude(self):
        self._ace(1)
        self.assertIn("ch1: local=1 suno=6", self._run("weekly-batch", "--dry-run").stdout)
        self.assertFalse(self.prompt.exists())

    def test_reset_check_prompt_is_unchanged(self):
        self._run("reset-check")
        self.assertEqual(self.prompt.read_text(),
                         (AUTO / "prompts" / "reset-check.md").read_text().rstrip("\n"))


class DeploymentFilesTests(unittest.TestCase):
    def test_january_mondays_are_listed(self):
        dates = (AUTO / "weekly-batch-dates.txt").read_text().splitlines()
        for day in ("2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25"):
            self.assertIn(day, dates)
            self.assertEqual(dt.date.fromisoformat(day).weekday(), 0)

    def test_installer_covers_every_unit_and_drop_in(self):
        src = AUTO / "systemd-orca"
        installer = (src / "install-root.sh").read_text()
        for path in src.rglob("*"):
            if path.is_file() and path.name != "install-root.sh":
                self.assertIn(str(path.relative_to(src)), installer)


if __name__ == "__main__":
    unittest.main()
