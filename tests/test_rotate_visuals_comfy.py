import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops" / "visual-rotation"))

import comfy_cloud as cc  # noqa: E402
import rotate_visuals as rv  # noqa: E402

CONFIG = json.loads((ROOT / "ops" / "visual-rotation" / "config.json").read_text())


class FakeHTTP:
    def __init__(self, routes):
        self.routes = routes  # list of (predicate, response)
        self.calls = []

    def __call__(self, method, url, headers=None, body=None, timeout=60):
        self.calls.append((method, url, dict(headers or {}), body))
        for pred, resp in self.routes:
            if pred(method, url):
                return resp(method, url) if callable(resp) else resp
        return 404, {}, b""


def ok_json(obj):
    return 200, {}, json.dumps(obj).encode()


class RenderTests(unittest.TestCase):
    def test_typed_and_embedded_tokens(self):
        tpl = {"a": "{{SEED}}", "b": "x-{{SEED}}", "c": ["{{PROMPT}}", 3]}
        out = cc.render_workflow(tpl, {"SEED": 42, "PROMPT": 'say "hi"'})
        self.assertEqual(out, {"a": 42, "b": "x-42", "c": ['say "hi"', 3]})

    def test_shipped_workflow_has_no_leftover_tokens(self):
        tpl = json.loads((ROOT / "ops/visual-rotation" / CONFIG["comfy_cloud"]["workflow_file"]).read_text())
        wf = cc.render_workflow(tpl, {"PROMPT": "p", "SEED": 1, "WIDTH": 1920, "HEIGHT": 1088,
                                      "STEPS": 9, "PREFIX": "rot_x"})
        self.assertNotIn("{{", json.dumps(wf))
        self.assertEqual(wf["8"]["inputs"]["seed"], 1)
        self.assertIsInstance(wf["7"]["inputs"]["width"], int)

    def test_find_image_output(self):
        h = {"pid": {"outputs": {"9": {"images": [{"filename": "a.png", "type": "temp"}]},
                                 "10": {"images": [{"filename": "b.png", "subfolder": "", "type": "output"}]}}}}
        self.assertEqual(cc.find_image_output(h, "pid")["filename"], "b.png")
        self.assertIsNone(cc.find_image_output({"outputs": {}}, "pid"))


class KeyTests(unittest.TestCase):
    def test_env_var_wins(self):
        self.assertEqual(cc.load_api_key({}, {"COMFY_API_KEY": " k1 "}), "k1")

    def test_env_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "comfy.env"
            f.write_text("# c\nexport COMFY_API_KEY='k2'\n")
            f.chmod(0o600)
            self.assertEqual(cc.load_api_key({"env_file": str(f)}, {}), "k2")

    def test_missing(self):
        with self.assertRaises(cc.ComfyError):
            cc.load_api_key({"env_file": "/nonexistent/x.env"}, {})


