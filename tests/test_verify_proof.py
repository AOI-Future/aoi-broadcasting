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
                     "bytes": self.video.stat().st_size, "passed": True, "source": "rec.mp4", "gate_commit": "0123456789abcdef" * 2 + "01234567",
                     "checked_at": "2026-12-30T19:00:00+09:00",
                     "measured": {"file": "rec-loop.mp4", "audio_over_ms": -1.45, "frames_planned": 100, "beat": {"checked": 8654, "lost": 0},
                                  "dropout": {"count": 0}, "video": {"frames": 100, "ticks": 5401}, "bad": []}}

    def check(self, code, word=""):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(verify_proof.main([str(self.video)]), code)
        self.assertIn(word, err.getvalue())

    def write(self, **changes):
        self.proof.write_text(json.dumps({**self.data, **changes}), encoding="utf-8")

    def measured(self, **changes):
        return {"measured": {**self.data["measured"], **changes}}

    def test_proof_typed_by_hand(self):
        for keep in (("file", "sha256", "passed"), ("file", "sha256", "passed", "gate_commit"), ("file", "sha256", "passed", "gate_commit", "checked_at", "bytes")):
            with self.subTest(keep):
                self.proof.write_text(json.dumps({**{k: self.data[k] for k in keep}, "measured": {"bad": []}}), encoding="utf-8")
                self.check(1, "証の項目が足りない")
        for name in ("gate_commit", "checked_at", "bytes"):
            with self.subTest(without=name):
                self.proof.write_text(json.dumps({k: v for k, v in self.data.items() if k != name}), encoding="utf-8")
                self.check(1, name)

    def test_tool_with_uncommitted_changes(self):
        self.write(gate_commit=self.data["gate_commit"] + "-dirty")
        self.check(1, "コミットしていない変更")
        for commit in ("", "main", "c18f408"):
            with self.subTest(commit):
                self.write(gate_commit=commit)
                self.check(1, "照合の版")

    def test_measured_values_that_did_not_pass(self):
        for changes in ({"beat": {"checked": 0, "lost": 0}}, {"beat": {"checked": 10, "lost": 1}}, {"dropout": {"count": 1}}, {"audio_over_ms": 20.6},
                        {"video": {"frames": 99, "ticks": 5401}}, {"video": {"frames": 100, "ticks": 0}}):
            with self.subTest(changes):
                self.write(**self.measured(**changes))
                self.check(1, "合格の値でない")

    def test_recording_whose_tempo_changes(self):
        level, part = {"count": 0}, {"count": 40, "total_s": 26.67, "longest_s": 1.755, "share": 0.0049}
        self.write(**self.measured(level=level, source={}, planned={"dark": part, "gap": part}))
        self.check(0)
        # nictia-studio 89207cc の形。dark・gap の量に上限が無い版なので使わない
        self.write(**self.measured(level=level, source={}, planned={"gaps": 40, "gap_s": 40.27, "darks": 40, "dark_s": 26.67}))
        self.check(1, "証の項目が足りない")
        self.write(**self.measured(level=level, source={}))
        self.check(1, "planned")

    def test_planned_black_and_silence_are_limited(self):
        ok = {"count": 40, "total_s": 26.67, "longest_s": 1.755, "share": 0.0049}
        for change, code in (({"longest_s": 2.0, "share": 0.02}, 0), ({"longest_s": 2.001}, 1), ({"share": 0.0201}, 1), ({"longest_s": 90, "share": 0.9}, 1),
                             ({"share": -1}, 1), ({"longest_s": float("nan")}, 1), ({"share": float("nan")}, 1)):
            for name in ("dark", "gap"):
                with self.subTest(name=name, change=change):
                    self.write(**self.measured(level={"count": 0}, source={}, planned={"dark": ok, "gap": ok, name: {**ok, **change}}))
                    self.check(code, "多すぎる" if code else "")
        without = {k: v for k, v in ok.items() if k != "longest_s"}
        self.write(**self.measured(level={"count": 0}, source={}, planned={"dark": without, "gap": ok}))
        self.check(1, "longest_s")

    def test_size_is_different(self):
        self.write(bytes=1)
        self.check(1, "大きさ")

    def test_proven_video_passes(self):
        self.write()
        self.check(0)

    def test_no_proof(self):
        self.check(1, "証が無い")

    def test_changed_video(self):
        self.write()
        self.video.write_bytes(b"other" * 1000)
        self.check(1, "sha256")

    def test_proof_of_another_name(self):
        self.write(file="old-loop.mp4")
        self.check(1, "別の動画")

    def test_proof_that_did_not_pass(self):
        for changes in ({"passed": False}, {"passed": "true"}, self.measured(bad=["拍"])):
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
