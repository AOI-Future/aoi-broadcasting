"""ops/recorded-loop/recreate_ch2.sh を、偽の systemctl / systemd-run / docker で動かして確かめる。"""

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIMER = "aoi-broadcasting-watchdog@ch2.timer"
NET = "aoi-ch2-watchdog-restore"

# timer の状態は $S/timer、予約は $S/net のファイルで表す。呼び出しは $S/calls に残す
SYSTEMCTL = r"""#!/bin/bash
echo "systemctl $*" >> "$S/calls"
[ "$1" = --user ] || exit 9
shift
case "$1 $2" in
  "is-enabled --quiet") [ ! -e "$S/disabled" ] ;;
  "is-active --quiet") [ -e "$S/timer" ] ;;
  "start aoi-broadcasting-watchdog@ch2.timer") cat .env.ch2 > "$S/env-at-start"; [ ! -e "$S/start-fails" ] && touch "$S/timer" ;;
  "stop aoi-broadcasting-watchdog@ch2.timer") [ ! -e "$S/stop-fails" ] && rm -f "$S/timer" ;;
  "stop aoi-ch2-watchdog-restore.timer") rm -f "$S/net" ;;
  "show -p")
    n=$(cat "$S/busy" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$S/busy"; echo activating; else echo inactive; fi ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
"""
SYSTEMD_RUN = r"""#!/bin/bash
echo "systemd-run $*" >> "$S/calls"
[ ! -e "$S/net-fails" ] && touch "$S/net"
"""
DOCKER = r"""#!/bin/bash
echo "docker $*" >> "$S/calls"
[ -e "$S/timer" ] && echo "timer was running" >> "$S/calls"
[ -e "$S/net" ] || echo "no safety net" >> "$S/calls"
touch "$S/recreating"
[ -e "$S/slow" ] && sleep 2
[ ! -e "$S/up-fails" ]
"""


