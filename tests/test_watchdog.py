"""ops/watchdog.sh を、偽の docker / yt-dlp / curl で丸ごと動かして確かめる。"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

OPS = Path(__file__).resolve().parents[1] / "ops"
sys.path.insert(0, str(OPS))

from yt_bound_broadcast import bound_ids  # noqa: E402
from yt_watch_page import classify  # noqa: E402

OWN = "OWNFRAME001"
NEW = "NEWFRAME002"
CH3 = "AMBIENT0003"
CHANNEL_ID = "UCtestchannel"

# 過去の監視ログに残っていた失敗（ID は置き換え済み）
LOGGED_FAILURES = {
    "12/10 通信エラー": "ERROR: [youtube] {id}: Unable to download API page: [Errno -3] Temporary failure in name resolution",
    "12/12・12/22 形式なし": "ERROR: [youtube] {id}: No video formats found!; please report this issue on GitHub",
    "12/14〜12/19 bot 確認": "ERROR: [youtube] {id}: Sign in to confirm you’re not a bot. Use --cookies-from-browser",
}
ENDED = "ERROR: [youtube] {id}: This live stream recording is not available."


def page(video_id=OWN, *, live=True, channel=CHANNEL_ID, status="OK", reason=None, details=True, ended=True):
    broadcast = {"isLiveNow": live}
    if not live and ended:
        broadcast["endTimestamp"] = "2026-12-12T00:00:00+00:00"
    data = {"playabilityStatus": {"status": status, "reason": reason}}
    if details:
        data["videoDetails"] = {"videoId": video_id, "channelId": channel}
        data["microformat"] = {"playerMicroformatRenderer": {"liveBroadcastDetails": broadcast}}
    return f"<script>var ytInitialPlayerResponse = {json.dumps(data)};var x = {{}};</script>"


# 終了済みの枠の実ページ（2026-12-22 に取得した形）。status は OK ではなく UNPLAYABLE になる
ENDED_PAGE = page(live=False, status="UNPLAYABLE", reason="This live stream recording is not available.")
BOT_PAGE = page(status="LOGIN_REQUIRED", reason="Sign in to confirm you’re not a bot", details=False)


class WatchPageTests(unittest.TestCase):
    def state(self, html, channel=CHANNEL_ID):
        return classify(html, OWN, channel)[0]

    def test_live(self):
        self.assertEqual(self.state(page()), "live")
        self.assertEqual(self.state(page(), channel=""), "live")

    def test_offline(self):
        self.assertEqual(self.state(page(live=False)), "offline")
        self.assertEqual(self.state(page(live=False, status="LIVE_STREAM_OFFLINE")), "offline")
        self.assertEqual(classify(ENDED_PAGE, OWN, CHANNEL_ID), ("offline", "ライブ終了"))
        self.assertEqual(
            self.state(page(status="ERROR", reason="This video is unavailable", details=False)), "offline")

    def test_unknown(self):
        for name, html in {
            "空": "",
            "壊れた JSON": "ytInitialPlayerResponse = {broken",
            "bot 確認": BOT_PAGE,
            "一時的な拒否": page(status="ERROR", reason="This content isn’t available, try again later", details=False),
            "別の動画": page(CH3),
            "別のチャンネル": page(channel="UCother"),
            "終了時刻が無い": page(live=False, ended=False),
            "再生できないが終了時刻が無い": page(live=False, ended=False, status="UNPLAYABLE"),
            "終了済みの別の動画": page(CH3, live=False, status="UNPLAYABLE"),
            "終了済みの別のチャンネル": page(channel="UCother", live=False, status="UNPLAYABLE"),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.state(html), "unknown")

    def test_only_frames_bound_to_own_stream(self):
        items = [
            {"id": OWN, "contentDetails": {"boundStreamId": "s1"}},
            {"id": CH3, "contentDetails": {"boundStreamId": "s3"}},
            {"id": "x"},
        ]
        self.assertEqual(bound_ids(items, "s1"), [OWN])


FAKES = {
    "docker": """
