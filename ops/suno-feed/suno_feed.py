#!/usr/bin/env python3
"""Suno公式MCP経由で各チャンネルへ定期的に新曲を追加する。

- 設定: config.json（プロンプト・間隔・曲数・対象チャンネルを変更可能）
- 状態: state/state.json（チャンネルごとの最終追加日時・履歴）、state/specs/（生成した曲仕様）
- prompt_mode=custom:
    phase1: ツール無しの `claude -p` が custom ブロック（ブリーフ・パレット・構成・
            templates/<ch>_example.txt）から title/style/lyrics(SONG_PROMPT形式) を作詞・設計
            → Python で長さ・必須セクション・禁止語・タイトル重複を検証（失敗時は理由を返して再生成）
    phase2: suno ツールだけ許可した `claude -p` が audio-create→wait→1曲選択→download
  phase1 が規定回数失敗したら mode(description/style) の固定プロンプトへフォールバック
- 取得したWAVは同一FS上の一時ファイルに書いてから rename（配信側は *.wav のみ拾う）
- ログに署名付きURLや認証情報は出さない

usage: suno_feed.py [--channel ch1] [--force] [--dry-run]
  --dry-run: phase1（作詞・設計）のみ実行して仕様を表示。Suno は呼ばない

意図した曲の正本は Cursor の aoi-broadcasting スレッド（公式 suno MCP + ingest_clip.py）。
このスクリプトは shugo systemd のバックアップドリップ用。
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import random
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "config.json"
STATE_DIR = BASE / "state"
STATE = STATE_DIR / "state.json"
SPEC_DIR = STATE_DIR / "specs"
TEMPLATES = BASE / "templates"
LOG = BASE / "feed.log"
CLAUDE = shutil.which("claude") or "/usr/local/bin/claude"
CLAUDE_TIMEOUT = 1500  # 生成待ち込み
AUTHOR_TIMEOUT = 420

STYLE_MAX, LYRICS_MAX, TITLE_MAX = 1000, 5000, 80
STYLE_TARGET = 700  # フッター込みで1000字以内に収める目安

ALLOWED_TOOLS = ",".join(
    f"mcp__suno__{t}"
    for t in (
        "account-usage",
        "audio-create",
        "audio-wait",
        "audio-retrieve",
        "audio-listen",
        "audio-listen-wait",
        "audio-download",
    )
)


def log(msg: str) -> None:
    line = f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def atomic_write(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def save_state(state: dict) -> None:
    atomic_write(STATE, state)


def is_due(ch_state: dict, interval_days: float, now: dt.datetime) -> bool:
    last = ch_state.get("last_success")
    if not last:
        return True
    # タイマーの揺らぎで1日ずれないよう1時間の余裕を持たせる
    return now - dt.datetime.fromisoformat(last) >= dt.timedelta(days=interval_days) - dt.timedelta(hours=1)


def safe_name(title: str) -> str:
    s = re.sub(r"[^\w\-ー一-龯ぁ-んァ-ヶ ]+", "", title, flags=re.UNICODE).strip()
    s = re.sub(r"\s+", "_", s)
    return (s or "untitled")[:60]


def extract_json(out: str) -> dict:
    """出力から最後のJSONオブジェクトを取り出す（```json フェンスも許容）。"""
    out = re.sub(r"```(?:json)?", "", out)
    for cand in reversed(out.splitlines()):
        cand = cand.strip()
        if cand.startswith("{") and cand.endswith("}"):
            try:
                return json.loads(cand)
            except json.JSONDecodeError:
                break
    start, end = out.find("{"), out.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no json in output")
    return json.loads(out[start : end + 1])


# ---------------------------------------------------------------- phase 1: 作詞・設計


def footer_parts(cfg: dict) -> tuple[str, str]:
    """(style に足す文字列, lyrics に足す文字列)"""
    ft = cfg.get("footer") or {}
    text = (ft.get("text") or "").strip()
    if not text:
        return "", ""
    return ("\n" + text if ft.get("append_to_style") else ""), ("\n\n" + text if ft.get("append_to_lyrics") else "")


def vocal_gender_of(option: str) -> str | None:
    o = option.lower()
    if "duet" in o or "no vocals" in o or "wordless" in o or "'ooh'" in o:
        return None
    if "female" in o:
        return "female"
    if "male" in o:
        return "male"
    return None