class RecreateCh2Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.state = root / "state"
        self.state.mkdir()
        (self.state / "timer").touch()
        fake = root / "bin"
        fake.mkdir()
        for name, body in (("systemctl", SYSTEMCTL), ("systemd-run", SYSTEMD_RUN), ("docker", DOCKER),
                           ("sleep", '#!/bin/bash\n[ "$1" = 2 ] && [ -e "$S/slow" ] && exec /bin/sleep 2\nexit 0\n')):
            (fake / name).write_text(body)
            (fake / name).chmod(0o755)
        folder = root / "repo" / "ops" / "recorded-loop"
        folder.mkdir(parents=True)
        self.script = shutil.copy(ROOT / "ops" / "recorded-loop" / "recreate_ch2.sh", folder)
        self.repo = root / "repo"
        self.set_env("new")
        (self.repo / "backup").write_text("old")
        self.env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "S": str(self.state), "IDLE_TRIES": "3"}

    def run_script(self, *flags, args=()):
        for flag in flags:
            (self.state / flag).touch()
        return subprocess.run(["bash", self.script, *args], env=self.env, capture_output=True, text=True, timeout=30)

    def set_env(self, text):
        (self.repo / ".env.ch2").write_text(text)

    def env_now(self):
        return (self.repo / ".env.ch2").read_text()

    def calls(self):
        return (self.state / "calls").read_text().splitlines()

    def has(self, name):
        return (self.state / name).exists()

    def test_paused_only_while_recreating(self):
        res = self.run_script(args=["--no-build"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("docker compose up -d --no-deps --force-recreate --no-build ch2", self.calls())
        self.assertNotIn("timer was running", self.calls())
        self.assertNotIn("no safety net", self.calls())
        self.assertTrue(self.has("timer"))
        self.assertFalse(self.has("net"))

    def test_ch1_is_never_named(self):
        self.run_script()
        self.assertFalse([c for c in self.calls() if "ch1" in c])

    def test_restored_when_recreate_fails(self):
        self.assertEqual(self.run_script("up-fails").returncode, 1)
        self.assertTrue(self.has("timer"))
        self.assertFalse(self.has("net"))

    def test_waits_for_a_running_check(self):
        (self.state / "busy").write_text("2")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertTrue(self.has("recreating"))

    def test_gives_up_when_the_check_never_ends(self):
        (self.state / "busy").write_text("99")
        self.assertEqual(self.run_script().returncode, 2)
        self.assertFalse(self.has("recreating"))
        self.assertTrue(self.has("timer"))

    def test_nothing_is_touched_without_a_safety_net(self):
        self.assertEqual(self.run_script("net-fails").returncode, 2)
        self.assertTrue(self.has("timer"))
        self.assertFalse(self.has("recreating"))
        self.assertNotIn(f"systemctl --user stop {TIMER}", self.calls())

    def test_not_started_when_the_watcher_cannot_be_paused(self):
        for flag in ("disabled", "stop-fails"):
            with self.subTest(flag):
                self.assertEqual(self.run_script(flag).returncode, 2)
                self.assertFalse(self.has("recreating"))
                (self.state / flag).unlink()

    def test_failed_restore_is_reported_and_keeps_the_net(self):
        res = self.run_script("start-fails")
        self.assertEqual(res.returncode, 1)
        self.assertIn(f"systemctl --user start {TIMER}", res.stderr)
        self.assertTrue(self.has("net"))

    def interrupt(self, sig):
        (self.state / "slow").touch()
        proc = subprocess.Popen(["bash", self.script], env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while not self.has("recreating") and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(self.has("timer"))
        proc.send_signal(sig)
        return proc.wait(timeout=15)

    def test_restored_when_interrupted(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig):
                (self.state / "recreating").unlink(missing_ok=True)
                self.assertEqual(self.interrupt(sig), 1)
                self.assertTrue(self.has("timer"))
                self.assertFalse(self.has("net"))

    def test_net_is_left_when_killed(self):
        self.interrupt(signal.SIGKILL)
        self.assertFalse(self.has("timer"))
        self.assertTrue(self.has("net"))
        net = next(c for c in self.calls() if c.startswith("systemd-run"))
        self.assertIn(f"--unit={NET}", net)
        self.assertTrue(net.endswith(f"systemctl --user start {TIMER}"), net)

    def without_proof(self, text):
        """2本目が流れている今と同じ形。証は無く、証を見る道具を呼べばすぐ失敗する。"""
        self.set_env(text)
        self.assertFalse(list(self.repo.rglob("*.gate.json")))
        python = self.state.parent / "bin" / "python3"
        python.write_text('#!/bin/bash\necho "python3 $*" >> "$S/calls"\nexit 1\n')
        python.chmod(0o755)

    def test_the_video_on_air_without_a_proof_can_be_recreated(self):
        now = "RECORDED_LOOP_FILE=livecode-90min-vol2-ch2-loop.mp4\nRECORDED_LOOP_PLAYS=112\n"
        self.without_proof(now)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertTrue(self.has("recreating"))
        self.assertTrue(self.has("timer"))
        self.assertEqual(self.env_now(), now)
        self.assertFalse([c for c in self.calls() if c.startswith("python3")])

    def test_going_back_in_the_readme_needs_no_proof(self):
        """README「戻す」のコマンドをそのまま動かす。"""
        text = (ROOT / "ops" / "recorded-loop" / "README.md").read_text(encoding="utf-8")
        steps = text.split("\n### 戻す\n")[1].split("```bash\n")[1].split("```")[0]
        sed = shutil.which("gsed") or shutil.which("sed")
        if subprocess.run([sed, "--version"], capture_output=True).returncode:
            self.skipTest("GNU sed が無い")
        (self.state.parent / "bin" / "sed").symlink_to(sed)
        home = self.state.parent / "home"
        (home / "services").mkdir(parents=True)
        (home / "services" / "aoi-broadcasting").symlink_to(self.repo)
        self.without_proof("X=1\nRECORDED_LOOP_FILE=livecode-90min-vol2-ch2-loop.mp4\nRECORDED_LOOP_PLAYS=112\n")
        res = subprocess.run(["bash", "-c", steps], env={**self.env, "HOME": str(home)}, capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(self.has("recreating"))
        self.assertTrue(self.has("timer"))
        self.assertEqual(self.env_now(), "X=1\nRECORDED_LOOP_FILE=livecode-90min-v3-ch2.mp4\n")
        self.assertFalse([c for c in self.calls() if c.startswith("python3")])


class RestoreEnvTests(RecreateCh2Tests):
    """上の試験はそのまま、RESTORE_ENV を付けても通る。"""

    def setUp(self):
        super().setUp()
        self.env["RESTORE_ENV"] = "backup"

    def test_new_settings_stay_once_the_container_is_touched(self):
        for flag, code in ((None, 0), ("up-fails", 1)):
            with self.subTest(flag):
                self.assertEqual(self.run_script(*filter(None, [flag])).returncode, code)
                self.assertEqual(self.env_now(), "new")

    def test_settings_come_back_when_not_started(self):
        for flag in ("disabled", "net-fails", "stop-fails"):
            with self.subTest(flag):
                self.set_env("new")
                self.assertEqual(self.run_script(flag).returncode, 2)
                self.assertEqual(self.env_now(), "old")
                (self.state / flag).unlink()

    def test_settings_come_back_before_the_watcher_when_interrupted_while_waiting(self):
        (self.state / "busy").write_text("99")
        (self.state / "slow").touch()
        proc = subprocess.Popen(["bash", self.script], env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while not (self.has("calls") and any("show" in c for c in self.calls())) and time.time() < deadline:
            time.sleep(0.02)
        proc.send_signal(signal.SIGHUP)
        self.assertEqual(proc.wait(timeout=15), 2)
        self.assertFalse(self.has("recreating"))
        self.assertTrue(self.has("timer"))
        self.assertEqual(self.env_now(), "old")
        self.assertEqual(self.env_at_start(), "old")

    def env_at_start(self):
        return (self.state / "env-at-start").read_text()

    def test_not_started_without_a_usable_backup(self):
        (self.repo / "empty").touch()
        for name in ("nothing", "empty"):
            with self.subTest(name):
                self.env["RESTORE_ENV"] = name
                self.assertEqual(self.run_script().returncode, 2)
                self.assertFalse(self.has("calls"))
                self.assertEqual(self.env_now(), "new")

    def test_warns_when_the_proof_was_not_checked(self):
        for text, checked, warned in (("RECORDED_LOOP_FILE=a.mp4\nSTREAM_KEY=secret\n", None, True),
                                      ("RECORDED_LOOP_FILE=a.mp4\n", "1", False), ("RECORDED_LOOP_FILE=\n", None, False), ("X=1\n", None, False)):
            with self.subTest(text=text, checked=checked):
                self.set_env(text)
                self.env.pop("PROOF_CHECKED", None)
                if checked:
                    self.env["PROOF_CHECKED"] = checked
                res = self.run_script()
                self.assertEqual(res.returncode, 0)
                self.assertEqual("警告" in res.stderr, warned)
                self.assertNotIn("secret", res.stdout + res.stderr)

    def test_settings_survive_a_failed_copy(self):
        cp = self.state.parent / "bin" / "cp"
        cp.write_text('#!/bin/bash\n: > "${@: -1}"\nexit 1\n')
        cp.chmod(0o755)
        res = self.run_script("net-fails")
        self.assertEqual(res.returncode, 1)
        self.assertIn("手で戻す", res.stderr)
        self.assertEqual(self.env_now(), "new")
        self.assertFalse((self.repo / ".env.ch2.restoring").exists())

    def test_watcher_comes_back_when_the_output_is_closed(self):
        (self.state / "busy").write_text("99")
        (self.state / "slow").touch()
        proc = subprocess.Popen(["bash", self.script], env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        deadline = time.time() + 15
        while not (self.has("calls") and any("show" in c for c in self.calls())) and time.time() < deadline:
            time.sleep(0.02)
        proc.stdout.close()
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=15)
        self.assertTrue(self.has("timer"))
        self.assertFalse(self.has("net"))
        self.assertEqual(self.env_now(), "old")


if __name__ == "__main__":
    unittest.main()
