# 残作業ランブック（誰が・何を・どの順で）

最終更新: 2026-11-27（12月計画は [`PLAN-2026-12.md`](PLAN-2026-12.md)）

役割分担の原則:

| 実行場所 | できること |
|----------|------------|
| **この Cursor スレッド（orca）** | 作詞・Style、公式 suno MCP 生成・厳しい QC・WAV、`ingest_clip.py` で配備・prune60。意図した曲の正本 |
| **shugo systemd** | バックアップの無人ドリップ（`claude -p`）。週次上限で止まることがある |
| **shugo ログイン（VPS）** | `/home/shugo/services/aoi-broadcasting` への書き込み、`.env.ch2` 更新、compose 実体の直接編集 |

---

## A. YouTube メタ（Ch2 Liquid DnB タイトル等）

**なぜ orca では不可か:** compose 実体が `/home/shugo/services/aoi-broadcasting` にあり、orca-control からホームディレクトリに入れない。

### 手順（shugo で 1 回）

```bash
# 1) SSH などで shugo になる
cd ~/services/aoi-broadcasting

# 2) .env.ch2 が無ければ作る（compose が env_file 参照している場合）
#    既存の ch2 用 env があればそのファイル名に合わせる
ls -la .env* docker-compose.yml

# 3) ※ orca リポジトリ配下は shugo から読めない（700）ので、
#    共有コピーを使う（~/services/aoi-broadcasting/ops-scripts/）
bash ~/services/aoi-broadcasting/ops-scripts/apply_ch2_metadata.sh
# 予備: bash /opt/suno-mcp/ops-scripts/apply_ch2_metadata.sh
```

適用される値（`ops/suno-v6/ch2-broadcast-metadata.env.example`）:

- Title: `NICTIA Radio CH2 — Liquid DnB Working BGM`
- Description: Liquid DnB working BGM の短文
- Tags: `nictia,liquid dnb,...`

### 確認

```bash
cd ~/services/aoi-broadcasting
grep YOUTUBE_BROADCAST_ .env.ch2
docker compose ps ch2
# YouTube Studio / ライブページでタイトル反映を確認
# （yt_go_live / watchdog がある場合は次の go-live サイクルで更新されることもある）
```

---

## B. Ch1 週次 +10（本生成バッチ）— 試験曲のみ済の続き

Ch2 W48 と同じパイプライン。週は `2026-W48`。

### 1. プロンプト 10 本（orca / Cursor 可）

```bash
cd /var/lib/orca-control/project/aoi-broadcasting
ops/suno-v6/scripts/weekly_batch.sh ch1 2026-W48 --compose-only
# → ops/rotation/drafts/ch1-2026-W48/prompts/
```

### 2. 日本語歌詞の仕上げ

- Prompt Composer / `japanese-lyrics.md` に従いハイブリッド表記
- 必要なら `normalize_japanese_lyrics.py`

### 3. Suno MCP で生成（Cursor + 公式 suno MCP）

- 各 `mcp-audio-create.json` で `audio-create`（1 コール = 2 曲）
- `audio-wait` → `audio-listen` で QC（シティポップ適合・歌の日本語）
- 合格 10 曲を選ぶ（ダメなら別テイク or 再生成）

### 4. WAV ダウンロード → 配備

```bash
# download は Cursor の suno MCP audio-download (format=wav, confirm=true)
# 保存先: ops/rotation/drafts/ch1-2026-W48/wav/

python3 ops/suno-v6/scripts/deploy_tracks.py \
  --channel ch1 \
  --src-dir ops/rotation/drafts/ch1-2026-W48/wav \
  --week 2026-W48 \
  --limit 60

docker restart aoi-broadcasting-ch1   # 正規化のため
```

### 5. 確認

- `find /opt/suno-mcp/music_data/ch1 -maxdepth 1 -iname '*.wav' | wc -l` → 60（充填中は 40–60）
- `docker inspect aoi-broadcasting-ch1 --format '{{.State.Health.Status}}'` → healthy

費用目安: 生成 5〜10 コール + WAV ダウンロード 7（2026-11-28 以降は週 +7/ch。月 60 枠・28 日リセット、[`PLAN-2026-12.md`](PLAN-2026-12.md)）。

---

## C. 動画 V2 → V5

| 段階 | 誰 | 何をする |
|------|-----|----------|
| **V2** | あなた / Antigravity・Gemini | Ch1 用ループ動画を生成（ブリーフ: `drafts/video-briefs/ch1-2026-W48.md`） |
| **V3** | 同上 | Ch2 用ループ動画を生成（`drafts/video-briefs/ch2-2026-W48.md`） |
| **V4** | **shugo** | ソース mp4 を VPS に置き、`deploy_video.sh` で圧縮・差し替え・restart |
| **V5** | 運用 | 毎週、音楽バッチのあとに同じ `deploy_video.sh` を回す（`weekly_batch.sh` が手順を表示済み） |

### V4 コマンド（ソース mp4 が手元に来てから・shugo）

```bash
# 例: ~/inbox/ch1_w48_src.mp4 / ch2_w48_src.mp4
REPO=/var/lib/orca-control/project/aoi-broadcasting

$REPO/ops/suno-v6/scripts/deploy_video.sh ch1 ~/inbox/ch1_w48_src.mp4 --week 2026-W48
$REPO/ops/suno-v6/scripts/deploy_video.sh ch2 ~/inbox/ch2_w48_src.mp4 --week 2026-W48
```

仕様: 60–120 秒・16:9 → スクリプトが 720p / 10fps / crf28 / 無音に圧縮し、`video/` を **1 本だけ** に入れ替えて compose restart。

### V5（週次の型）

毎週やることの固定順:

1. `weekly_batch.sh chN WEEK --compose-only`
2. MCP 生成・QC・deploy_tracks
3. （外部）ループ動画生成
4. `deploy_video.sh chN <src.mp4> --week WEEK`

完了条件: Ch1/Ch2 とも新ループが `video/` に入り、翌週も同じ 4 手順で差し替えできること。

---

## D. このスレッドからの楽曲追加（正本）

実行エージェントは Claude Code（`claude-sonnet-5-5`）。`claude -p` も `cursor-agent` も使わない。このセッションの公式 `suno` MCP と ingest だけ。画像・映像生成（agy / Gemini 3.8 Flash High）は従来どおり。

```bash
# 1) このエージェントが audio-create → wait → listen → audio-download (wav)
# 2) 取得した WAV（または MCP の https URL）を ingest
python3 ops/suno-feed/ingest_clip.py \
  --channel ch1 \
  --src ops/rotation/drafts/thread-ingest/ch1/<wav> \
  --title "タイトル" \
  --clip-id <clip_id>
```

`/opt/suno-mcp/music_data` は orca から読み取り専用。ingest が `deploy_tracks.py` の Docker コピー（uid 1000, chmod 644, catalog≤60）を呼ぶ。

## E. 無人自動化（バックアップのドリップ + 週次セーフティネット）

正本: [`ops/automation/README.md`](../automation/README.md)

| タイマー | 内容 |
|----------|------|
| `aoi-suno-feed.timer` | 楽曲ドリップ（追加後 catalog≤60 + chmod 644） |
| `aoi-visual-rotation.timer` | rot 映像（playlist 合計≤4、`--fill-to-max` 対応） |
| `aoi-weekly-pipeline.timer` | 月曜 prune60 + visual fill |

```bash
bash ~/services/aoi-broadcasting/ops/automation/install_automation.sh
systemctl --user daemon-reload
systemctl --user list-timers 'aoi-*'
```