def pick_ingredients(cfg: dict, rng: random.Random) -> dict:
    c = cfg["custom"]
    lo, hi = c.get("tempo_bpm", [100, 120])
    picks = {
        "tempo_bpm": rng.randint(int(lo), int(hi)),
        "groove": rng.choice(c["groove_options"]),
        "vocal": rng.choice(c["vocal_options"]),
    }
    for k, opts in c["palette"].items():
        if k in ("fx",):
            picks[k] = rng.sample(opts, min(2, len(opts)))
        else:
            picks[k] = rng.choice(opts)
    return picks


def build_author_prompt(ch: str, cfg: dict, picks: dict, recent_titles: list[str], feedback: str) -> str:
    c = cfg["custom"]
    instrumental = bool(cfg.get("instrumental"))
    style_suffix, lyrics_suffix = footer_parts(cfg)
    style_budget = min(STYLE_TARGET, STYLE_MAX - len(style_suffix))
    lyrics_budget = LYRICS_MAX - len(lyrics_suffix) - 100
    example_path = TEMPLATES / c.get("example_file", f"{ch}_example.txt")
    example = example_path.read_text(encoding="utf-8") if example_path.exists() else ""
    sections = "\n".join(f"- [{name}: {bars} bars, ...]" for name, bars in c["structure"])
    roles = ", ".join(c["role_keys"])
    if instrumental:
        lyric_rule = (
            "This is an INSTRUMENTAL track. Under each section tag write ONLY bracketed tag lines such as "
            "[Instrumental] and one short bracketed arrangement cue (e.g. [Rhodes chords, filtered break fading in]). "
            "NEVER write any unbracketed line, sung words, or onomatopoeia lines. End the last section with [End]."
        )
    else:
        vs = ", ".join(c.get("vocal_sections", []))
        lyric_rule = (
            f"Write ORIGINAL lyrics under each section tag. Sections with sung lyrics: {vs}. INTRO/OUTRO may carry short ad-libs. "
            f"Lyrics language and style: {c['lyrics_language']} The chorus should contain the song title or its key phrase. "
            "Never quote or paraphrase existing songs."
        )
    neg = cfg.get("negative_style", "")
    avoid = ", ".join(recent_titles[-30:]) or "(none)"
    fb = f"\nYOUR PREVIOUS ATTEMPT WAS REJECTED. Fix these problems:\n{feedback}\n" if feedback else ""
    return f"""You are a senior music producer and lyricist writing a Suno song prompt for 24/7 radio channel {ch}.
Output ONLY one JSON object (no markdown, no commentary) with keys "title", "style", "lyrics".

GENRE BRIEF: {c['genre_brief']}

INGREDIENTS CHOSEN FOR THIS SONG (use all of them; you may add fitting detail):
{json.dumps(picks, ensure_ascii=False, indent=1)}

"title": an original, evocative title inspired by the theme (max 40 characters). Must NOT equal or closely resemble any of: {avoid}

"style": one comma-separated line, max {style_budget} characters, written like this example:
{c['style_example']}
Rules: start with "{picks['tempo_bpm']} BPM" and the genre (at most 4 genre terms) in the first words; then vocal description, drums, bass, keys/synths, guitar or texture, effects, mix, mood; name concrete instruments, playing techniques and effects units; end with a short "No ..." clause built from: {neg}
{"State clearly that it is instrumental (no lead vocal)." if instrumental else ""}
Never name real artists, bands, labels or songs. Never use these terms outside the final "No ..." clause: {", ".join(c.get('banned_terms', []))}

"lyrics": the full SONG_PROMPT document, max {lyrics_budget} characters, in EXACTLY the format of the reference below:
<SONG_PROMPT> → <HEADER> (TITLE, STYLE, MOOD, TEMPO, INSTRUMENTATION{", INSTRUMENTAL" if instrumental else ""}) → <CORE-SOUND-ATTRIBUTES> (one [KEY: ...] line per instrument family, VOCALS, FX, MIX) → <STRUCTURE> → </SONG_PROMPT>.
STRUCTURE must contain these section tags, in this order, each as ONE bracketed line that includes the bar count and every role key ({roles}):
{sections}
Make each section's roles change meaningfully to create an arc (energy builds, breaks down, resolves). {lyric_rule}
Use the same title in [TITLE: ...] as in "title".

REFERENCE (format and depth only; do NOT copy its title, words or lines):
{example}
{fb}"""


