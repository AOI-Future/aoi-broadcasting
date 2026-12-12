import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "ingest_clip", ROOT / "ops" / "suno-feed" / "ingest_clip.py"
)
ic = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ic)


class IngestClipPrefixTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.wav = self.tmp / "src.wav"
        self.wav.write_bytes(b"RIFF0000WAVE")
        self.runlog = self.tmp / "runlog.jsonl"
        patches = [
            mock.patch.object(ic, "STAGING", self.tmp / "staging"),
            mock.patch.object(ic, "RUNLOG", self.runlog),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def _run(self, *extra):
        argv = [
            "ingest_clip.py", "--channel", "ch1", "--src", str(self.wav),
            "--title", "Blue Hour", "--clip-id", "ace00001", *extra,
        ]
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", argv), redirect_stdout(buf):
            ic.main()
        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        return json.loads(lines[-1])

    def test_dry_run_with_ace_prefix(self):
        out = self._run("--dry-run", "--prefix", "ace_")
        self.assertRegex(out["file"], r"^ace_\d{8}_Blue_Hour_ace00001\.wav$")
        self.assertEqual(out["source"], "ace")
        self.assertFalse(self.runlog.exists())

    def test_dry_run_default_prefix_is_suno(self):
        out = self._run("--dry-run")
        self.assertRegex(out["file"], r"^suno_\d{8}_Blue_Hour_ace00001\.wav$")
        self.assertEqual(out["source"], "suno")

    def test_invalid_prefix_rejected(self):
        for bad in ["ace", "ACE_", "ace-_", "_", "../x_", "ace_x"]:
            with self.subTest(prefix=bad), self.assertRaises(SystemExit):
                self._run("--dry-run", "--prefix", bad)

    def test_runlog_records_source(self):
        done = mock.Mock(returncode=0, stdout="deployed 1\n", stderr="")
        with mock.patch.object(ic.subprocess, "run", return_value=done):
            self._run("--prefix", "ace_")
        rows = [json.loads(l) for l in self.runlog.read_text().splitlines() if l]
        self.assertEqual(rows[-1]["source"], "ace")
        self.assertEqual(rows[-1]["status"], "ok")
        self.assertTrue(re.match(r"^ace_\d{8}_Blue_Hour_ace00001\.wav$", rows[-1]["file"]))


if __name__ == "__main__":
    unittest.main()
