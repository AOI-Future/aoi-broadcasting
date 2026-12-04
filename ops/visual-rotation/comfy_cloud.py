"""Comfy Cloud backend for visual rotation (stdlib only).

Flow: submit an API-format workflow -> poll job status -> resolve output image
-> download it (302 signed URL is fetched WITHOUT the API key) -> local ffmpeg
Ken Burns encode -> ffprobe validation -> atomic install into video_dir.

The API key is read from the env var named by comfy_cloud.api_key_env or from
comfy_cloud.env_file (KEY=VALUE). It is never logged or written anywhere.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger("visual-rotation")

TERMINAL_OK = {"success", "completed"}
TERMINAL_FAIL = {"error", "failed", "non_retryable_error", "lost", "cancelled"}


class ComfyError(RuntimeError):
    pass


# --------------------------------------------------------------------------- http
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # surface 3xx to the caller
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http(method: str, url: str, headers: dict | None = None, body: bytes | None = None,
         timeout: int = 60) -> tuple[int, dict, bytes]:
    """One request, redirects NOT followed. Returns (status, headers, body)."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read() or b""


# --------------------------------------------------------------------------- key
def load_api_key(ccc: dict, environ=os.environ) -> str:
    name = ccc.get("api_key_env", "COMFY_API_KEY")
    if environ.get(name):
        return environ[name].strip()
    env_file = ccc.get("env_file")
    if env_file:
        p = Path(os.path.expanduser(env_file))
        if p.is_file():
            if p.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
                log.warning("comfy env_file is group/world accessible; chmod 600 recommended")
            for line in p.read_text().splitlines():
                k, sep, v = line.strip().partition("=")
                if sep and k.strip().removeprefix("export ").strip() == name:
                    return v.strip().strip('"').strip("'")
    raise ComfyError(f"Comfy Cloud API key not found (env {name} / env_file)")


def _explain(status: int) -> str:
    return {401: "invalid API key", 402: "insufficient credits",
            429: "subscription inactive or rate limited"}.get(status, "")


