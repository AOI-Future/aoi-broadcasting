"""AI disclosure (containsSyntheticMedia) on newly created broadcasts. No network."""
import contextlib
import importlib.util
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
WATCHDOG = ROOT / "ops" / "watchdog.sh"
VIDEO_ID = "NEWVIDEO001"


class FakeHttpError(Exception):
    pass


def _load():
    """Import the script with the Google client libraries stubbed (CI does not install them)."""
    names = ("google", "google.oauth2", "google.oauth2.credentials", "google.auth",
             "google.auth.transport", "google.auth.transport.requests",
             "googleapiclient", "googleapiclient.discovery", "googleapiclient.errors")
    stubs = {n: mock.MagicMock() for n in names}
    stubs["googleapiclient.errors"].HttpError = FakeHttpError
    spec = importlib.util.spec_from_file_location("yt_go_live", ROOT / "ops" / "yt_go_live.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


yt = _load()

CURRENT = {
    "uploadStatus": "uploaded",  # read-only: must not be sent back
    "madeForKids": False,        # read-only: must not be sent back
    "privacyStatus": "unlisted",
    "selfDeclaredMadeForKids": False,
    "embeddable": False,
    "publicStatsViewable": True,
    "license": "creativeCommon",
}
WRITABLE = {k: CURRENT[k] for k in (
    "privacyStatus", "selfDeclaredMadeForKids", "embeddable", "publicStatsViewable", "license")}


def fake_youtube(current=CURRENT):
    """videos.update echoes the submitted status, as the API documents."""
    api = mock.MagicMock()
    videos = api.videos.return_value
    videos.list.return_value.execute.return_value = {"items": [{"id": VIDEO_ID, "status": dict(current)}]}
    videos.update.side_effect = lambda part, body: mock.Mock(
        execute=mock.Mock(return_value={"id": body["id"], "status": dict(body["status"])}))
    return api, videos


def update_returns(videos, **execute):
    videos.update.side_effect = None
    videos.update.return_value.execute = mock.Mock(**execute)


class DiscloseTests(unittest.TestCase):
    def run_it(self, api, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return yt.disclose_synthetic_media(api, VIDEO_ID, **kw)

    def test_success_carries_over_existing_status(self):
        api, videos = fake_youtube()
        self.assertIsNone(self.run_it(api))
        videos.list.assert_called_once_with(part="status", id=VIDEO_ID)
        videos.update.assert_called_once_with(
            part="status",
            body={"id": VIDEO_ID, "status": {**WRITABLE, "containsSyntheticMedia": True}})

    def test_list_failure_skips_update(self):
        for effect in (FakeHttpError("quota"), TimeoutError("timed out")):
            with self.subTest(effect=effect):
                api, videos = fake_youtube()
                videos.list.return_value.execute.side_effect = effect
                self.assertIn(str(effect), self.run_it(api))
                videos.update.assert_not_called()

    def test_empty_list_skips_update(self):
        api, videos = fake_youtube()
        videos.list.return_value.execute.return_value = {"items": []}
        self.assertIn("no video", self.run_it(api))
        videos.update.assert_not_called()

    def test_unreadable_field_skips_update_instead_of_resetting_it(self):
        for field in ("privacyStatus", "embeddable", "publicStatsViewable", "license"):
            with self.subTest(field=field):
                api, videos = fake_youtube({k: v for k, v in CURRENT.items() if k != field})
                self.assertIn(field, self.run_it(api))
                videos.update.assert_not_called()

    def test_update_failure_is_one_line(self):
        api, videos = fake_youtube()
        update_returns(videos, side_effect=FakeHttpError("403\nforbidden"))
        self.assertEqual(self.run_it(api), "FakeHttpError: 403 forbidden")

    def test_unconfirmed_response_is_failure(self):
        for status in ({}, WRITABLE, {**WRITABLE, "containsSyntheticMedia": False}):
            with self.subTest(status=status):
                api, videos = fake_youtube()
                update_returns(videos, return_value={"id": VIDEO_ID, "status": status})
                self.assertIn("did not confirm", self.run_it(api))

    def test_changed_field_is_reported(self):
        api, videos = fake_youtube()
        update_returns(videos, return_value={
            "status": {**WRITABLE, "embeddable": True, "containsSyntheticMedia": True}})
        self.assertIn("embeddable", self.run_it(api))

    def test_dry_run_does_not_call_api(self):
        api, _ = fake_youtube()
        self.assertIsNone(self.run_it(api, dry_run=True))
        api.videos.assert_not_called()


class MainFlowTests(unittest.TestCase):
    """The broadcast must be created, bound and recorded whether or not disclosure works."""

    def run_main(self, break_update):
        api, videos = fake_youtube()
        if break_update:
            update_returns(videos, side_effect=FakeHttpError("boom"))
        api.liveStreams.return_value.list.return_value.execute.return_value = {"items": [{
            "id": "stream1", "cdn": {"ingestionInfo": {"streamName": "dummy-key"}}}]}
        api.liveBroadcasts.return_value.list.return_value.execute.return_value = {"items": []}
        api.liveBroadcasts.return_value.insert.return_value.execute.return_value = {"id": VIDEO_ID}
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env.test"
            env.write_text("YOUTUBE_KEY=dummy-key\nYOUTUBE_WATCH_URL=old\n")
            with mock.patch.object(yt, "build", return_value=api), \
                    mock.patch.object(yt, "load_credentials"), \
                    mock.patch.dict("os.environ"), \
                    mock.patch.object(sys, "argv", ["yt_go_live.py", "--env-file", str(env)]), \
                    contextlib.redirect_stdout(out):
                yt.os.environ.pop("YOUTUBE_KEY", None)
                yt.main()  # must not raise or sys.exit
            self.assertIn(f"live/{VIDEO_ID}", env.read_text())
        api.liveBroadcasts.return_value.bind.assert_called_once()
        return out.getvalue().splitlines()

    def test_success(self):
        lines = self.run_main(break_update=False)
        self.assertIn("SYNTHETIC_MEDIA=true", lines)
        self.assertFalse([x for x in lines if x.startswith("WARNING")])

    def test_failure_warns_within_the_lines_watchdog_logs(self):
        tail = self.run_main(break_update=True)[-10:]
        self.assertIn("SYNTHETIC_MEDIA=failed", tail)
        self.assertIn("WARNING: AI disclosure failed: FakeHttpError: boom", tail)
        self.assertIn(f"WATCH_URL=https://youtube.com/live/{VIDEO_ID}", tail)


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class WatchdogNoticeTests(unittest.TestCase):
    """Run the real do_restart() with docker, the API script and notify stubbed."""

    def notices(self, marker):
        source = WATCHDOG.read_text()
        start = source.index("do_restart() {")
        function = source[start:source.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "python"
            fake.write_text(f"#!/bin/sh\necho SYNTHETIC_MEDIA={marker}\necho WATCH_URL=https://example.invalid/x\n")
            fake.chmod(0o755)
            (Path(tmp) / "ops").mkdir()
            script = f"""set -uo pipefail
COMPOSE_DIR='{tmp}'; COMPOSE_SERVICE=ch1; CHANNEL=ch1; LOG_TS_FILE='{tmp}/ts'
ENV_FILE='{tmp}/none'; YT_VENV_PYTHON='{fake}'; YT_GO_LIVE_PY='{fake}'
docker() {{ :; }}; log() {{ :; }}; start_cooldown() {{ :; }}; clear_was_live_recovery() {{ :; }}
notify() {{ echo "NOTICE $1"; }}
{function}
do_restart test; echo "rc=$?"
"""
            # ${CHANNEL^^} needs bash 4+; macOS ships 3.2
            script = script.replace("${CHANNEL^^}", "CH1")
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        self.assertIn("rc=0", result.stdout)
        return result.stdout

    def test_failure_is_notified_and_restart_still_succeeds(self):
        self.assertIn("AI 開示を設定できませんでした", self.notices("failed"))

    def test_success_is_quiet(self):
        self.assertNotIn("AI 開示", self.notices("true"))


if __name__ == "__main__":
    unittest.main()