def run_author(prompt: str, model: str) -> dict:
    cmd = [
        CLAUDE,
        "-p",
        prompt,
        "--tools",
        "",
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--no-session-persistence",
        "--output-format",
        "text",
    ]
    if model:
        cmd += ["--model", model]
    proc = subprocess.run(
        cmd, cwd=str(BASE), capture_output=True, text=True, timeout=AUTHOR_TIMEOUT, stdin=subprocess.DEVNULL
    )
    if proc.returncode != 0:
        raise RuntimeError(f"author exit={proc.returncode} stderr_tail={proc.stderr[-300:]!r}")
    return extract_json(proc.stdout)


def norm_title(t: str) -> str:
    return re.sub(r"[\s・\-_.,!?！？、。'\"]+", "", t).lower()


def validate_spec(spec: dict, cfg: dict, recent_titles: list[str]) -> list[str]:
    c = cfg["custom"]
    errs: list[str] = []
    title = str(spec.get("title") or "").strip()
    style = str(spec.get("style") or "").strip()
    lyrics = str(spec.get("lyrics") or "").strip()
    style_suffix, lyrics_suffix = footer_parts(cfg)
    if not title:
        errs.append("title is empty")
    elif len(title) > TITLE_MAX:
        errs.append(f"title too long ({len(title)} > {TITLE_MAX})")
    if norm_title(title) in {norm_title(t) for t in recent_titles}:
        errs.append(f"title '{title}' was used recently; choose a different title")
    if not style:
        errs.append("style is empty")
    elif len(style) + len(style_suffix) > STYLE_MAX:
        errs.append(f"style too long ({len(style)} chars); must be <= {STYLE_MAX - len(style_suffix)}")
    if len(lyrics) + len(lyrics_suffix) > LYRICS_MAX:
        errs.append(f"lyrics too long ({len(lyrics)} chars); must be <= {LYRICS_MAX - len(lyrics_suffix)}")
    if not (lyrics.startswith("<SONG_PROMPT>") and lyrics.endswith("</SONG_PROMPT>")):
        errs.append("lyrics must start with <SONG_PROMPT> and end with </SONG_PROMPT>")
    for tag in ("<HEADER>", "</HEADER>", "<CORE-SOUND-ATTRIBUTES>", "</CORE-SOUND-ATTRIBUTES>", "<STRUCTURE>", "</STRUCTURE>"):
        if tag not in lyrics:
            errs.append(f"missing {tag}")
    # セクションの順序・ロールキー
    pos = -1
    for name, _bars in c["structure"]:
        m = re.search(r"^\[" + re.escape(name) + r":[^\n]*\]$", lyrics, flags=re.M)
        if not m:
            errs.append(f"missing section tag line [{name}: ...]")
            continue
        if m.start() < pos:
            errs.append(f"section {name} is out of order")
        pos = m.start()
        missing = [k for k in c["role_keys"] if k + ":" not in m.group(0)]
        if missing:
            errs.append(f"section {name} lacks {', '.join(missing)}")
    # 禁止語は style の肯定部分（最後の "No ..." 句より前）だけを見る
    no_clauses = list(re.finditer(r",\s*no\s", style, flags=re.I))
    positive = (style[: no_clauses[-1].start()] if no_clauses else style).lower()
    hits = [b for b in c.get("banned_terms", []) if b.lower() in positive]
    if hits:
        errs.append(f"banned terms in style (outside the final 'No ...' clause): {', '.join(hits)}")
    m = re.search(r"<STRUCTURE>(.*)</STRUCTURE>", lyrics, flags=re.S)
    body = m.group(1) if m else ""
    if cfg.get("instrumental"):
        bad = [ln for ln in body.splitlines() if ln.strip() and not (ln.strip().startswith("[") and ln.strip().endswith("]"))]
        if bad:
            errs.append(f"instrumental: unbracketed lines not allowed (e.g. {bad[0][:40]!r})")
    else:
        for name in c.get("vocal_sections", []):
            sm = re.search(r"^\[" + re.escape(name) + r":[^\n]*\]\n(.*?)(?=^\[|\Z)", body, flags=re.M | re.S)
            lines = [ln for ln in (sm.group(1).splitlines() if sm else []) if ln.strip() and not ln.strip().startswith("[")]
            if not lines:
                errs.append(f"vocal section {name} has no lyric lines")
    return errs