import os, sys
a = sys.argv[1:]
record("docker " + " ".join(a))
if a[0] == "inspect":
    print(state("container", "running"))
elif a[0] == "exec":
    print(state("rtmp", "port 1935"))
elif a[0] == "logs" and state("logs", "active") == "active":
    print("frame= 100 fps=30")
elif a[:2] == ["compose", "up"]:
    if state("up", "ok") == "ok":
        write("container", "running")
""",
    "yt-dlp": """
import json, sys
url = sys.argv[-1]
record("yt-dlp " + url)
if "kick.com" in url:
    text = state("kick", "")
    if text:
        print(text, file=sys.stderr); sys.exit(1)
    sys.exit(0)
if url.endswith("/live"):
    other = state("channel_live", "")
    if not other:
        sys.exit(1)
    print(json.dumps({"id": other, "live_status": "is_live"})); sys.exit(0)
if "-g" in sys.argv:
    hls = state("hls", "ok")
    if hls != "ok":
        print(hls, file=sys.stderr); sys.exit(1)
    print("https://example.invalid/hls"); sys.exit(0)
seq = state("ytdlp", "").split("|||")
text = seq[0]
if len(seq) > 1:
    write("ytdlp", "|||".join(seq[1:]))
if text.startswith("ERROR"):
    print(text, file=sys.stderr); sys.exit(1)
print(text)
""",
    "curl": """
import sys
url = sys.argv[-1]
record("curl " + url)
print(state("page_" + url.split("v=")[-1], ""))
""",
    "alert": """
import sys
record("alert " + sys.argv[-1].replace("\\n", " "))
""",
    "yt-python": """
import sys
name = sys.argv[1].rsplit("/", 1)[-1]
record(name)
text = state(name, "FAIL")
if text == "FAIL":
    sys.exit(1)
print(text)
""",
    "sleep": "",
}
PRELUDE = """#!{python}
from pathlib import Path
S = Path({state!r})
def state(name, default):
    f = S / name
    return f.read_text() if f.exists() else default
def write(name, text):
    (S / name).write_text(text)
def record(line):
    with open(S / "calls", "a") as f:
        f.write(line + "\\n")
