# 週次ローテーション & 配備

## 目標

| 項目 | Ch1 | Ch2 |
|------|-----|-----|
| 毎週追加 | 10（QC 厳選後。不合格は入れない） | 10（同左） |
| 毎週削除 | 上限超過分のみ、mtime 古い順 | 同左 |
| Active 上限 | **60** | **60** |
| 特記 | 90 分以内に同一曲再来しない | 約 6 週でカタログ全入れ替え |

平均曲長 ≈ 3.5–4 分想定 → 60 曲 ≈ 210–240 分/周。Ch1 の 90 分ユニークは十分満たす。40 から 60 へは、厳しい QC を通った曲だけを足して埋める（既存の良い曲は残す）。

## パス

```
/opt/suno-mcp/music_data/ch{1|2}/           # WAV
/opt/suno-mcp/music_data/ch{1|2}/video/     # ループ映像（差し替え）
```

命名:

```
YYYYMMDD_<slug>_<shortid>.wav
ch{N}_week_YYYYWww_compressed.mp4
```

## 週次手順

1. Prompt Composer で Style/Lyrics/Exclude × 10 を生成
2. 公式 Suno MCP（V6, Variety=0）で生成・QC
3. WAV ダウンロード → 上記ディレクトリへ配置
4. prune: `wav` 数が **60** を超えたら mtime 古い順に削除（対応 normalized キャッシュは配信側が掃除）
5. マニフェストを `ops/rotation/chN-YYYY-Www.json` に記録
6. 映像差し替え（[video.md](video.md)）
7. 必要なら `docker compose restart chN`（通常は music-change 検知で数分〜十数分で反映）

## 12月以降（計画運用）

正本: [`ops/rotation/PLAN-2026-12.md`](../rotation/PLAN-2026-12.md)

- 2026-11-27 で追いつき充填を停止。カタログは両 ch **45 / 60**
- 再開は W50 月曜（2026-12-07）。毎週このスレッドから +10（QC 厳選）
- 60 到達までは超過 prune なし。到達後は上限超過分のみ古い順
- 日次ドリップは 12 月オフ

## 2027年1月以降

正本: [`ops/rotation/PLAN-2027-01.md`](../rotation/PLAN-2027-01.md)。CH1 はローカル（ACE）の合格曲を先に入れ、Suno は 7 に足りない分だけ作る。CH2 は Suno 7 のまま。

## マニフェスト例

```json
{
  "channel": "ch1",
  "week": "2026-W48",
  "added": ["20261124_title_ab12.wav"],
  "removed": ["old_track.wav"],
  "active_count": 60,
  "notes": "citypop batch coastal-evening"
}
```