def generate_song_spec(ch: str, cfg: dict, recent_titles: list[str], rng: random.Random) -> dict:
    picks = pick_ingredients(cfg, rng)
    feedback = ""
    tries = 1 + int(cfg.get("author_retries", 2))
    last_errs: list[str] = []
    for i in range(tries):
        try:
            spec = run_author(build_author_prompt(ch, cfg, picks, recent_titles, feedback), cfg.get("author_model", ""))
        except Exception as e:  # noqa: BLE001
            last_errs = [f"{type(e).__name__}: {str(e)[:200]}"]
            log(f"[{ch}] author attempt {i + 1}/{tries} failed: {last_errs[0]}")
            continue
        errs = validate_spec(spec, cfg, recent_titles)
        if not errs:
            spec = {k: str(spec[k]).strip() for k in ("title", "style", "lyrics")}
            spec["picks"] = picks
            if not cfg.get("instrumental"):
                spec["vocal_gender"] = vocal_gender_of(picks["vocal"]) or ""
            log(f"[{ch}] author ok attempt={i + 1} title={spec['title']!r} style={len(spec['style'])}c lyrics={len(spec['lyrics'])}c")
            return spec
        last_errs = errs
        feedback = "\n".join(f"- {e}" for e in errs)
        log(f"[{ch}] author attempt {i + 1}/{tries} rejected: {'; '.join(errs)[:300]}")
    raise RuntimeError(f"author failed after {tries} attempts: {'; '.join(last_errs)[:300]}")


# ---------------------------------------------------------------- phase 2: Suno 生成


def create_args_custom(cfg: dict, spec: dict, idem: str) -> dict:
    style_suffix, lyrics_suffix = footer_parts(cfg)
    args = {
        "title": spec["title"],
        "style": spec["style"] + style_suffix,
        "lyrics": spec["lyrics"] + lyrics_suffix,
        "instrumental": bool(cfg.get("instrumental", False)),
        "idempotency_key": idem,
    }
    if cfg.get("negative_style"):
        args["negative_style"] = cfg["negative_style"]
    gender = spec["vocal_gender"] if "vocal_gender" in spec else ("" if cfg.get("instrumental") else cfg.get("vocal_gender", ""))
    if gender and not cfg.get("instrumental"):
        args["vocal_gender"] = gender
    for k in ("duration", "model"):
        if cfg.get(k):
            args[k] = cfg[k]
    if cfg.get("controls"):
        args["controls"] = cfg["controls"]
    return args


def create_args_simple(cfg: dict, idem: str) -> dict:
    # Sunoは style と description の同時指定不可。mode で片方だけ送る
    mode = cfg.get("mode", "style")
    args = {mode: cfg[mode], "instrumental": bool(cfg.get("instrumental", False)), "idempotency_key": idem}
    for k in ("negative_style", "vocal_gender", "duration", "model"):
        if k == "negative_style" and mode != "style":
            continue  # styleと対になる項目。descriptionモードでは送らない
        if k == "vocal_gender" and cfg.get("instrumental"):
            continue
        if cfg.get(k):
            args[k] = cfg[k]
    if cfg.get("controls"):
        args["controls"] = cfg["controls"]
    return args


def build_prompt(ch: str, cfg: dict, create: dict) -> str:
    retry = ""
    if create.get("lyrics") and create.get("instrumental"):
        retry = (
            "   If and only if audio-create rejects the request because lyrics are not allowed with instrumental=true, "
            "call audio-create exactly once more with the same arguments but WITHOUT the lyrics field and with "
            f'idempotency_key="{create["idempotency_key"]}-nl".\n'
        )
    return f"""You are an unattended music-feed worker for 24/7 radio channel {ch}. Use only the suno tools.

1. Call account-usage. If downloads remaining < {cfg['min_downloads_reserve']}, stop and output {{"status":"skipped","reason":"download_reserve"}}.
2. Call audio-create exactly once with EXACTLY these arguments. Copy every string value verbatim, character for character, including line breaks, brackets and Japanese text. Do not shorten, translate, reformat or "fix" anything:
{json.dumps(create, ensure_ascii=False)}
{retry}3. Call audio-wait with all returned clip ids and until="complete".
4. Pick the ONE clip that best fits the requested style for long, non-fatiguing stream listening. You may use audio-listen on each clip to judge (no download needed). Prefer clips without abrupt endings, glitches or silence.
5. Call audio-download for ONLY the chosen clip with confirm=true and format="{cfg['format']}". Never download the other clip.
6. Final answer: output ONLY one line of JSON, no markdown:
{{"status":"ok","clip_id":"...","title":"...","download_url":"...","reason":"short reason for choice"}}
On any failure output {{"status":"error","reason":"..."}}."""


