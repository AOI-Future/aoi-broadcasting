"""ops/popularity（曲ごとの人気の記録）。配信に影響しないことと、記録・集計が合っていることを確かめる。"""

import json
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops" / "popularity"))
import record  # noqa: E402
import summarize  # noqa: E402

SECRET = "rtmp://example.invalid/live2/SECRET-KEY"
DOCKER = r"""#!/bin/bash
echo "$*" >> "$S/calls"
[ -e "$S/fails" ] && exit 1
case "$1" in
  inspect) echo "2026-12-30T03:18:20.5Z|$S/music" ;;
  logs) echo "%s" >&2; cat "$S/log" ;;
  *) exit 9 ;;
esac
""" % SECRET


def line(t, text, level="INFO"):
    return f"2026-12-30T{t}.123456789Z 2026-12-30 {t},123 [{level}] {text}\n"


START = "Recorded loop: a-loop.mp4 (112 play(s) per run)"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "state"
        self.folder.mkdir()

    def rows(self, name):
        path = self.folder / name
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


class PlaysTests(Base):
    def setUp(self):
        super().setUp()
        fake = self.root / "bin"
        fake.mkdir()
        (fake / "docker").write_text(DOCKER)
        (fake / "docker").chmod(0o755)
        self.recorded = self.root / "music" / "recorded"
        self.recorded.mkdir(parents=True)
        (self.recorded / "a-loop.mp4").write_bytes(b"video")
        (self.recorded / "a-loop.mp4.tracks.json").write_text("{}")
        patcher = mock.patch.dict(os.environ, {"PATH": f"{fake}:{os.environ['PATH']}", "S": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def log(self, text):
        (self.root / "log").write_text(text)

    def test_start_restart_switch_and_stop_are_recorded_once(self):
        first = line("03:18:25", START) + line("03:18:26", "Starting ffmpeg stream...")
        self.log(first)
        plays = record.Plays("ch2", self.folder)
        plays.step()
        plays.step()
        self.log(first + line("04:00:00", "ffmpeg exited with code 1") + line("04:00:05", START) + line("05:00:00", "Video source: static background loop"))
        record.Plays("ch2", self.folder).step()  # 記録係が再起動しても、続きから
        rows = self.rows("plays.jsonl")
        self.assertEqual([r["event"] for r in rows], ["start", "stop", "start", "other"])
        self.assertEqual(rows[0]["t"], "2026-12-30T03:18:25.123456789Z")
        self.assertEqual(rows[0]["recording"], "a-loop.mp4")
        self.assertEqual(rows[0]["sha256"], record.hashlib.sha256(b"video").hexdigest())
        self.assertEqual(rows[0]["tracks"], "a-loop.mp4.tracks.json")

    def test_only_reads_docker_and_never_keeps_the_destination(self):
        self.log(line("03:18:25", START))
        plays = record.Plays("ch2", self.folder)
        plays.step()
        plays.step()
        calls = (self.root / "calls").read_text().splitlines()
        self.assertEqual({c.split()[0] for c in calls}, {"inspect", "logs"})
        self.assertNotIn("Env", record.FORMAT)
        self.assertNotIn("--tail", calls[1])  # 初回は全部
        self.assertIn("--tail 2000", calls[3])  # 2回目からは末尾だけ
        self.assertNotIn("SECRET", "".join(p.read_text() for p in self.folder.iterdir()))

    def test_the_video_is_hashed_again_only_when_it_changes(self):
        plays = record.Plays("ch2", self.folder)
        video = self.recorded / "a-loop.mp4"
        with mock.patch.object(record, "sha256", wraps=record.sha256) as hashed:
            plays.identify(video)
            plays.identify(video)
            self.assertEqual(hashed.call_count, 1)
            video.write_bytes(b"another video")
            self.assertEqual(plays.identify(video)["sha256"], record.hashlib.sha256(b"another video").hexdigest())

    def test_a_missing_video_still_leaves_the_start_time(self):
        (self.recorded / "a-loop.mp4").unlink()
        self.log(line("03:18:25", START))
        record.Plays("ch2", self.folder).step()
        row = self.rows("plays.jsonl")[0]
        self.assertEqual((row["event"], row["sha256"], row["error"]), ("start", None, "FileNotFoundError"))

    def test_a_cut_line_does_not_swallow_the_next_one(self):
        """ディスクが一杯で「流し始め」の行が途中で切れても、次の回の書き直しが読める。"""
        self.log(line("03:18:25", START))
        plays, real = record.Plays("ch2", self.folder), record.append

        def full(path, row):
            path.write_bytes(json.dumps(row).encode()[:40])
            raise OSError(28, "full")
        with mock.patch.object(record, "append", full), self.assertLogs("popularity", "WARNING"):
            record.step([plays])
        self.assertIs(record.append, real)
        plays.step()
        rows, broken = summarize.read(self.folder / "plays.jsonl")
        self.assertEqual(([(r["event"], r["recording"]) for r in rows], broken), ([("start", "a-loop.mp4")], 1))

    def test_a_line_cut_inside_a_letter_is_only_one_broken_line(self):
        path = self.folder / "x.jsonl"
        record.append(path, {"n": 1})
        with open(path, "ab") as f:
            f.write('{"recording": "曲'.encode()[:-1])
        record.append(path, {"n": 2})
        record.append(path, {"n": 3})
        self.assertEqual(summarize.read(path), ([{"n": 1}, {"n": 2}, {"n": 3}], 1))

    def test_docker_failure_does_not_stop_the_viewer_log(self):
        (self.root / "fails").touch()
        viewers = record.Viewers("ch2", self.folder, connect=lambda: Api([3]))
        with self.assertLogs("popularity", "WARNING"):
            record.step([record.Plays("ch2", self.folder), viewers])
        self.assertEqual(self.rows("viewers.jsonl")[0]["viewers"], 3)

    def test_log_lines_are_the_ones_main_writes(self):
        main = (ROOT / "main.py").read_text()
        for text in ('"Recorded loop: %s (%d play(s) per run)"', '"ffmpeg exited with code %d"', '"Video source: clip playlist', '"Video source: static background loop"'):
            self.assertIn(text, main)


class Api:
    """liveBroadcasts().list().execute() と videos().list().execute() だけを持つ、偽の YouTube。"""

    def __init__(self, counts, ids=("v1",)):
        self.counts, self.ids, self.calls = list(counts), ids, []

    def liveBroadcasts(self):
        return mock.Mock(list=lambda **k: self.reply("find", {"items": [{"id": i} for i in self.ids]}))

    def videos(self):
        def items(**_):
            count = self.counts.pop(0)
            if isinstance(count, Exception):
                raise count
            live = {} if count is None else {"concurrentViewers": str(count)}
            return self.reply("count", {"items": [{"id": i, "liveStreamingDetails": live} for i in self.ids]})
        return mock.Mock(list=items)

    def reply(self, name, value):
        self.calls.append(name)
        return mock.Mock(execute=lambda: value)


class ViewersTests(Base):
    def test_counts_absent_counts_and_no_broadcast(self):
        api = Api([5, None])
        viewers = record.Viewers("ch2", self.folder, connect=lambda: api)
        viewers.step()
        viewers.step()
        record.Viewers("ch2", self.folder, connect=lambda: Api([], ids=())).step()
        self.assertEqual([(r["video"], r["viewers"]) for r in self.rows("viewers.jsonl")], [("v1", 5), ("v1", None), (None, None)])
        self.assertEqual(api.calls, ["find", "count", "count"])  # 枠は毎分は探さない

    def test_failure_is_logged_without_details_and_backs_off(self):
        viewers = record.Viewers("ch2", self.folder, connect=lambda: Api([RuntimeError(SECRET)]))
        with mock.patch.object(record.time, "monotonic", return_value=1000.0) as clock:
            viewers.step()
            clock.return_value = 1020.0
            viewers.step()  # 待っている間は呼ばない
            clock.return_value = 1031.0
            viewers.step()
        rows = self.rows("viewers.jsonl")
        self.assertEqual([r["error"] for r in rows], ["RuntimeError", "RuntimeError"])
        self.assertNotIn("SECRET", (self.folder / "viewers.jsonl").read_text())

    def test_broken_login_does_not_stop_the_play_log(self):
        def broken():
            raise ValueError("token")
        plays = mock.Mock()
        record.step([record.Viewers("ch2", self.folder, connect=broken), plays])
        plays.step.assert_called_once()

    def test_a_full_disk_does_not_raise(self):
        viewers = record.Viewers("ch2", self.folder, connect=lambda: Api([1]))
        with mock.patch.object(record, "append", side_effect=OSError(28, "full")), self.assertLogs("popularity", "WARNING"):
            record.step([viewers])

    def test_the_token_file_is_never_written(self):
        source = (ROOT / "ops" / "popularity" / "record.py").read_text()
        for word in ("to_json", "yt_go_live", "yt_auth", ".env"):
            self.assertNotIn(word, source)


T0 = datetime(2026, 12, 30, 3, 18, 25, tzinfo=timezone.utc)
TRACKS = {"s": {"vol": 2, "period_s": 5400, "tracks": [{"no": i + 1, "title": f"T{i + 1}", "start_s": 360 * i + 0.01} for i in range(15)]}}


def play(minutes, **more):
    return {"t": (T0 + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z"), "event": "start", "recording": "a", "sha256": "s", **more}


class SummarizeTests(unittest.TestCase):
    def at(self, seconds, plays=None):
        placed, skipped = summarize.place([(T0 + timedelta(seconds=seconds), 1)], plays or [play(0)], TRACKS, delay=0)
        return placed[0]["no"] if placed else dict(skipped)

    def test_each_time_gets_the_song_that_was_playing(self):
        self.assertEqual([self.at(s) for s in (0, 359, 361, 5399, 5401, 5400 * 16 + 721)], [1, 1, 2, 15, 1, 3])

    def test_restart_starts_from_the_top_and_gaps_are_not_counted(self):
        plays = [play(0), {**play(20), "event": "stop"}, play(21), {**play(60), "event": "other"}]
        self.assertEqual(self.at(19 * 60, plays), 4)
        self.assertEqual(self.at(20.5 * 60, plays), {"収録が流れていない": 1})
        self.assertEqual(self.at(22 * 60, plays), 1)
        self.assertEqual(self.at(61 * 60, plays), {"収録が流れていない": 1})
        self.assertEqual(self.at(-1, plays), {"収録が流れていない": 1})
        self.assertEqual(self.at(60, [play(0, sha256="?")]), {"曲目が無い: a": 1})

    def ranking(self, laps, viewers):
        samples = [(T0 + timedelta(minutes=m, seconds=30), viewers(m)) for m in range(90 * laps)]
        placed, _ = summarize.place(samples, [play(0)], TRACKS, delay=0)
        return summarize.songs(placed)

    def test_a_popular_song_stands_out_from_the_time_of_day(self):
        # 周ごとに全体の人数が大きく変わっても、4曲目だけ毎回 3人多いことが分かる
        found, whole = self.ranking(112, lambda m: m // 90 + (m * 7) % 3 + (3 if 18 <= m % 90 < 24 else 0))
        self.assertEqual(whole, 112)
        self.assertEqual((found[0]["no"], found[0]["verdict"]), (4, "高い"))
        self.assertAlmostEqual(found[0]["lift"], 2.8, delta=0.3)

    def test_no_verdict_before_seven_days_and_none_for_equal_songs(self):
        found, _ = self.ranking(111, lambda m: 3 if 18 <= m % 90 < 24 else 0)
        self.assertEqual({s["verdict"] for s in found}, {"まだ判定できない"})
        found, _ = self.ranking(112, lambda m: 4)
        self.assertEqual({s["verdict"] for s in found}, {"差は見えない"})

    @staticmethod
    def crowd(seed, level, liked=0.0):
        """出入りする視聴者。来る人はポアソン分布、とどまる時間は平均20分。liked は4曲目の間だけ増やす割合。"""
        rng, leave = random.Random(seed), 1 - math.exp(-1 / 20)
        here, out = round(level(0)), []
        for m in range(90 * 112):
            limit, come, q = math.exp(-leave * level(m) * (1 + liked * (18 <= m % 90 < 24))), 0, rng.random()
            while q > limit:
                come, q = come + 1, q * rng.random()
            here = sum(rng.random() > leave for _ in range(here)) + come
            out.append(here)
        return out

    def test_songs_without_a_difference_almost_never_get_a_verdict(self):
        """差の無い合成データで、1曲でも「高い」「低い」が付いた回数。基準を緩めるとここで落ちる。"""
        levels = {"一定": lambda m: 5, "1日の波": lambda m: 5 + 4 * math.sin(m / 1440 * 2 * math.pi), "増え続ける": lambda m: 1 + 20 * m / 10080, "平均1人": lambda m: 1}
        wrong = {}
        for name, level in levels.items():
            for seed in range(15):
                people = self.crowd(seed, level)
                found, whole = self.ranking(112, people.__getitem__)
                self.assertEqual(whole, 112)
                wrong[name] = wrong.get(name, 0) + any(s["verdict"] in ("高い", "低い") for s in found)
        self.assertLessEqual(sum(wrong.values()), 1, wrong)

    def test_a_song_people_like_is_found_among_people_coming_and_going(self):
        people = self.crowd(1, lambda m: 5, liked=2.0)
        found, _ = self.ranking(112, people.__getitem__)
        self.assertEqual({s["no"]: s["verdict"] for s in found}[4], "高い")

    def test_a_partly_seen_lap_is_not_compared(self):
        found, whole = self.ranking(1, lambda m: 1)
        self.assertEqual(whole, 1)
        placed, _ = summarize.place([(T0 + timedelta(minutes=m), 1) for m in range(40)], [play(0)], TRACKS)
        found, whole = summarize.songs(placed)
        self.assertEqual((whole, found[0]["lift"]), (0, None))

    def test_command_reads_the_files_the_recorder_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "a.mp4.tracks.json").write_text(json.dumps({"sha256": "s", **TRACKS["s"]}))
            (folder / "plays.jsonl").write_text(json.dumps(play(0)) + "\n{書きかけ")
            rows = [{"t": record.stamp(T0 + timedelta(minutes=m)), "video": "v1", "viewers": m or None} for m in range(5)] + [{"t": record.stamp(T0), "error": "HttpError 403"}]
            (folder / "viewers.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            args = [sys.executable, str(ROOT / "ops/popularity/summarize.py"), tmp, "--tracks", tmp]
            out = json.loads(subprocess.run([*args, "--delay", "0", "--json"], capture_output=True, text=True, check=True).stdout)
            self.assertEqual((out["samples"], out["errors"], out["broken_lines"], out["counted_as_zero"]), (5, 1, 1, 1))
            self.assertIn("| #2 | 1 | T1 |", subprocess.run(args, capture_output=True, text=True, check=True).stdout)


class NoEffectOnBroadcastTests(Base):
    def test_broadcast_and_switch_files_do_not_know_the_recorder(self):
        for name in ("main.py", "healthcheck.py", "Dockerfile", "docker-compose.yml", "ops/watchdog.sh", "ops/setup-systemd.sh", "ops/healthcheck-restart.sh", "ops/container-events-handler.sh", "ops/recorded-loop/recreate_ch2.sh"):
            self.assertNotIn("popularity", (ROOT / name).read_text(), name)
        unit = [x for x in (ROOT / "ops/popularity/aoi-song-popularity@.service").read_text().splitlines() if not x.startswith("#")]
        self.assertFalse([x for x in unit if x.split("=")[0] in ("Requires", "BindsTo", "PartOf", "Wants", "Before", "Conflicts", "OnFailure")])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg が無い")
    def test_the_stream_goes_on_when_the_recorder_is_killed(self):
        """本物の main.py で短い収録を繰り返し流し、記録係を強制終了しても流れ続けることを見る。"""
        recorded = self.root / "music" / "recorded"
        recorded.mkdir(parents=True)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=160x90:r=24:d=3", "-f", "lavfi", "-i", "sine=d=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(recorded / "a.mp4")], check=True)
        code = ("import main, pathlib, sys; r = pathlib.Path(sys.argv[1]); main.MUSIC_DIR = r / 'music'; main.NORMALIZED_DIR = r / 'normalized';"
                "main.HEALTHCHECK_FILE = r / 'health'; main.build_outputs = lambda: f'[f=flv]{r}/out.flv'; main.main()")
        env = {**os.environ, "RECORDED_LOOP_FILE": "a.mp4", "RECORDED_LOOP_MIN_SEC": "1", "RECORDED_LOOP_PLAYS": "1", "RESTART_DELAY": "1"}
        fake = self.root / "bin"
        fake.mkdir()
        # 偽の docker: 本物の main.py の出力に、docker と同じ形の時刻を付けて返す
        (fake / "docker").write_text(f"""#!/bin/bash
[ "$1" = inspect ] && {{ echo "2026-01-01T00:00:00Z|{self.root}/music"; exit; }}
sed -E 's/^([0-9-]+) ([0-9:]+),([0-9]+) /\\1T\\2.\\3Z &/' "{self.root}/log"
""")
        (fake / "docker").chmod(0o755)
        with open(self.root / "log", "w") as log:
            stream = subprocess.Popen([sys.executable, "-u", "-c", code, str(self.root)], cwd=ROOT, env=env, stdout=log, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(stream.wait)
        self.addCleanup(lambda: os.killpg(stream.pid, signal.SIGKILL))

        def starts():
            return (self.root / "log").read_text().count("Recorded loop: a.mp4")

        def wait(done):
            for _ in range(200):
                if done():
                    return
                time.sleep(0.1)
            self.fail("時間内に進まない:\n" + (self.root / "log").read_text())
        wait(lambda: starts() >= 1)
        recorder = subprocess.Popen([sys.executable, str(ROOT / "ops/popularity/record.py"), "ch2", "--state", str(self.root)], env={**env, "PATH": f"{fake}:{os.environ['PATH']}"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.folder = self.root / "ch2"
        wait(lambda: self.rows("plays.jsonl"))
        recorder.kill()
        recorder.wait()
        before = starts()
        wait(lambda: starts() >= before + 2)
        self.assertIsNone(stream.poll())
        row = self.rows("plays.jsonl")[0]
        self.assertEqual((row["event"], row["recording"], len(row["sha256"])), ("start", "a.mp4", 64))


if __name__ == "__main__":
    unittest.main()
