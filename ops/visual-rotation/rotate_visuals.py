#!/usr/bin/env python3
"""aoi-broadcasting visual rotation.

Generates a still on the Mac (mflux), turns it into a seamless slow zoom/pan loop
(1280x720, no audio), copies it into music_data/chN/video/ and, when the playlist
is over max_rotation_clips, moves the oldest *.mp4 (any name, rot_* / week_* /
manual) to music_data/chN/video-retired/. Clips are never deleted. Weekly cadence
replaces one clip per channel when full (replace-when-full). The broadcaster picks
up the change at its next cycle; no container restart is needed.

interval_days is relaxed by interval_grace_hours (default 1) so the daily timer's
drift does not skip a cycle. Failures, and skips still inside the slip window,
go to the ops Discord webhook. A success is one line in the weekly report.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import random
import shlex
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "config.json"
STATE_DIR = BASE / "state"
LOG_FILE = BASE / "rotation.log"
ROT_PREFIX = "rot_"
BACKENDS = ("macbook", "comfy_cloud")
RETIRED_DIRNAME = "video-retired"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
# タイマーの揺らぎ（RandomizedDelaySec=20min）で1周期飛ばないよう、既定1時間早めて実行する。
# 例: interval_days=7 なら経過が 6日23時間以上で due。
DEFAULT_GRACE_HOURS = 1.0
# 余裕を超えてまだ早い見送りのうち、次の朝まで待つと周期がずれる範囲だけ通知する。
# 1日より狭く、週次 pipeline（月曜 03:15 の --fill-to-max）では alert しない。
SKIP_NOTIFY_WITHIN_HOURS = 6.0
REPORT_NAME = "last_success_report.json"
# orca-control cannot read /home/shugo (mode 750) and shugo cannot write
# /var/lib/orca-control (mode 700). The weekly batch reads this shared file.
SHARED_REPORT_PATH = Path(
    os.environ.get("AOI_VISUAL_WEEKLY_REPORT", "/var/tmp/aoi-broadcasting/visual-weekly-report.txt")
)

log = logging.getLogger("visual-rotation")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(path)


def grace_hours_of(cfg: dict) -> float:
    return float(cfg.get("interval_grace_hours", DEFAULT_GRACE_HOURS))


def seconds_until_strict(last_ts: float, interval_days: float, now: float) -> float | None:
    """Seconds until the strict interval. Negative means already overdue."""
    if not last_ts:
        return None
    return float(interval_days) * 86400 - (now - float(last_ts))


def rotation_due(
    last_ts: float,
    interval_days: float,
    now: float,
    grace_hours: float = DEFAULT_GRACE_HOURS,
) -> bool:
    """True when elapsed time has reached interval_days minus grace_hours.

    last_ts of 0 / missing means there has never been a success, so it is due.
    """
    if not last_ts:
        return True
    remain = seconds_until_strict(last_ts, interval_days, now)
    return remain is not None and remain <= float(grace_hours) * 3600


def skip_should_notify(
    last_ts: float,
    interval_days: float,
    now: float,
    grace_hours: float = DEFAULT_GRACE_HOURS,
    within_hours: float = SKIP_NOTIFY_WITHIN_HOURS,
) -> bool:
    """A not-due result close enough that waiting until the next morning slips the cycle."""
    if rotation_due(last_ts, interval_days, now, grace_hours):
        return False
    remain = seconds_until_strict(last_ts, interval_days, now)
    if remain is None:
        return False
    return remain <= float(within_hours) * 3600


def report_path() -> Path:
    return STATE_DIR / REPORT_NAME


def record_rotation(ch: str, clip: str, at_iso: str) -> None:
    path = report_path()
    data = load_json(path, {})
    if not isinstance(data, dict):
        data = {}
    data[ch] = {"at": at_iso, "clip": clip}
    save_json(path, data)
    publish_weekly_line(format_weekly_visual_line(load_weekly_report()))


def load_weekly_report() -> dict:
    """Success lines for the weekly report.

    Prefers last_success_report.json and fills a missing channel from that
    channel's state file, so the line exists before the next rotation.
    """
    report = load_json(report_path(), {})
    if not isinstance(report, dict):
        report = {}
    for ch in ("ch1", "ch2"):
        row = report.get(ch) or {}
        if isinstance(row, dict) and row.get("clip"):
            continue
        state = load_json(STATE_DIR / f"{ch}.json", {})
        if isinstance(state, dict) and state.get("last_clip"):
            at = state.get("last_success_ts")
            at_iso = datetime.fromtimestamp(float(at), timezone.utc).isoformat() if at else "?"
            report[ch] = {"at": at_iso, "clip": state["last_clip"]}
    return report


def format_weekly_visual_line(report: dict) -> str:
    """One line for the weekly status report. Success only; no alert text."""
    parts = []
    report = report if isinstance(report, dict) else {}
    for ch in ("ch1", "ch2"):
        row = report.get(ch) or {}
        if not isinstance(row, dict):
            row = {}
        clip = row.get("clip")
        if clip:
            parts.append(f"{ch} {row.get('at', '?')} {clip}")
        else:
            parts.append(f"{ch} none")
    return "visual " + "; ".join(parts)


def publish_weekly_line(line: str) -> bool:
    """Write the one weekly line where the orca-control batch can read it."""
    path = SHARED_REPORT_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.error("visual weekly report publish failed: %s", type(e).__name__)
        return False
    try:
        path.parent.chmod(0o755)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(line + "\n", encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        os.chmod(path, 0o644)
    except OSError as e:
        log.error("visual weekly report publish failed: %s", type(e).__name__)
        return False
    return True


def load_discord_webhook() -> str:
    """Same source as ops/watchdog.sh. The URL is never logged."""
    url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if url:
        return url
    env_path = Path.home() / "clawd" / ".env"
    try:
        text = env_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        if line.startswith("DISCORD_WEBHOOK_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def failure_message(ch: str, exc: BaseException) -> str:
    detail = f"{type(exc).__name__}: {exc}"
    if len(detail) > 300:
        detail = detail[:300] + "…"
    return f"🚨 **NICTIA Radio visual {ch}**: 入れ替えに失敗しました: {detail}"


def notify_discord(message: str, *, deliver: bool = True, urlopen=None) -> bool:
    """Post a failure or skip. Healthy successes do not call this.

    Returns True only when a webhook accepted the message. Never raises.
    """
    log.warning("%s", message)
    if not deliver:
        return False
    url = load_discord_webhook()
    if not url:
        log.error("visual notify: DISCORD_WEBHOOK_URL is unset; message stayed in the log only")
        return False
    opener = urlopen or urllib.request.urlopen
    payload = json.dumps({"content": message[:1900]}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "aoi-visual-rotation/1.0"},
    )
    try:
        with opener(req, timeout=10) as resp:
            resp.read()
        return True
    except Exception as e:  # webhook outage must not hide the rotation result
        log.error("visual notify failed: %s", type(e).__name__)
        return False


def ssh(host: str, cmd: str, timeout: int) -> str:
    res = subprocess.run(["ssh", *SSH_OPTS, host, cmd], capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(f"ssh failed rc={res.returncode}: {res.stderr.strip()[-500:]}")
    return res.stdout


def channel_clip_seconds(cfg: dict, ccfg: dict | None = None) -> int:
    ccfg = ccfg or {}
    return int(ccfg.get("clip_seconds", cfg["clip_seconds"]))


def channel_max_clips(cfg: dict, ccfg: dict | None = None) -> int:
    ccfg = ccfg or {}
    return int(ccfg.get("max_rotation_clips", cfg["max_rotation_clips"]))


def build_vf(cfg: dict, ccfg: dict | None = None) -> str:
    """Ken Burns loop. Default motion is one slow elliptical period (seamless).

    Channel overrides (optional under ccfg['motion'] / ccfg['post_vf']):
      zoom_base, zoom_amp, pan_x, pan_y — smaller = smoother / less twitchy
    Avoid 2× Y frequency (old zigzag). Keep x/y on the same 2π period.
    """
    ccfg = ccfg or {}
    motion = {**(cfg.get("motion") or {}), **(ccfg.get("motion") or {})}
    n = channel_clip_seconds(cfg, ccfg) * int(cfg["fps"])
    z0 = float(motion.get("zoom_base", 1.02))
    za = float(motion.get("zoom_amp", 0.03))
    px = float(motion.get("pan_x", 0.008))
    py = float(motion.get("pan_y", 0.005))
    # one full period on both axes (phase-offset Y) -> smooth oval, loop-seamless
    z = f"{z0}+{za}*(1-cos(2*PI*on/{n}))/2"
    x = f"(iw-iw/zoom)/2+iw*{px}*sin(2*PI*on/{n})"
    y = f"(ih-ih/zoom)/2+ih*{py}*sin(2*PI*on/{n}+PI/2)"
    chain = [
        "scale=3840:-2:flags=lanczos",
        f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s=1280x720:fps={cfg['fps']}",
    ]
    post = ccfg.get("post_vf") or cfg.get("post_vf")
    if post:
        chain.append(str(post).strip().strip(","))
    chain.append("format=yuv420p")
    return ",".join(chain)


def generate_clip(
    cfg: dict,
    ch: str,
    prompt: str,
    seed: int,
    stem: str,
    ccfg: dict | None = None,
) -> tuple[str, str]:
    """Run generation + encode on the Mac. Returns (remote mp4 path, sha256)."""
    ccfg = ccfg or {}
    host, wd, img = cfg["mac_host"], cfg["remote_workdir"], cfg["image"]
    seconds = channel_clip_seconds(cfg, ccfg)
    n = seconds * int(cfg["fps"])
    prompt_txt = full_prompt(cfg, ccfg, prompt)
    png, mp4 = f"{stem}.png", f"{stem}.mp4"
    q = shlex.quote
    script = " && ".join([
        f"export PATH={q(cfg['remote_path'])}",
        f"mkdir -p {q(wd)}",
        f"cd {q(wd)}",
        f"{q(img['command'])} --prompt {q(prompt_txt)} --width {int(img['width'])} --height {int(img['height'])}"
        f" --steps {int(img['steps'])} --seed {int(seed)} -q {int(img['quantize'])} --output {q(png)} >/dev/null 2>&1",
        f"ffmpeg -v error -y -loop 1 -framerate {int(cfg['fps'])} -i {q(png)} -frames:v {n} -vf {q(build_vf(cfg, ccfg))}"
        f" -c:v libx264 -crf {int(cfg['crf'])} -r {int(cfg['fps'])} -an -movflags +faststart {q(mp4)}",
        f"rm -f {q(png)}",
        f"ffprobe -v error -show_entries stream=codec_type,width,height:format=duration -of json {q(mp4)}",
        f"echo '@@SHA@@' $(shasum -a 256 {q(mp4)} | cut -d' ' -f1) $(stat -f %z {q(mp4)})",
    ])
    out = ssh(host, script, timeout=1800)
    probe_txt, _, tail = out.partition("@@SHA@@")
    sha, size = tail.split()
    validate_clip(cfg, json.loads(probe_txt), seconds, int(size))
    return f"{wd}/{mp4}", sha


def validate_clip(cfg: dict, probe: dict, seconds: int, size: int) -> None:
    """Shared output contract for every backend: 1280x720 video-only, exact length, size cap."""
    streams = probe.get("streams", [])
    dur = float(probe.get("format", {}).get("duration", 0))
    if [s.get("codec_type") for s in streams] != ["video"]:
        raise RuntimeError(f"unexpected streams: {streams}")
    if (streams[0].get("width"), streams[0].get("height")) != (1280, 720):
        raise RuntimeError(f"unexpected size: {streams[0]}")
    if abs(dur - seconds) > 1:
        raise RuntimeError(f"unexpected duration: {dur}")
    if int(size) > int(cfg["max_clip_bytes"]):
        raise RuntimeError(f"clip too large: {size} bytes")


def full_prompt(cfg: dict, ccfg: dict, prompt: str) -> str:
    style = ccfg.get("style_suffix") or cfg.get("style_suffix", "")
    return f"{prompt}, {style}" if style else prompt


def backend_of(cfg: dict) -> str:
    b = cfg.get("backend", "macbook")
    if b not in BACKENDS:
        raise ValueError(f"unknown backend {b!r} (expected one of {BACKENDS})")
    return b


def produce_clip(
    cfg: dict, ch: str, prompt: str, seed: int, stem: str, ccfg: dict, video_dir: Path
) -> tuple[Path, str]:
    """Generate one clip with the configured backend and install it into video_dir."""
    if backend_of(cfg) == "comfy_cloud":
        import comfy_cloud  # stdlib-only sibling module

        work = Path(cfg["comfy_cloud"].get("work_dir") or STATE_DIR / "comfy-work").expanduser()
        return comfy_cloud.produce_clip(
            cfg,
            ccfg,
            full_prompt(cfg, ccfg, prompt),
            seed,
            stem,
            video_dir,
            work,
            build_vf=build_vf,
            validate=lambda probe, secs, size: validate_clip(cfg, probe, secs, size),
            seconds=channel_clip_seconds(cfg, ccfg),
        )
    remote, sha = generate_clip(cfg, ch, prompt, seed, stem, ccfg)
    return fetch_clip(cfg, remote, sha, video_dir, f"{stem}.mp4"), sha


def fetch_clip(cfg: dict, remote: str, sha: str, video_dir: Path, name: str) -> Path:
    part = video_dir / f".{name}.part"  # dotfile + .part: invisible to the broadcaster
    final = video_dir / name
    try:
        subprocess.run(["scp", "-q", *SSH_OPTS, f"{cfg['mac_host']}:{remote}", str(part)],
                       check=True, timeout=600)
        got = hashlib.sha256(part.read_bytes()).hexdigest()
        if got != sha:
            raise RuntimeError("sha256 mismatch after transfer")
        part.chmod(0o644)
        part.replace(final)
    finally:
        part.unlink(missing_ok=True)
    ssh(cfg["mac_host"], f"rm -f {shlex.quote(remote)}", timeout=60)
    return final


def retired_dir(video_dir: Path) -> Path:
    return video_dir.parent / RETIRED_DIRNAME


def retire_old(video_dir: Path, keep: int, dry_run: bool, protect: str | None = None) -> list[str]:
    """Move the oldest *.mp4 (any name) to video-retired/ until count <= keep.

    Never deletes. `protect` (the clip just installed) is never retired.
    """
    clips = sorted((p for p in video_dir.glob("*.mp4") if p.is_file() and p.name != protect),
                   key=lambda p: (p.stat().st_mtime, p.name))
    total = len(clips) + (1 if protect and (video_dir / protect).is_file() else 0)
    excess = total - keep if keep > 0 else 0
    victims = clips[:excess] if excess > 0 else []
    if victims and not dry_run:
        dest = retired_dir(video_dir)
        dest.mkdir(parents=True, exist_ok=True)
        for p in victims:
            target = dest / p.name
            if target.exists():
                target = dest / f"{p.stem}.{int(time.time())}{p.suffix}"
            p.rename(target)
    return [p.name for p in victims]


def _mp4_count(video_dir: Path) -> int:
    """All playable clips (rot_* and week_* / manual). Streamer plays every *.mp4."""
    if not video_dir.is_dir():
        return 0
    return sum(1 for p in video_dir.glob("*.mp4") if p.is_file())


def _rot_count(video_dir: Path) -> int:
    if not video_dir.is_dir():
        return 0
    return sum(1 for p in video_dir.glob(f"{ROT_PREFIX}*.mp4") if p.is_file())


def _generate_one(
    cfg: dict,
    ch: str,
    ccfg: dict,
    state: dict,
    state_path: Path,
    video_dir: Path,
    keep: int,
    dry_run: bool,
) -> None:
    prompts = ccfg["prompts"]
    idx = int(state.get("next_prompt", 0)) % len(prompts)
    seed = random.randint(1, 2**31 - 1)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M")
    stem = f"{ROT_PREFIX}{ch}_{stamp}_p{idx}_s{seed}"
    have = _mp4_count(video_dir)
    log.info(
        "%s: generating prompt #%d seed=%d -> %s.mp4%s (mp4=%d)",
        ch,
        idx,
        seed,
        stem,
        " (dry-run)" if dry_run else "",
        have,
    )
    if dry_run:
        # simulate: one new clip + current set, oldest moved to video-retired/
        would = retire_old(video_dir, max(keep - 1, 0), True)
        log.info("%s: would move to %s/ after install (keep=%d): %s", ch, RETIRED_DIRNAME, keep, would)
        return
    final, sha = produce_clip(cfg, ch, prompts[idx], seed, stem, ccfg, video_dir)
    log.info("%s: installed %s (%d bytes, sha256=%s)", ch, final.name, final.stat().st_size, sha[:12])
    # Replace-when-full: move oldest clips (any name) to video-retired/; never delete.
    retired = retire_old(video_dir, keep, False, protect=final.name)
    if retired:
        log.info("%s: moved to %s/: %s", ch, RETIRED_DIRNAME, retired)
    at = datetime.now(timezone.utc).isoformat()
    state.update(last_success_ts=time.time(), next_prompt=idx + 1, last_clip=final.name)
    save_json(state_path, state)
    record_rotation(ch, final.name, at)


def run_channel(
    cfg: dict,
    ch: str,
    ccfg: dict,
    force: bool,
    dry_run: bool,
    fill_to_max: bool = False,
    alert_skips: bool = False,
) -> None:
    state_path = STATE_DIR / f"{ch}.json"
    state = load_json(state_path, {})
    last = state.get("last_success_ts", 0)
    now = time.time()
    grace = grace_hours_of(cfg)
    due = rotation_due(last, float(cfg["interval_days"]), now, grace)
    video_dir = Path(ccfg["video_dir"])
    keep = channel_max_clips(cfg, ccfg)
    have = _mp4_count(video_dir)
    nrot = _rot_count(video_dir)
    need_fill = fill_to_max and have < keep

    # Over the cap (e.g. max lowered): trim to keep without generating.
    if have > keep:
        moved = retire_old(video_dir, keep, dry_run)
        log.info("%s: over cap (mp4=%d/%d); %s %s/: %s", ch, have, keep,
                 "would move to" if dry_run else "moved to", RETIRED_DIRNAME, moved)
        have = _mp4_count(video_dir) if not dry_run else keep

    if not (due or force or need_fill):
        log.info(
            "%s: not due (last=%s, mp4=%d rot=%d/%d, grace_h=%s)",
            ch,
            datetime.fromtimestamp(last, timezone.utc).isoformat() if last else "never",
            have,
            nrot,
            keep,
            grace,
        )
        if alert_skips and skip_should_notify(last, float(cfg["interval_days"]), now, grace):
            remain = seconds_until_strict(last, float(cfg["interval_days"]), now) or 0
            notify_discord(
                f"⚠️ **NICTIA Radio visual {ch}**: 入れ替えを見送りました"
                f"（厳密な周期まであと {remain / 3600:.1f}h、許容余裕 {grace:.0f}h）。"
                "次の朝までこの周期は入りません。",
                deliver=not dry_run,
            )
        return

    if fill_to_max or need_fill:
        while _mp4_count(video_dir) < keep:
            _generate_one(cfg, ch, ccfg, state, state_path, video_dir, keep, dry_run)
            if dry_run:
                break
        log.info("%s: fill done (mp4=%d/%d)", ch, _mp4_count(video_dir), keep)
        return

    # Normal cadence / --force: one new rot_* clip; when full, the oldest clip
    # (any name) is moved to video-retired/ (replace-when-full).
    _generate_one(cfg, ch, ccfg, state, state_path, video_dir, keep, dry_run)


def check_backend(cfg: dict) -> int:
    if backend_of(cfg) != "comfy_cloud":
        log.info("check-backend: macbook backend has no preflight; use --dry-run")
        return 0
    import comfy_cloud

    try:
        problems = comfy_cloud.check_backend(cfg)
    except Exception as e:
        log.error("check-backend: %s", e)
        return 1
    for p in problems:
        log.error("check-backend: %s", p)
    if not problems:
        log.info("check-backend: ok (key accepted, workflow models available)")
    return 1 if problems else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--channel", action="append", help="limit to channel (repeatable)")
    ap.add_argument("--force", action="store_true", help="ignore interval_days")
    ap.add_argument(
        "--fill-to-max",
        action="store_true",
        help="generate rot_*.mp4 until total *.mp4 reaches max_rotation_clips",
    )
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--check-backend",
        action="store_true",
        help="free preflight of the configured backend (no generation), then exit",
    )
    args = ap.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(LOG_FILE), logging.StreamHandler(sys.stdout)],
    )
    cfg = load_json(CONFIG, None)
    log.info("backend: %s", backend_of(cfg))
    if args.check_backend:
        return check_backend(cfg)
    rc = 0
    # 週次の --fill-to-max は毎朝の見送りではない。--force は期限を無視して実行する。
    alert_skips = not args.fill_to_max and not args.force
    for ch, ccfg in cfg["channels"].items():
        if args.channel and ch not in args.channel:
            continue
        if not ccfg.get("enabled", True) or not ccfg.get("prompts"):
            continue
        try:
            run_channel(
                cfg, ch, ccfg, args.force, args.dry_run, args.fill_to_max, alert_skips=alert_skips
            )
        except Exception as e:  # keep other channels going; Mac may be asleep/offline
            log.error("%s: failed: %s", ch, e)
            notify_discord(failure_message(ch, e), deliver=not args.dry_run)
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
