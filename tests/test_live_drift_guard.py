"""Guards against the live checkout drifting from main (2026-11/12 incident)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRIFT = ROOT / "ops" / "automation" / "live_drift_check.sh"
INSTALL = ROOT / "ops" / "automation" / "install_automation.sh"


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
class LiveDriftCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.repo = base / "live"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        (self.repo / ".gitignore").write_text("*.log\n")
        (self.repo / "main.py").write_text("print('hi')\n")
        _git(self.repo, "add", ".")
        _git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "commit", "-q", "-m", "init")
        self.env = {
            **os.environ,
            "LIVE_ROOT": str(self.repo),
            "AOI_DRIFT_STATE_DIR": str(base / "state"),
            "AOI_NOTIFY_ENV_FILE": str(base / "missing.env"),
        }

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *args):
        return subprocess.run(["bash", str(DRIFT), *args], env=self.env,
                              capture_output=True, text=True)

    def test_clean_tree(self):
        res = self._run("--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("clean", res.stdout)
        self.assertNotIn("notify", res.stdout)

    def test_ignored_runtime_files_stay_clean(self):
        (self.repo / "run.log").write_text("x")
        self.assertIn("clean", self._run("--dry-run").stdout)

    def test_modified_and_untracked_files_alert(self):
        (self.repo / "main.py").write_text("print('edited')\n")
        (self.repo / "extra.py").write_text("x")
        res = self._run("--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("dirty (2 entries", res.stdout)
        self.assertIn("DRY notify", res.stdout)
        self.assertIn("extra.py", res.stdout)

    def test_failed_delivery_is_retried_next_run(self):
        env_file = Path(self._tmp.name) / "notify.env"
        env_file.write_text("DISCORD_WEBHOOK_URL=http://127.0.0.1:9/unreachable\n")
        self.env["AOI_NOTIFY_ENV_FILE"] = str(env_file)
        (self.repo / "extra.py").write_text("x")
        for _ in range(2):
            res = self._run()
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("notify failed", res.stdout)
        self.assertFalse((Path(self.env["AOI_DRIFT_STATE_DIR"]) / "last").exists())

    def test_large_dirty_set_still_notifies(self):
        for i in range(1500):
            (self.repo / f"untracked_file_with_a_long_name_{i:05d}.txt").write_text("x")
        res = self._run("--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("dirty (1500 entries", res.stdout)
        self.assertIn("DRY notify", res.stdout)

    def test_same_dirty_set_notifies_once(self):
        (self.repo / "extra.py").write_text("x")
        first = self._run()  # no webhook configured: logs only, records state
        self.assertIn("no DISCORD_WEBHOOK_URL", first.stdout)
        second = self._run()
        self.assertNotIn("no DISCORD_WEBHOOK_URL", second.stdout)
        (self.repo / "extra.py").unlink()
        back = self._run()
        self.assertIn("clean", back.stdout)
        self.assertIn("no DISCORD_WEBHOOK_URL", back.stdout)  # recovery message


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class InstallAutomationTests(unittest.TestCase):
    def test_refuses_to_copy_into_another_tree(self):
        with tempfile.TemporaryDirectory() as d:
            res = subprocess.run(
                ["bash", str(INSTALL), "--dry-run", "--live-root", d],
                capture_output=True, text=True,
            )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Run this script from inside the live checkout", res.stderr)

    def test_dry_run_in_place_lists_units(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "XDG_CONFIG_HOME": d}
            res = subprocess.run(
                ["bash", str(INSTALL), "--dry-run", "--live-root", str(ROOT)],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("aoi-live-drift-check.timer", res.stdout)
            self.assertIn("dry-run complete", res.stdout)
            self.assertFalse(any(Path(d).rglob("*")))

    def test_units_reference_tracked_scripts(self):
        units = ROOT / "ops" / "automation" / "systemd"
        for name in ("aoi-live-drift-check.service", "aoi-live-drift-check.timer"):
            self.assertTrue((units / name).is_file(), name)
        svc = (units / "aoi-live-drift-check.service").read_text()
        self.assertIn("ops/automation/live_drift_check.sh", svc)


if __name__ == "__main__":
    unittest.main()
