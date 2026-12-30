#!/usr/bin/env python3
"""放送の記録（plays.jsonl）と視聴者数の記録（viewers.jsonl）から、曲ごとの人気を集計する。読むだけ。

usage: summarize.py state/ch2 --tracks 曲目ファイルのあるフォルダ [--since 2027-01-01] [--json]

見方
  差     その曲の間の人数 − 同じ1周の平均。時間帯や曜日による増減を除いて、曲どうしを比べるための値
  幅     差の誤差の目安（標準誤差の4倍）。15曲ほどを同時に比べるので、広めに取る
  増減   曲の終わりの人数 − 曲の始めの人数
  判定   112周（90分なら丸7日）に足りない間は「まだ判定できない」。足りていて、差が幅を超えれば「高い」「低い」、超えなければ「差は見えない」
"""
import argparse
import json
import sys
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, stdev

from record import parse

MIN_PLAYS = 112   # 判定に要る周の数。90分の収録で丸7日。10周では、差が無くても1〜3割で判定が付いた
MIN_COVER = 0.8   # 1周のうち、これだけ人数が取れていない周は比べない（取れた曲に偏るため）
WIDTH = 4         # 3 では、112周でも差の無いデータの2〜6%で判定が付いた。4 では800回で0回


def read(path):
    """壊れた行（書きかけなど）は飛ばす。(行, 飛ばした数)"""
    rows, broken = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            broken += 1
    return rows, broken


def load_tracks(folders):
    """動画の sha256 ごとの曲目。名前ではなく中身で結び付ける。"""
    found = {}
    for path in (p for f in folders for p in sorted(Path(f).glob("*.tracks.json"))):
        t = json.loads(path.read_text(encoding="utf-8"))
        found[t["sha256"]] = t
    return found


def place(samples, plays, tracks, delay=5):
    """人数の1件ずつに、流れていた曲を付ける。(結果, 付けられなかった理由の数)"""
    plays = sorted({r["t"]: r for r in plays}.values(), key=lambda r: parse(r["t"]))
    times = [parse(r["t"]) for r in plays]
    out, skipped = [], Counter()
    for at, viewers in samples:
        at -= timedelta(seconds=delay)
        i = bisect_right(times, at) - 1
        if i < 0 or plays[i]["event"] != "start":
            skipped["収録が流れていない"] += 1
            continue
        t = tracks.get(plays[i].get("sha256"))
        if not t:
            skipped[f"曲目が無い: {plays[i]['recording']}"] += 1
            continue
        lap, pos = divmod((at - times[i]).total_seconds(), t["period_s"])
        k = max(0, bisect_right([x["start_s"] for x in t["tracks"]], pos) - 1)
        out.append({"lap": (times[i], int(lap)), "need": t["period_s"] / 60 * MIN_COVER, "vol": t["vol"], "no": t["tracks"][k]["no"],
                    "title": t["tracks"][k]["title"], "at": at, "viewers": viewers})
    return out, skipped


def songs(placed):
    """曲ごとの値。(一覧, 比べられた周の数)"""
    laps = defaultdict(list)
    for r in placed:
        laps[r["lap"]].append(r)
    found, whole = defaultdict(list), 0
    for rows in laps.values():
        full = len(rows) >= rows[0]["need"]
        whole += full
        base, by = mean(r["viewers"] for r in rows), defaultdict(list)
        for r in sorted(rows, key=lambda r: r["at"]):
            by[(r["vol"], r["no"], r["title"])].append(r["viewers"])
        for key, v in by.items():
            found[key].append({"n": len(v), "sum": sum(v), "lift": mean(v) - base if full else None, "change": v[-1] - v[0] if len(v) > 1 else None})
    out = []
    for (vol, no, title), runs in found.items():
        lift, change = ([r[k] for r in runs if r[k] is not None] for k in ("lift", "change"))
        width = WIDTH * stdev(lift) / len(lift) ** 0.5 if len(lift) > 1 else None
        if len(lift) < MIN_PLAYS:
            verdict = "まだ判定できない"
        elif abs(mean(lift)) > width:
            verdict = "高い" if mean(lift) > 0 else "低い"
        else:
            verdict = "差は見えない"
        minutes = sum(r["n"] for r in runs)
        out.append({"vol": vol, "no": no, "title": title, "plays": len(lift), "minutes": minutes, "viewers": sum(r["sum"] for r in runs) / minutes,
                    "lift": mean(lift) if lift else None, "width": width, "change": mean(change) if change else None,
                    "verdict": verdict})
    return sorted(out, key=lambda s: (s["lift"] is None, -(s["lift"] or 0), s["vol"], s["no"])), whole


def main():
    p = argparse.ArgumentParser()
    p.add_argument("state", type=Path)
    p.add_argument("--tracks", type=Path, nargs="+", required=True)
    p.add_argument("--since", type=lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone(timedelta(hours=9))), help="日本時間の日付")
    p.add_argument("--video", help="配信の枠の ID。同じチャンネルに枠が2つ以上あるとき")
    p.add_argument("--delay", type=float, default=5, help="送信から視聴者に届くまでの秒数")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    (plays, b1), (rows, b2) = read(a.state / "plays.jsonl"), read(a.state / "viewers.jsonl")
    rows = [r for r in rows if not a.since or parse(r["t"]) >= a.since]
    live = [r for r in rows if r.get("video") and a.video in (None, r["video"])]
    if max(Counter(r["t"] for r in live).values(), default=0) > 1:
        sys.exit(f"同じ時刻に配信の枠が2つ以上ある。--video で1つ選ぶ: {', '.join(sorted({r['video'] for r in live}))}")
    # 配信中なのに人数の項目が無いのは、視聴者がいないとき。0 として数え、件数を出す
    placed, skipped = place([(parse(r["t"]), r["viewers"] or 0) for r in live], plays, load_tracks(a.tracks), a.delay)
    found, whole = songs(placed)
    facts = {"samples": len(placed), "full_laps": whole, "counted_as_zero": sum(r["viewers"] is None for r in live),
             "not_live": sum("error" not in r and not r.get("video") for r in rows), "errors": sum("error" in r for r in rows),
             "broken_lines": b1 + b2, "skipped": dict(skipped)}
    if a.json:
        print(json.dumps({**facts, "songs": found}, ensure_ascii=False, indent=1))
        return

    def f(x, s="+.2f"):
        return "-" if x is None else format(x, s)
    print("| 収録 | 曲 | 曲名 | 回数 | 分 | 平均の人数 | 差 | 幅 | 増減 | 判定 |\n|---|---|---|---|---|---|---|---|---|---|")
    for s in found:
        print(f"| #{s['vol']} | {s['no']} | {s['title']} | {s['plays']} | {s['minutes']} | {s['viewers']:.2f} | {f(s['lift'])} | {f(s['width'], '.2f')} | {f(s['change'])} | {s['verdict']} |")
    if whole < MIN_PLAYS:
        print(f"\nまだ判定できない: 比べられた周は {whole}。判定には {MIN_PLAYS} 周（90分の収録で丸7日）が要る。")
    print(f"\n使った人数の記録 {facts['samples']}件（うち人数の項目が無く 0 とした記録は、配信中の {facts['counted_as_zero']}件）、比べられた周 {whole}。"
          f"取得の失敗 {facts['errors']}件、配信の枠なし {facts['not_live']}件、壊れた行 {facts['broken_lines']}。")
    for why, n in skipped.items():
        print(f"使わなかった: {why} {n}件")


if __name__ == "__main__":
    main()