def _suno_mcp_config_path() -> Path:
    claude_json = Path.home() / ".claude.json"
    suno_cfg = {"type": "http", "url": "https://api.suno.com/mcp"}
    if claude_json.exists():
        data = load_json(claude_json, {})
        if isinstance(data, dict):
            found = (data.get("mcpServers") or {}).get("suno")
            if isinstance(found, dict) and found:
                suno_cfg = found
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    cfg_path = STATE_DIR / "suno-mcp.json"
    atomic_write(cfg_path, {"mcpServers": {"suno": suno_cfg}})
    os.chmod(cfg_path, 0o600)
    return cfg_path


def run_claude(prompt: str) -> dict:
    mcp_cfg = _suno_mcp_config_path()
    proc = subprocess.run(
        [
            CLAUDE,
            "-p",
            prompt,
            "--tools",
            "",
            "--allowedTools",
            ALLOWED_TOOLS,
            "--strict-mcp-config",
            "--mcp-config",
            str(mcp_cfg),
            "--setting-sources",
            "",
            "--no-session-persistence",
            "--max-turns",
            "16",
            "--output-format",
            "text",
        ],
        cwd=str(BASE),
        capture_output=True,
        text=True,
        timeout=CLAUDE_TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"claude exit={proc.returncode} stderr_tail={proc.stderr[-300:]!r}")
    try:
        return extract_json(proc.stdout.strip())
    except ValueError as e:
        raise RuntimeError(f"claude no-json stderr_tail={proc.stderr[-300:]!r}") from e


def fetch(url: str, dest_dir: Path, final_name: str) -> Path:
    tmp = dest_dir / f".{final_name}.part"
    if not isinstance(url, str) or not url.startswith("https://"):
        raise RuntimeError("download_url missing or not https (redacted)")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "aoi-suno-feed/1.0"})
        with urllib.request.urlopen(req, timeout=300) as r, tmp.open("wb") as f:
            shutil.copyfileobj(r, f)
    except Exception as e:  # noqa: BLE001  署名付きURLをログに出さない
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"download failed: {type(e).__name__} (url redacted)") from None
    size = tmp.stat().st_size
    with tmp.open("rb") as f:
        head = f.read(12)
    if size < 1_000_000 or not (head.startswith(b"RIFF") or head[:3] == b"ID3" or head[:2] == b"\xff\xfb"):
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"downloaded file invalid size={size} head={head[:4]!r}")
    final = dest_dir / final_name
    os.chmod(tmp, 0o644)
    os.replace(tmp, final)
    return final


def recent_titles_of(ch_state: dict, n: int) -> list[str]:
    return [h["title"] for h in ch_state.get("history", []) if h.get("title")][-n:]


def prune_catalog(music_dir: Path, limit: int) -> list[str]:
    """Keep newest `limit` audio files by mtime; remove older ones (active catalog cap)."""
    if limit <= 0:
        return []
    exts = {".wav", ".flac", ".mp3"}
    tracks = [
        p for p in music_dir.iterdir()
        if p.is_file() and p.suffix.lower() in exts and not p.name.startswith(".")
    ]
    tracks.sort(key=lambda p: p.stat().st_mtime)
    overflow = len(tracks) - limit
    removed: list[str] = []
    for path in tracks[: max(0, overflow)]:
        try:
            path.unlink()
            removed.append(path.name)
        except OSError as e:
            log(f"prune WARN could not remove {path.name}: {e}")
    return removed


