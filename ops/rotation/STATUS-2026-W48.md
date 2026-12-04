# aoi-broadcasting 進捗 — 2026-W48

更新: 2026-11-27 11:05 JST

## 本番適用（完了）

| 項目 | 状態 |
|------|------|
| 公式 Suno MCP | 本番稼働（このスレッドから compose → MCP → ingest） |
| Ch1 カタログ | **45 / 60**（W48 充填はここで打ち切り） |
| Ch2 カタログ | **45 / 60**（同上） |
| Ch1/Ch2 コンテナ | healthy |
| クレジット残 | generate 多め / download は充填で消費。Visuals **0** |

## 金曜追いつき（2026-11-27）

11/25–26 の日次フィード欠落分と、Ch2 旧カタログ置換の遅れをこのスレッドから回収。

### Ch1 catch-up +10（QC pass のみ）

manifest: `ops/rotation/ch1-2026-W48-catchup.json`

1. 湾岸ホテルの朝 — `d9fbc455`
2. 二階席のシネマ — `3320b113`
3. カプセルの窓 — `3e2e4bcc`
4. 江の島オフシーズン — `45128385`
5. タクシー無線 — `fd343552`（take B。A は終盤無音）
6. 閉店後のレコード屋 — `498dd10e`
7. 横断歩道 — `3cf82a65`
8. ビル風 — `dfef9552`
9. 湾岸PA — `a8eff7b6`
10. 終電あと — `53f887de`

### Ch2 catch-up +9（QC pass のみ）

manifest: `ops/rotation/ch2-2026-W48-catchup.json`

1. Underwater City Lights — `7e9289ee`
2. Fog Harbor Pulse — `b8800715`
3. Glass Elevator Rain — `9af8323b`
4. Northern Library Hum — `82e52cf9`
5. Velvet Grid Morning — `d3277eab`
6. Slow Orbit Desk — `3f3024bd`
7. Pine Resin Night — `06e4295f`
8. Quiet Ferry Crossing — `981cb064`
9. Paper Lantern Drift — `699b5a3b`

Amber Subway Recess は原テイク・再生成とも vocal chops のため未配備。Ch2 最古層（2026-02: Parrots / Hey Gerald / Un Believer / 都会の蜃気楼 など）はまだ残っている。12月の週次で順に落ちる。

## W48 打ち切り → 12月計画

追いつきと 60 曲への即時充填は **停止**。次は `ops/rotation/PLAN-2026-12.md`。

- いま: 両 ch 45。これ以上は足さない
- W49: 休止
- **W50 月曜 12/7**: 週次 +10 再開（厳しい QC）

### Ch2 W48 配備曲（QC pass のみ）

1. Rainy Window Deep Focus 01 — `26e6adb7`
2. Midnight Desk Glow 02 — `b9478895`
3. Liquid Light Tunnel 03 A/B — `37fb3f26` / `285577e1`
4. Soft Reese Horizon 04 — `d8916e0f`
5. Study Lamp Ambience 05 — `fb4210f8`
6. Floating Pad Drift 06 — `662c2e28`
7. Blue Hour Commute 07 — `0e3370cf`
8. Quiet Server Room Pulse 08 — `00e8ee52`
9. Lucid Rolling Dawn 10 — `31864fe6`

QC で落ちたテイク（ボーカル / neurofunk）は配備せず。manifest: `ops/rotation/ch2-2026-W48.json`

### 残作業ランブック

手順の正本: [`RUNBOOK-remaining.md`](RUNBOOK-remaining.md)

| 項目 | 誰 | 次のアクション |
|------|-----|----------------|
| YouTube メタ Ch2 | **shugo** | **完了**（`.env.ch2` + ch2 healthy） |
| Ch1 週次 +10 | Cursor/orca | **完了**（+10 配備・40・healthy） |
| 動画 V2–V5 | agy gemini-3.8-flash-high → docker 圧縮配備 | **V2–V4 完了**（Imagen 静止画＋カメラドリフト60sループ。Veo 直結ではない） |

## 動画マイルストーン（並行）

Suno Visual は使わない（Visuals クレジット 0）。Antigravity / Gemini → `deploy_video.sh`。

| # | マイルストーン | 状態 |
|---|---------------|------|
| V0 | 圧縮仕様 + `deploy_video.sh` | **完了** |
| V1 | 現行ループ配信中 | **完了** |
| V2 | Ch1 新ループ生成 | **ブリーフ用意** → `drafts/video-briefs/ch1-2026-W48.md` |
| V3 | Ch2 新ループ生成 | **ブリーフ用意** → `drafts/video-briefs/ch2-2026-W48.md` |
| V4 | 圧縮・差し替え・restart | 素材 mp4 待ち（shugo で `deploy_video.sh`） |
| V5 | 週次に映像差し替えを固定 | ランブック C 節の週次 4 手順 |

完成定義: V2+V3 素材が V4 で両チャンネルに入り、V5 の週次型で差し替え可能であること。

## 自動運用パイプライン成熟度

1. Prompt Composer / 語彙 — 完了
2. MCP 生成 → wait → listen QC → download → deploy → prune40 — **Ch2 W48 で本番実証**
3. 配備後 `chmod 644`（コンテナ uid 10001 読取）— deploy_tracks + **suno_feed 追加直後**に反映済み
4. 無人ドリップ — **稼働中**（`aoi-suno-feed.timer` / `aoi-visual-rotation.timer`）。feed は追加後 catalog≤40 prune、rotation は `--fill-to-max` 対応
5. 週次セーフティネット — **`aoi-weekly-pipeline.timer`**（月曜 03:15: prune40 + visual fill）。+10 バッチは従来どおり `weekly_batch.sh` + Cursor MCP
6. 映像週次 — 自動枠は `rot_*.mp4`（max 4）。手動/agy 素材は `deploy_video.sh` で差し替え可能

詳細: [`ops/automation/README.md`](../automation/README.md)
