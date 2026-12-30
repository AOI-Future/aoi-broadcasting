import contextlib
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ops/recorded-loop/verify_proof.py"
spec = importlib.util.spec_from_file_location("verify_proof", SCRIPT)
verify_proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_proof)


class VerifyProofTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.video = Path(tmp.name) / "rec-loop.mp4"
        self.video.write_bytes(b"video" * 1000)
        self.proof = Path(tmp.name) / "rec-loop.mp4.gate.json"
        self.data = {"file": "rec-loop.mp4", "sha256": hashlib.sha256(self.video.read_bytes()).hexdigest(),
                     "passed": True, "measured": {"bad": []}}

    def check(self, code, word=""):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(verify_proof.main([str(self.video)]), code)
        self.assertIn(word, err.getvalue())

    def write(self, **changes):
        self.proof.write_text(json.dumps({**self.data, **changes}), encoding="utf-8")

    def test_proven_video_passes(self):
        self.write()
        self.check(0)

    def test_no_proof(self):
        self.check(1, "証が無い")

    def test_changed_video(self):
        self.write()
        self.video.write_bytes(b"other")
        self.check(1, "sha256")

    def test_proof_of_another_name(self):
        self.write(file="old-loop.mp4")
        self.check(1, "別の動画")

    def test_proof_that_did_not_pass(self):
        for changes in ({"passed": False}, {"passed": "true"}, {"measured": {"bad": ["拍"]}}):
            with self.subTest(changes):
                self.write(**changes)
                self.check(1, "合格になっていない")

    def test_broken_proof(self):
        for text in ("", "[]", "{}", '{"file": 1}'):
            with self.subTest(text):
                self.proof.write_text(text, encoding="utf-8")
                self.check(1, "証を読めない")

    def test_missing_video(self):
        self.write()
        self.video.unlink()
        self.check(2, "読めない")


if __name__ == "__main__":
    unittest.main()