def process(ch: str, cfg: dict, state: dict, now: dt.datetime, dry: bool) -> None:
    music_dir = Path(cfg["music_dir"])
    if not dry:
        if not music_dir.is_dir():
            log(f"[{ch}] ERROR music_dir missing")
            return
        free_gb = shutil.disk_usage(music_dir).free / 1e9
        if free_gb < cfg["min_free_gb"]:
            log(f"[{ch}] SKIP low disk free={free_gb:.1f}GB")
            return
    ch_state = state.setdefault(ch, {})
    rng = random.Random()
    run_titles: list[str] = []
    added = 0
    for n in range(int(cfg["songs_per_run"])):
        idem = f"aoi-{ch}-{now:%Y%m%d}-{n}"
        recent = recent_titles_of(ch_state, int(cfg.get("avoid_recent_titles", 30))) + run_titles
        spec = None
        if cfg.get("prompt_mode", "custom") == "custom" and cfg.get("custom"):
            try:
                spec = generate_song_spec(ch, cfg, recent, rng)
            except Exception as e:  # noqa: BLE001
                log(f"[{ch}] WARN custom author failed, fallback to mode={cfg.get('mode')}: {str(e)[:200]}")
        create = create_args_custom(cfg, spec, idem) if spec else create_args_simple(cfg, idem)
        if spec:
            atomic_write(SPEC_DIR / f"{now:%Y%m%d-%H%M%S}_{ch}_{n}{'_dryrun' if dry else ''}.json", {"spec": spec, "create": create})
        if dry:
            log(f"[{ch}] DRY-RUN create args:\n{json.dumps(create, ensure_ascii=False, indent=1)}")
            if spec:
                run_titles.append(spec["title"])
            continue
        log(f"[{ch}] start idem={idem} mode={'custom' if spec else cfg.get('mode')}")
        res = run_claude(build_prompt(ch, cfg, create))
        if res.get("status") != "ok":
            log(f"[{ch}] {res.get('status')} reason={res.get('reason')}")
            break
        base_title = (spec or {}).get("title") or str(res.get("title") or "untitled")
        title = cfg.get("title_prefix", "") + base_title
        clip = re.sub(r"[^0-9a-zA-Z]", "", str(res.get("clip_id", "")))[:8] or "noid"
        ext = cfg["format"]
        name = f"suno_{now:%Y%m%d}_{safe_name(title)}_{clip}.{ext}"
        path = fetch(res["download_url"], music_dir, name)
        try:
            path.chmod(0o644)
        except OSError:
            pass
        log(f"[{ch}] added {path.name} ({path.stat().st_size/1e6:.1f}MB) reason={str(res.get('reason',''))[:120]}")
        added += 1
        ch_state["last_success"] = now.isoformat(timespec="seconds")
        ch_state.setdefault("history", []).append(
            {"at": ch_state["last_success"], "file": path.name, "clip_id": res.get("clip_id"), "title": base_title}
        )
        ch_state["history"] = ch_state["history"][-100:]
        save_state(state)
        if spec:
            run_titles.append(spec["title"])

    if not dry and added:
        limit = int(cfg.get("max_active_tracks", 60))
        removed = prune_catalog(music_dir, limit)
        if removed:
            log(f"[{ch}] pruned {len(removed)} -> active≤{limit}: {', '.join(removed[:8])}{'…' if len(removed) > 8 else ''}")
        else:
            log(f"[{ch}] catalog within limit ({limit})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", action="append")
    ap.add_argument("--force", action="store_true", help="間隔を無視して実行")
    ap.add_argument("--dry-run", action="store_true", help="作詞・設計(phase1)のみ。Sunoは呼ばない")
    a = ap.parse_args()

    STATE_DIR.mkdir(exist_ok=True)
    lock = open(STATE_DIR / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another run in progress; exit")
        return 0

    conf = load_json(CONFIG, None)
    state = load_json(STATE, {})
    now = dt.datetime.now()
    rc = 0
    for ch, chcfg in conf["channels"].items():
        if a.channel and ch not in a.channel:
            continue
        cfg = {**conf["defaults"], **chcfg}
        if not cfg.get("enabled", True):
            continue
        if not a.force and not is_due(state.get(ch, {}), float(cfg["interval_days"]), now):
            log(f"[{ch}] not due (last={state.get(ch, {}).get('last_success')})")
            continue
        try:
            process(ch, cfg, state, now, a.dry_run)
        except Exception as e:  # noqa: BLE001
            log(f"[{ch}] ERROR {type(e).__name__}: {str(e)[:300]}")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