"""


def ytdlp_json(live_status="is_live", video_id=OWN, channel=CHANNEL_ID):
    return json.dumps({"id": video_id, "channel_id": channel, "live_status": live_status})


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.app = self.home / "services/aoi-broadcasting"
        self.ops = self.app / "ops"
        self.state_dir = self.home / "state"
        self.bin = self.home / "bin"
        for d in (self.ops / "yt-venv/bin", self.app / "assets/ch1", self.state_dir, self.bin):
            d.mkdir(parents=True)
        prelude = PRELUDE.format(python=sys.executable, state=str(self.state_dir))
        for name, body in FAKES.items():
            self.script(self.bin / name, prelude + body)
        shutil.copy(self.bin / "yt-python", self.ops / "yt-venv/bin/python3")
        self.script(self.bin / "timeout", '#!/bin/sh\nshift\nexec "$@"\n')
        # macOS の sed / grep / bash 3.2 でも同じ試験を動かす
        self.script(self.bin / "sed", '#!/bin/sh\nif [ "$1" = -i ]; then shift; '
                    'exec /usr/bin/env -i PATH=/usr/bin:/bin perl -pi -e "$(printf %s "$1" | tr -d "\\n")" "$2"; fi\n'
                    'PATH=/usr/bin:/bin exec sed "$@"\n')
        self.script(self.bin / "grep", '#!/bin/sh\nPATH=/usr/bin:/bin\nif [ "$1" = -oP ]; then '
                    "exec sed -nE 's/.*frame= *([0-9]+).*/\\1/p'; fi\nexec grep \"$@\"\n")
        source = (OPS / "watchdog.sh").read_text().replace("${CHANNEL^^}", "CH1")
        self.script(self.ops / "watchdog.sh", source)
        shutil.copy(OPS / "yt_watch_page.py", self.ops)
        for name in ("yt_go_live.py", "yt_bound_broadcast.py"):
            (self.ops / name).write_text("")
        self.env = self.app / ".env.ch1"
        self.set_env()
        self.put(ytdlp=ytdlp_json(), **{f"page_{OWN}": page()})

    @staticmethod
    def script(path, text):
        path.write_text(text)
        path.chmod(0o755)

    def set_env(self, *extra):
        self.env.write_text("\n".join([
            f"YOUTUBE_WATCH_URL=https://youtube.com/live/{OWN}", f"YOUTUBE_CHANNEL_ID={CHANNEL_ID}", *extra, ""]))

    def put(self, **values):
        for name, text in values.items():
            (self.state_dir / name).write_text(text)

    def offline(self):
        self.put(ytdlp=ENDED.format(id=OWN), **{f"page_{OWN}": page(live=False)})

    def run_watchdog(self, times=1, clear_cooldown=True):
        for _ in range(times):
            if clear_cooldown:
                (self.ops / ".watchdog-cooldown-ch1").unlink(missing_ok=True)
            self.result = subprocess.run(
                ["bash", str(self.ops / "watchdog.sh"), "ch1"], text=True, capture_output=True, timeout=60,
                env={"HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}", "LC_ALL": "en_US.UTF-8",
                     "YT_DLP": str(self.bin / "yt-dlp"), "ALERT_RUNNER": str(self.bin / "alert")})
            self.assertEqual(self.result.stderr, "")
        return self.result.stdout

    def calls(self, prefix):
        path = self.state_dir / "calls"
        return [c for c in path.read_text().splitlines() if c.startswith(prefix)] if path.exists() else []

    def rebuilds(self):
        return len(self.calls("docker compose rm"))

    def cap(self):
        path = self.ops / ".watchdog-lv2-restarts-ch1"
        return path.read_text().split() if path.exists() else []

    # ── 誤判定を防ぐ ──

    def test_live(self):
        self.assertIn("live ✅", self.run_watchdog())
        self.assertEqual(self.calls("alert"), [])

    def test_logged_failures_do_not_rebuild_while_page_is_live(self):
        for name, text in LOGGED_FAILURES.items():
            with self.subTest(name):
                self.put(ytdlp=text.format(id=OWN))
                self.assertIn("live ✅", self.run_watchdog(4))
        self.assertEqual((self.rebuilds(), self.calls("alert"), self.calls("yt_go_live")), (0, [], []))

    def test_unknown_warns_after_three_and_never_rebuilds(self):
        self.put(ytdlp=LOGGED_FAILURES["12/14〜12/19 bot 確認"].format(id=OWN), **{f"page_{OWN}": BOT_PAGE})
        self.run_watchdog(2)
        self.assertEqual(self.calls("alert"), [])
        self.run_watchdog(10)
        self.assertEqual(self.rebuilds(), 0)
        self.assertEqual(len(self.calls("alert")), 1)
        self.assertIn("3回続けて確認できません", self.calls("alert")[0])

    def test_unknown_warns_even_without_rtmp(self):
        self.put(ytdlp="ERROR: x", rtmp="", **{f"page_{OWN}": ""})
        self.run_watchdog(3)
        self.assertEqual((self.rebuilds(), len(self.calls("alert"))), (0, 1))

    def test_disagreement_is_unknown(self):
        self.put(ytdlp=ENDED.format(id=OWN))
        self.run_watchdog(4)
        self.assertEqual((self.rebuilds(), len(self.calls("alert"))), (0, 1))

    def test_unknown_breaks_the_failure_streak(self):
        self.offline()
        self.run_watchdog(2)
        self.put(ytdlp="ERROR: x", **{f"page_{OWN}": ""})
        self.run_watchdog()
        self.offline()
        self.run_watchdog(2)
        self.assertEqual(self.rebuilds(), 0)

    # ── 本当の停止 ──

    def test_both_offline_rebuilds_on_third_and_counts_success(self):
        self.offline()
        self.put(**{"yt_go_live.py": f"WATCH_URL=https://youtube.com/live/{NEW}"})
        self.run_watchdog(2)
        self.assertEqual(self.rebuilds(), 0)
        self.run_watchdog()
        self.assertEqual((self.rebuilds(), len(self.calls("yt_go_live"))), (1, 1))
        self.assertEqual(self.cap()[1], "1")

    def test_ended_frame_with_unplayable_page_is_renewed(self):
        self.put(ytdlp=ENDED.format(id=OWN), **{
            f"page_{OWN}": ENDED_PAGE, "yt_go_live.py": f"WATCH_URL=https://youtube.com/live/{NEW}"})
        self.run_watchdog(3)
        self.assertEqual((self.rebuilds(), len(self.calls("yt_go_live"))), (1, 1))

    def test_ghost_broadcast_counts_as_offline_only_with_page(self):
        self.put(hls="ERROR: This live event will begin in a few moments.")
        self.run_watchdog(3)
        self.assertEqual(self.rebuilds(), 0)
        self.put(**{f"page_{OWN}": page(live=False)})
        self.run_watchdog(3)
        self.assertEqual(self.rebuilds(), 1)

    def test_daily_cap(self):
        self.offline()
        self.put(**{"yt_go_live.py": f"WATCH_URL=https://youtube.com/live/{NEW}"})
        self.run_watchdog(30)
        self.assertEqual((self.rebuilds(), self.cap()[1]), (6, "6"))
        self.assertEqual(len([c for c in self.calls("alert") if "上限6回/日に到達済み" in c]), 1)

    def test_existing_cap_file_is_respected_until_it_expires(self):
        self.offline()
        cap = self.ops / ".watchdog-lv2-restarts-ch1"
        text = f"{int(time.time()) - 80000}\n6\n"
        cap.write_text(text)
        self.run_watchdog(6)
        self.assertEqual((self.rebuilds(), cap.read_text()), (0, text))
        self.put(ytdlp=ytdlp_json(), logs="stale")
        self.run_watchdog(2)
        self.assertEqual((self.rebuilds(), cap.read_text()), (1, text))
        self.offline()
        self.put(logs="active")
        cap.write_text(f"{int(time.time()) - 86401}\n6\n")
        self.run_watchdog(3)
        self.assertEqual((self.rebuilds(), self.cap()[1]), (2, "1"))

    def test_capped_station_does_not_announce_restarts(self):
        self.offline()
        (self.ops / ".watchdog-lv2-restarts-ch1").write_text(f"{int(time.time()) - 3600}\n6\n")
        self.run_watchdog(12)
        alerts = self.calls("alert")
        self.assertEqual((self.rebuilds(), len(alerts)), (0, 1))
        self.assertIn("上限6回/日に到達済み", alerts[0])
        self.assertNotIn("再起動します", alerts[0])

    def test_first_failure_is_announced_below_cap(self):
        self.offline()
        cap = self.ops / ".watchdog-lv2-restarts-ch1"
        for age, count in ((3600, 5), (86401, 6)):
            with self.subTest(age=age, count=count):
                (self.state_dir / "calls").unlink(missing_ok=True)
                (self.ops / ".watchdog-fail-lv2-ch1").unlink(missing_ok=True)
                cap.write_text(f"{int(time.time()) - age}\n{count}\n")
                self.run_watchdog()
                self.assertIn("異常なら再起動します", self.calls("alert")[0])

    def test_rebuild_is_cancelled_if_frame_is_back(self):
        gone = ENDED.format(id=OWN)
        self.offline()
        self.put(ytdlp="|||".join([gone, gone, gone, ytdlp_json()]))
        out = self.run_watchdog(3)
        self.assertIn("作り直しを中止", out)
        self.assertEqual((self.rebuilds(), self.calls("yt_go_live"), self.cap()), (0, [], []))

    def test_failed_go_live_keeps_url_and_does_not_loop(self):
        self.offline()
        self.run_watchdog(3)
        self.assertEqual((self.rebuilds(), self.cap()[1]), (1, "1"))
        self.assertIn("配信再開を確認できません", self.calls("alert")[-1])
        self.run_watchdog(5)
        self.assertEqual(self.rebuilds(), 1)
        self.assertIn(OWN, self.env.read_text())

    def test_stopped_container_is_started(self):
        self.put(container="exited")
        self.run_watchdog()
        self.assertEqual(len(self.calls("docker compose up")), 1)
        self.assertIn("コンテナ停止を検知", self.calls("alert")[0])

    def test_start_failure_alert_is_not_repeated(self):
        self.put(container="exited", up="ng")
        self.run_watchdog(3)
        self.assertEqual((len(self.calls("docker compose up")), len(self.calls("alert"))), (3, 1))

    def test_hung_ffmpeg_rebuilds_container_but_keeps_live_or_unknown_frame(self):
        self.put(logs="stale")
        self.run_watchdog(2)
        self.assertEqual((self.rebuilds(), self.calls("yt_go_live")), (1, []))
        self.put(ytdlp="ERROR: x", **{f"page_{OWN}": ""})
        self.run_watchdog(2)
        self.assertEqual((self.rebuilds(), self.calls("yt_go_live"), self.cap()), (2, [], []))

    def test_hung_ffmpeg_renews_dead_frame(self):
        self.offline()
        self.put(logs="stale", **{"yt_go_live.py": f"WATCH_URL=https://youtube.com/live/{NEW}"})
        self.run_watchdog(2)
        self.assertEqual((self.rebuilds(), len(self.calls("yt_go_live"))), (1, 1))

    # ── API が自分の枠を配信中と返すとき ──

    def test_frame_active_on_api_is_not_ended(self):
        gone = page(status="ERROR", reason="This video is unavailable", details=False)
        for name, html in {"ライブ終了": ENDED_PAGE, "枠が無い": gone}.items():
            with self.subTest(name):
                (self.state_dir / "calls").unlink(missing_ok=True)
                (self.ops / ".watchdog-lv2-inconclusive-ch1").unlink(missing_ok=True)
                self.put(ytdlp=ENDED.format(id=OWN), logs="active", **{
                    f"page_{OWN}": html, "yt_bound_broadcast.py": f"BOUND_ID={OWN}"})
                self.run_watchdog(4)
                self.assertEqual((self.rebuilds(), self.calls("yt_go_live"), self.cap()), (0, [], []))
                self.assertIn("API では自分の枠が配信中", self.calls("alert")[-1])
                # ffmpeg が止まったときも、枠は残してコンテナだけ作り直す
                self.put(logs="stale")
                self.run_watchdog(2)
                self.assertEqual((self.rebuilds(), self.calls("yt_go_live")), (1, []))

    def test_ghost_frame_active_on_api_is_still_renewed(self):
        no_video = page(live=False, ended=False, status="LIVE_STREAM_OFFLINE")
        begin = "ERROR: This live event will begin in a few moments."
        for name, values in {
            "映像が来ていない": {"ytdlp": begin, f"page_{OWN}": no_video},
            "ゴースト配信": {"ytdlp": ytdlp_json(), "hls": begin, f"page_{OWN}": page(live=False)},
        }.items():
            with self.subTest(name):
                (self.state_dir / "calls").unlink(missing_ok=True)
                self.put(**values, **{"yt_bound_broadcast.py": f"BOUND_ID={OWN}",
                                      "yt_go_live.py": f"WATCH_URL=https://youtube.com/live/{NEW}"})
                self.run_watchdog(3)
                self.assertEqual((self.rebuilds(), len(self.calls("yt_go_live"))), (1, 1))

    def test_new_live_frame_wins_over_ended_frame_still_active_on_api(self):
        self.offline()
        self.put(**{"yt_bound_broadcast.py": f"BOUND_ID={OWN}\nBOUND_ID={NEW}", f"page_{NEW}": page(NEW)})
        self.run_watchdog()
        self.assertIn(f"YOUTUBE_WATCH_URL=https://youtube.com/live/{NEW}\n", self.env.read_text())

    # ── 監視先の取り違え ──

    def test_other_broadcast_on_channel_is_never_adopted(self):
        self.offline()
        self.put(channel_live=CH3, **{f"page_{CH3}": page(CH3)})
        self.run_watchdog(4)
        self.assertEqual(self.rebuilds(), 0)
        self.assertIn(OWN, self.env.read_text())
        self.assertIn(CH3, self.calls("alert")[-1])

    def test_ytdlp_returning_another_video_is_not_live(self):
        self.put(ytdlp=ytdlp_json(video_id=CH3), **{f"page_{OWN}": ""})
        self.assertIn("unknown", self.run_watchdog())

    def test_new_frame_on_own_stream_key_is_adopted(self):
        self.offline()
        self.put(channel_live=CH3, **{"yt_bound_broadcast.py": f"BOUND_ID={NEW}", f"page_{NEW}": page(NEW)})
        self.run_watchdog()
        self.assertIn(f"YOUTUBE_WATCH_URL=https://youtube.com/live/{NEW}\n", self.env.read_text())
        self.assertIn(f"YOUTUBE_CHANNEL_ID={CHANNEL_ID}\n", self.env.read_text())
        self.assertEqual(self.rebuilds(), 0)

    def test_hung_ffmpeg_does_not_end_new_frame_when_url_is_stale(self):
        self.offline()
        self.put(logs="stale", **{"yt_bound_broadcast.py": f"BOUND_ID={NEW}", f"page_{NEW}": page(NEW)})
        self.run_watchdog(2)
        self.assertEqual((self.rebuilds(), self.calls("yt_go_live")), (1, []))

    # ── Kick ──

    def test_kick_errors_do_not_rebuild(self):
        self.set_env("KICK_CHANNEL_URL=https://kick.com/x")
        self.put(kick="ERROR: HTTP Error 403: Forbidden")
        self.run_watchdog(4)
        self.assertEqual(self.rebuilds(), 0)

    def test_kick_only_unknown_warning_is_about_kick(self):
        self.set_env("KICK_CHANNEL_URL=https://kick.com/x")
        self.put(kick="ERROR: HTTP Error 403: Forbidden")
        self.run_watchdog(3)
        alert, = self.calls("alert")
        self.assertIn("Kick の配信状態を3回続けて確認できません", alert)
        self.assertIn("YouTube は配信中", alert)
        self.assertNotIn("YOUTUBE_WATCH_URL", alert)

    def test_unknown_youtube_and_kick_keeps_youtube_advice(self):
        self.set_env("KICK_CHANNEL_URL=https://kick.com/x")
        self.put(kick="ERROR: HTTP Error 403: Forbidden", ytdlp="ERROR: x", **{f"page_{OWN}": ""})
        self.run_watchdog(3)
        self.assertIn("YOUTUBE_WATCH_URL", self.calls("alert")[0])

    def test_kick_down_keeps_youtube_frame(self):
        self.set_env("KICK_CHANNEL_URL=https://kick.com/x")
        self.put(kick="ERROR: The channel is not currently live")
        self.run_watchdog(3)
        self.assertEqual((self.rebuilds(), self.calls("yt_go_live"), self.cap()[1]), (1, [], "1"))


if __name__ == "__main__":
    unittest.main()