# --------------------------------------------------------------------------- workflow
def render_workflow(template, values: dict):
    """Replace "{{NAME}}" tokens. Exact-match strings take the typed value."""
    if isinstance(template, dict):
        return {k: render_workflow(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [render_workflow(v, values) for v in template]
    if isinstance(template, str):
        for k, v in values.items():
            tok = "{{" + k + "}}"
            if template == tok:
                return v
            if tok in template:
                template = template.replace(tok, str(v))
        return template
    return template


def find_image_output(history: dict, prompt_id: str) -> dict | None:
    """Accepts {prompt_id: {outputs: ...}} or {outputs: ...}."""
    entry = history.get(prompt_id, history) if isinstance(history, dict) else {}
    outputs = entry.get("outputs") or {}
    for node_out in outputs.values():
        for img in (node_out or {}).get("images") or []:
            if img.get("filename") and img.get("type", "output") == "output":
                return img
    return None


class Client:
    def __init__(self, ccc: dict, api_key: str, http_fn=http, sleep=time.sleep):
        self.base = ccc.get("base_url", "https://cloud.comfy.org").rstrip("/")
        self.ccc = ccc
        self._key = api_key
        self.http = http_fn
        self.sleep = sleep
        self._object_info_all = None  # full /api/object_info, cached for this run

    def _hdr(self, extra: dict | None = None) -> dict:
        return {"X-API-Key": self._key, **(extra or {})}

    def _get_json(self, path: str):
        st, _, body = self.http("GET", self.base + path, self._hdr(), None, 60)
        if st != 200:
            raise ComfyError(f"GET {path.split('?')[0]} -> {st} {_explain(st)}".strip())
        return json.loads(body or b"{}")

    def object_info(self, node_class: str) -> dict:
        """Return {node_class: info} or {} if the class is unknown.

        Comfy Cloud does not serve /api/object_info/{class} (404), so the full
        listing is fetched once and cached for the lifetime of this client.
        """
        if self._object_info_all is None:
            self._object_info_all = self._get_json("/api/object_info")
        info = self._object_info_all.get(node_class)
        return {node_class: info} if info is not None else {}

    def submit(self, workflow: dict) -> str:
        st, _, body = self.http("POST", self.base + "/api/prompt",
                                self._hdr({"Content-Type": "application/json"}),
                                json.dumps({"prompt": workflow}).encode(), 60)
        if st != 200:
            raise ComfyError(f"submit -> {st} {_explain(st)} {body[:300]!r}")
        pid = json.loads(body).get("prompt_id")
        if not pid:
            raise ComfyError("submit: no prompt_id in response")
        return pid

    def wait(self, pid: str) -> None:
        deadline = time.monotonic() + float(self.ccc.get("timeout_seconds", 900))
        interval = float(self.ccc.get("poll_seconds", 5))
        while True:
            status = str(self._get_json(f"/api/job/{pid}/status").get("status", "")).lower()
            if status in TERMINAL_OK:
                return
            if status in TERMINAL_FAIL:
                raise ComfyError(f"job {pid} ended: {status}")
            if time.monotonic() > deadline:
                raise ComfyError(f"job {pid} timed out (last status {status!r})")
            self.sleep(interval)

    def output_image(self, pid: str) -> dict:
        last = None
        for path in (f"/api/history_v2/{pid}", f"/api/history/{pid}"):
            try:
                img = find_image_output(self._get_json(path), pid)
            except (ComfyError, ValueError) as e:
                last = e
                continue
            if img:
                return img
        raise ComfyError(f"no output image found for {pid} ({last})")

    def download(self, img: dict, dest: Path) -> None:
        q = urllib.parse.urlencode({"filename": img["filename"], "subfolder": img.get("subfolder", ""),
                                    "type": img.get("type", "output")})
        st, hdr, body = self.http("GET", f"{self.base}/api/view?{q}", self._hdr(), None, 120)
        if st in (301, 302, 303, 307, 308):
            loc = hdr.get("location")
            if not loc:
                raise ComfyError("download: redirect without Location")
            # signed URL: never forward the API key to the storage host
            st, _, body = self.http("GET", urllib.parse.urljoin(self.base, loc), {}, None, 300)
        if st != 200 or not body:
            raise ComfyError(f"download -> {st} {_explain(st)}".strip())
        dest.write_bytes(body)


# --------------------------------------------------------------------------- encode
def _cmd(prefix: list[str], work: Path) -> list[str]:
    return [str(x).replace("{work}", str(work)) for x in prefix]


def _tail(data, limit: int = 400) -> str:
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    return " | ".join((data or "").strip().splitlines())[-limit:]


def encode_and_probe(cfg: dict, ccc: dict, png: Path, mp4: Path, vf: str, seconds: int,
                     run=subprocess.run) -> dict:
    work = png.parent
    fps = int(cfg["fps"])
    ff = _cmd(ccc.get("ffmpeg_cmd") or ["ffmpeg"], work)
    fp = _cmd(ccc.get("ffprobe_cmd") or ["ffprobe"], work)
    try:
        run([*ff, "-v", "error", "-y", "-loop", "1", "-framerate", str(fps), "-i", str(png),
             "-frames:v", str(seconds * fps), "-vf", vf, "-c:v", "libx264", "-crf", str(int(cfg["crf"])),
             "-r", str(fps), "-an", "-movflags", "+faststart", str(mp4)],
            check=True, capture_output=True, timeout=int(ccc.get("encode_timeout", 1200)))
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"encode failed (exit {e.returncode}): {_tail(e.stderr)}") from e
    res = run([*fp, "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
               "-of", "json", str(mp4)], check=True, capture_output=True, text=True, timeout=120)
    return json.loads(res.stdout)


def produce_clip(cfg: dict, ccfg: dict, prompt: str, seed: int, stem: str, video_dir: Path,
                 work_dir: Path, build_vf, validate, seconds: int,
                 client: Client | None = None, run=subprocess.run) -> tuple[Path, str]:
    """Generate on Comfy Cloud, encode locally, validate, install atomically."""
    ccc = cfg["comfy_cloud"]
    client = client or Client(ccc, load_api_key(ccc))
    img_cfg = {**cfg.get("image", {}), **(ccc.get("image") or {})}
    tpl_path = Path(ccc["workflow_file"])
    if not tpl_path.is_absolute():
        tpl_path = Path(__file__).resolve().parent / tpl_path
    wf = render_workflow(json.loads(tpl_path.read_text()), {
        "PROMPT": prompt, "SEED": int(seed), "WIDTH": int(img_cfg["width"]),
        "HEIGHT": int(img_cfg["height"]), "STEPS": int(img_cfg["steps"]), "PREFIX": stem})

    work_dir.mkdir(parents=True, exist_ok=True)
    png, mp4 = work_dir / f"{stem}.png", work_dir / f"{stem}.mp4"
    part = video_dir / f".{stem}.mp4.part"
    try:
        pid = client.submit(wf)
        log.info("comfy_cloud: submitted job %s", pid)
        client.wait(pid)
        client.download(client.output_image(pid), png)
        probe = encode_and_probe(cfg, ccc, png, mp4, build_vf(cfg, ccfg), seconds, run=run)
        size = mp4.stat().st_size
        validate(probe, seconds, size)
        sha = hashlib.sha256(mp4.read_bytes()).hexdigest()
        part.write_bytes(mp4.read_bytes())
        part.chmod(0o644)
        final = video_dir / f"{stem}.mp4"
        part.replace(final)
        return final, sha
    finally:
        for p in (png, mp4, part):
            p.unlink(missing_ok=True)


def _combo_choices(spec) -> list | None:
    """object_info combo spec: legacy [[choices], {...}] or newer ["COMBO", {"options": [...]}]."""
    if not spec:
        return None
    if isinstance(spec[0], list):
        return spec[0]
    if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
        return spec[1].get("options")
    return None


def check_backend(cfg: dict, client: Client | None = None) -> list[str]:
    """Free preflight: key valid + model files referenced by the workflow exist."""
    ccc = cfg["comfy_cloud"]
    client = client or Client(ccc, load_api_key(ccc))
    tpl_path = Path(ccc["workflow_file"])
    if not tpl_path.is_absolute():
        tpl_path = Path(__file__).resolve().parent / tpl_path
    wf = json.loads(tpl_path.read_text())
    problems = []
    for node in wf.values():
        cls, inputs = node.get("class_type"), node.get("inputs", {})
        for field in ("unet_name", "clip_name", "vae_name", "ckpt_name"):
            if field not in inputs:
                continue
            info = client.object_info(cls).get(cls, {})
            spec = (info.get("input", {}).get("required", {}) or {}).get(field)
            choices = _combo_choices(spec)
            if choices is not None and inputs[field] not in choices:
                problems.append(f"{cls}.{field}={inputs[field]} not available")
    return problems