class ClientTests(unittest.TestCase):
    def client(self, routes, **ccc):
        fake = FakeHTTP(routes)
        return cc.Client({"base_url": "https://cloud.example", **ccc}, "SECRET", http_fn=fake,
                         sleep=lambda s: None), fake

    def test_submit_errors_explained(self):
        c, _ = self.client([(lambda m, u: m == "POST", (402, {}, b"{}"))])
        with self.assertRaisesRegex(cc.ComfyError, "insufficient credits"):
            c.submit({})

    def test_wait_failure_and_success(self):
        seq = iter([ok_json({"status": "pending"}), ok_json({"status": "success"})])
        c, _ = self.client([(lambda m, u: "/status" in u, lambda m, u: next(seq))])
        c.wait("p1")
        c, _ = self.client([(lambda m, u: "/status" in u, ok_json({"status": "error"}))])
        with self.assertRaisesRegex(cc.ComfyError, "ended: error"):
            c.wait("p1")

    def test_wait_timeout(self):
        c, _ = self.client([(lambda m, u: "/status" in u, ok_json({"status": "in_progress"}))],
                           timeout_seconds=-1)
        with self.assertRaisesRegex(cc.ComfyError, "timed out"):
            c.wait("p1")

    def test_download_redirect_drops_key(self):
        c, fake = self.client([
            (lambda m, u: "/api/view" in u, (302, {"location": "https://storage.example/signed?x=1"}, b"")),
            (lambda m, u: u.startswith("https://storage.example"), (200, {}, b"PNG")),
        ])
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "o.png"
            c.download({"filename": "o.png"}, dest)
            self.assertEqual(dest.read_bytes(), b"PNG")
        self.assertEqual(fake.calls[0][2].get("X-API-Key"), "SECRET")
        self.assertNotIn("X-API-Key", fake.calls[1][2])

    def test_check_backend_reports_missing_models(self):
        full = {}
        for cls, field in {"UNETLoader": "unet_name", "CLIPLoader": "clip_name",
                           "VAELoader": "vae_name"}.items():
            spec = ["COMBO", {"options": []}] if cls == "VAELoader" else [[
                "z_image_turbo_bf16.safetensors", "qwen_3_4b.safetensors"]]
            full[cls] = {"input": {"required": {field: spec}}}
        full["KSampler"] = {"input": {"required": {}}}
        c, fake = self.client([(lambda m, u: u.endswith("/api/object_info"), ok_json(full))])
        probs = cc.check_backend({"comfy_cloud": CONFIG["comfy_cloud"]}, client=c)
        self.assertEqual(len(probs), 1)
        self.assertIn("VAELoader.vae_name", probs[0])
        # full listing fetched exactly once for all classes
        self.assertEqual(len(fake.calls), 1)

    def test_object_info_uses_full_listing_and_caches(self):
        full = {"UNETLoader": {"input": {}}, "VAELoader": {"input": {"x": 1}}}
        c, fake = self.client([(lambda m, u: u.endswith("/api/object_info"), ok_json(full))])
        self.assertEqual(c.object_info("UNETLoader"), {"UNETLoader": {"input": {}}})
        self.assertEqual(c.object_info("VAELoader"), {"VAELoader": {"input": {"x": 1}}})
        self.assertEqual(c.object_info("NoSuchNode"), {})
        self.assertEqual(len(fake.calls), 1)
        self.assertTrue(fake.calls[0][1].endswith("/api/object_info"))
        self.assertNotIn("/api/object_info/", fake.calls[0][1])

    def test_object_info_error_propagates(self):
        c, _ = self.client([(lambda m, u: "/api/object_info" in u, (401, {}, b"{}"))])
        with self.assertRaises(cc.ComfyError):
            c.object_info("UNETLoader")


class ProduceClipTests(unittest.TestCase):
    def test_installs_atomically_and_cleans_up(self):
        cfg = json.loads(json.dumps(CONFIG))
        cfg["backend"] = "comfy_cloud"
        client = mock.Mock()
        client.submit.return_value = "pid"
        client.output_image.return_value = {"filename": "o.png"}
        client.download.side_effect = lambda img, dest: dest.write_bytes(b"png")
        probe = {"streams": [{"codec_type": "video", "width": 1280, "height": 720}],
                 "format": {"duration": "90.0"}}

        def run(cmd, **kw):
            if "ffprobe" in cmd:
                return mock.Mock(stdout=json.dumps(probe))
            Path(cmd[-1]).write_bytes(b"mp4data")
            return mock.Mock()

        with tempfile.TemporaryDirectory() as d:
            vd, wd = Path(d) / "video", Path(d) / "work"
            vd.mkdir()
            seen = {}
            final, sha = cc.produce_clip(
                cfg, cfg["channels"]["ch1"], "prompt", 7, "rot_test", vd, wd,
                build_vf=lambda c, cc_: "null",
                validate=lambda p, s, size: seen.update(p=p, s=s, size=size),
                seconds=90, client=client, run=run)
            self.assertEqual(final, vd / "rot_test.mp4")
            self.assertEqual(final.read_bytes(), b"mp4data")
            self.assertEqual(len(sha), 64)
            self.assertEqual(seen["size"], 7)
            self.assertEqual(sorted(p.name for p in vd.iterdir()), ["rot_test.mp4"])
            self.assertEqual(list(wd.iterdir()), [])
            wf = client.submit.call_args[0][0]
            self.assertEqual(wf["8"]["inputs"]["seed"], 7)

    def test_failed_validation_leaves_nothing(self):
        cfg = json.loads(json.dumps(CONFIG))
        client = mock.Mock(submit=mock.Mock(return_value="pid"))
        client.download.side_effect = lambda img, dest: dest.write_bytes(b"png")

        def run(cmd, **kw):
            if "ffprobe" in cmd:
                return mock.Mock(stdout="{}")
            Path(cmd[-1]).write_bytes(b"x")
            return mock.Mock()

        def bad(*a):
            raise RuntimeError("bad clip")

        with tempfile.TemporaryDirectory() as d:
            vd = Path(d) / "video"
            vd.mkdir()
            with self.assertRaisesRegex(RuntimeError, "bad clip"):
                cc.produce_clip(cfg, {}, "p", 1, "rot_bad", vd, Path(d) / "w", lambda c, x: "null",
                                bad, 90, client=client, run=run)
            self.assertEqual(list(vd.iterdir()), [])


