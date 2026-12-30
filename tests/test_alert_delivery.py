"""見張り3つの通知が、偽の受け口まで届くかを確かめる。Discord にも本物の docker にも触らない。"""

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

OPS = Path(__file__).resolve().parents[1] / "ops"

# run-with-alert.sh の代わり: 渡されたコマンドの出力を偽の受け口へ送る。受け口は Discord と同じく空文を断る
RUNNER = """#!{python}
import json, subprocess, sys, urllib.request
out = subprocess.run(sys.argv[2:], capture_output=True, check=True).stdout.decode("utf-8").strip()
body = json.dumps({{"job": sys.argv[1], "content": out}}).encode()
urllib.request.urlopen(urllib.request.Request("{url}", data=body), timeout=5).read()
"""
DOCKER = """#!{python}
import json, os, sys
from pathlib import Path
state = Path({state!r})
args = sys.argv[1:]
with open(state / "calls", "a") as f:
    f.write(" ".join(args) + "\\n")
if args[:2] == ["compose", "up"] and (state / "up-fails").exists():
    sys.exit("fake failure")
if args[0] == "inspect":
    if "Health.Log" in args[2]:
        # 3 バイト文字の途中で head -c 200 が切る長さにする
        print('probe "failed" ' + "あ" * 200)
    elif "Health" in args[2]:
        print("unhealthy")
    else:
        print("running")
"""


class Receiver(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ok = bool(body["content"])
        if ok:
            self.server.received.append(body)
        self.send_response(204 if ok else 400)
        self.end_headers()

    def log_message(self, *_):
        pass


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
class AlertDeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.live = self.home / "services/aoi-broadcasting"
        (self.live / "ops").mkdir(parents=True)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Receiver)
        self.server.received = []
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.script("docker", DOCKER.format(python=sys.executable, state=str(self.home)))
        self.script("alert", RUNNER.format(python=sys.executable, url=f"http://127.0.0.1:{self.server.server_port}/"))
        self.script("timeout", '#!/bin/sh\nshift\nexec "$@"\n')
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}", "LC_ALL": "en_US.UTF-8",
                    "ALERT_RUNNER": str(self.bin / "alert"), "LIVE_ROOT": str(self.live),
                    "AOI_DRIFT_STATE_DIR": str(self.home / "state")}

    def script(self, name, text):
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def run_ops(self, name, until="", then=""):
        # クールダウンの記録は /tmp 固定なので、試験用の場所に移す
        source = (OPS / name).read_text().replace("/tmp/.aoi-events", f"{self.home}/.aoi-events")
        if until:
            self.assertIn(until, source)
            source = source.split(until)[0] + then
        path = self.home / "script.sh"
        path.write_text(source)
        return subprocess.run(["bash", str(path)], env=self.env, capture_output=True, text=True,
                              errors="replace", timeout=60)

    def contents(self):
        return [x["content"] for x in self.server.received]

    def rebuilt(self):
        calls = (self.home / "calls").read_text().splitlines()
        return [c for c in calls if c.startswith("compose up")]

    def test_healthcheck_restart(self):
        self.run_ops("healthcheck-restart.sh")
        self.assertEqual(len(self.contents()), 2)
        for ch, text in zip(("ch1", "ch2"), self.contents()):
            self.assertIn(f"**NICTIA Radio {ch}**: Docker healthcheck unhealthy", text)
            self.assertIn('probe "failed" あ', text)
            self.assertIn(f"up -d {ch}", text)
            self.assertNotIn("\ufffd", text)
        self.assertEqual(self.rebuilt(), ["compose up -d ch1", "compose up -d ch2"])

    def test_healthcheck_notices_are_limited_but_recovery_is_not(self):
        self.run_ops("healthcheck-restart.sh")
        self.run_ops("healthcheck-restart.sh")
        self.assertEqual(len(self.contents()), 2)  # 間隔の中では送らない
        self.env["NOTIFY_INTERVAL_SECS"] = "0"
        for _ in range(8):
            res = self.run_ops("healthcheck-restart.sh")
        for ch in ("ch1", "ch2"):
            texts = [t for t in self.contents() if f"Radio {ch}" in t]
            self.assertEqual(len(texts), 6)
            self.assertEqual(["🔕" in t for t in texts], [False] * 5 + [True])
        self.assertIn("間隔・上限のため送らない", res.stdout)
        self.assertEqual(len(self.rebuilt()), 20)
        # 24時間たてば、また送る
        for ch in ("ch1", "ch2"):
            (self.live / f"ops/.healthcheck-notified-{ch}").write_text("1000 6 1000\n")
        self.run_ops("healthcheck-restart.sh")
        self.assertEqual(len(self.contents()), 14)

    def test_healthcheck_broken_record_still_notifies(self):
        for text in ("", "x y z\n", "1\n"):
            for ch in ("ch1", "ch2"):
                (self.live / f"ops/.healthcheck-notified-{ch}").write_text(text)
            before = len(self.contents())
            self.run_ops("healthcheck-restart.sh")
            self.assertEqual(len(self.contents()) - before, 2, repr(text))

    def test_failed_recreate_is_reported(self):
        (self.home / "up-fails").write_text("")
        self.run_ops("healthcheck-restart.sh")
        failed = [t for t in self.contents() if "再作成に失敗しました" in t]
        self.assertEqual([("ch1" in t, "ch2" in t) for t in failed], [(True, False), (False, True)])
        self.run_ops("healthcheck-restart.sh")
        self.assertEqual(len(self.contents()), 4)

    def test_container_events_handler(self):
        # イベントの読み取りは通さず、異常を見つけた後の処理だけを動かす。
        # 読み取り側は "health_status: unhealthy" を空白で区切るため、今は do_restart まで届かない
        self.run_ops("container-events-handler.sh", until='log "=== container-events-handler started',
                     then='do_restart ch1 "Docker healthcheck \\"unhealthy\\""\n')
        self.assertEqual(self.contents(), [
            '♻️ **NICTIA Radio ch1**: Docker healthcheck "unhealthy" を検知 → コンテナ再作成完了'])

    def test_live_drift_check(self):
        subprocess.run(["git", "init", "-q", str(self.live)], check=True)
        long_name = "x" * 200
        (self.live / long_name).write_text("x")
        for _ in range(2):
            self.run_ops("automation/live_drift_check.sh")
        self.assertEqual(len(self.contents()), 1)  # 同じ内容は1回だけ
        self.assertIn("git 外の変更が 1 件", self.contents()[0])
        self.assertTrue(self.contents()[0].endswith("```"))
        (self.live / long_name).unlink()
        self.run_ops("automation/live_drift_check.sh")
        self.assertEqual(len(self.contents()), 2)
        self.assertIn("同じ状態に戻りました", self.contents()[1])

    def test_missing_runner_does_not_stop_recovery(self):
        self.env["ALERT_RUNNER"] = str(self.home / "missing")
        res = self.run_ops("healthcheck-restart.sh")
        self.assertIn("通知の送信処理がありません", res.stdout)
        self.assertEqual(self.contents(), [])
        self.assertEqual(self.rebuilt(), ["compose up -d ch1", "compose up -d ch2"])


if __name__ == "__main__":
    unittest.main()