class EncodeTests(unittest.TestCase):
    def test_docker_ffmpeg_bypasses_image_init(self):
        # linuxserver images run s6 init, which exits 111 under --user; use ffmpeg directly.
        for key in ("ffmpeg_cmd", "ffprobe_cmd"):
            cmd = CONFIG["comfy_cloud"][key]
            if "docker" in cmd:
                self.assertIn("--entrypoint", cmd, key)

    def test_encode_failure_includes_stderr(self):
        import subprocess

        def run(cmd, **kw):
            raise subprocess.CalledProcessError(111, cmd, stderr=b"line1\ns6 fatal: boom\n")

        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, r"exit 111.*s6 fatal: boom"):
                cc.encode_and_probe(CONFIG, CONFIG["comfy_cloud"], Path(d) / "a.png",
                                    Path(d) / "a.mp4", "null", 2, run=run)


class RotateVisualsTests(unittest.TestCase):
    def test_shipped_backend_is_comfy_cloud(self):
        # Production runs on Comfy Cloud; config.json is the live default.
        self.assertEqual(rv.backend_of(CONFIG), "comfy_cloud")

    def test_missing_backend_falls_back_to_macbook(self):
        self.assertEqual(rv.backend_of({}), "macbook")
        with self.assertRaises(ValueError):
            rv.backend_of({"backend": "nope"})

    def test_validate_clip(self):
        good = {"streams": [{"codec_type": "video", "width": 1280, "height": 720}],
                "format": {"duration": "90.2"}}
        rv.validate_clip(CONFIG, good, 90, 1000)
        with self.assertRaises(RuntimeError):
            rv.validate_clip(CONFIG, good, 90, CONFIG["max_clip_bytes"] + 1)
        with self.assertRaises(RuntimeError):
            rv.validate_clip(CONFIG, {**good, "format": {"duration": "60"}}, 90, 1000)

    def test_dispatch(self):
        ccfg = CONFIG["channels"]["ch1"]
        mac = {**CONFIG, "backend": "macbook"}
        with mock.patch.object(rv, "generate_clip", return_value=("r", "s")) as g, \
                mock.patch.object(rv, "fetch_clip", return_value=Path("/v/x.mp4")):
            self.assertEqual(rv.produce_clip(mac, "ch1", "p", 1, "x", ccfg, Path("/v")),
                             (Path("/v/x.mp4"), "s"))
            g.assert_called_once()
        cfg = {**CONFIG, "backend": "comfy_cloud"}
        with mock.patch.object(cc, "produce_clip", return_value=(Path("/v/y.mp4"), "t")) as p, \
                mock.patch.object(rv, "generate_clip") as g:
            self.assertEqual(rv.produce_clip(cfg, "ch1", "p", 1, "y", ccfg, Path("/v")),
                             (Path("/v/y.mp4"), "t"))
            g.assert_not_called()
            self.assertIn("p", p.call_args[0][2])


if __name__ == "__main__":
    unittest.main()
