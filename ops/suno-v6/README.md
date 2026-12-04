# Suno V6 × aoi-broadcasting 運用仕様

最終更新: 2026-11-22

Hack版 `suno-mcp`（localhost:8888）は使わない。公式 MCP `https://api.suno.com/mcp` で生成し、WAV / ループ映像を VPS の Ch1/Ch2 へ配備する。

## チャンネルペルソナ

| | Ch1 | Ch2 |
|--|-----|-----|
| ブランド | NICTIA Radio CH1 | NICTIA 公式 / Working BGM |
| 聴者 | Global に日本の 80s シティポップが好きなファン層。AI 新曲を楽しみにするユーザーに愛される BGM チャネル | Global に Liquid DnB の新曲を BGM として楽しむユーザーが、落ち着いて参加できるチャネル |
| 音楽 | 1980s Japanese City Pop / Urban Funk / Disco-Funk AOR（歌あり可） | Instrumental Liquid Drum & Bass（ボーカルなし） |
| 週次 | +10 / 上限超過分のみ削除 | +10 / 上限超過分のみ削除 |
| Active 上限 | **60** 曲（≈90 分以内に同一曲再来しない） | **60** 曲（約 6 週で全入れ替え） |
| 映像 | 週 1 本・1–2 分ループを差し替え | 同左 |

## ディレクトリ

| パス | 用途 |
|------|------|
| `/opt/suno-mcp/music_data/ch1/` | Ch1 WAV（配信マウント） |
| `/opt/suno-mcp/music_data/ch1/video/` | Ch1 ループ映像（差し替え） |
| `/opt/suno-mcp/music_data/ch2/` | Ch2 WAV |
| `/opt/suno-mcp/music_data/ch2/video/` | Ch2 ループ映像 |

## ドキュメント構成

| ファイル | 内容 |
|----------|------|
| [field-rules.md](field-rules.md) | Style / Lyrics / Exclude の分担と V6 制約 |
| [vocab-ch1-citypop.md](vocab-ch1-citypop.md) | Ch1 楽器・ジャンル・禁止語彙 |
| [vocab-ch2-liquid-dnb.md](vocab-ch2-liquid-dnb.md) | Ch2 楽器・ジャンル・禁止語彙 |
| [japanese-lyrics.md](japanese-lyrics.md) | Ch1 日本語を正しく歌わせる発音テクニック |
| [rotation.md](rotation.md) | 週次入れ替え・prune・配備 |
| [video.md](video.md) | ループ映像生成ブリーフと圧縮配備 |
| [templates/](templates/) | MCP 投入用ひな形 |

## Prompt Composer スキル

正確な Style / Lyrics / Exclude 組立は Cursor スキル:

- [`.cursor/skills/suno-prompt-composer/SKILL.md`](../../.cursor/skills/suno-prompt-composer/SKILL.md)
- スクリプト: `.cursor/skills/suno-prompt-composer/scripts/compose_prompt.py`

## 実装フェーズ

1. 本ディレクトリの語彙・テンプレ — 完了
2. Cursor へ公式 Suno MCP 接続・認証 — 完了（`suno: ready`）
3. Prompt Composer スキル — 完了
4. deploy/prune — `scripts/deploy_tracks.py` — 完了（配備後 `chmod 644` 含む）
5. video compress + 差し替え — `scripts/deploy_video.sh` — 完了（新素材生成は V2/V3）
6. 週次オーケストレーション — `scripts/weekly_batch.sh` — 完了
7. Ch2 メタ例 — `ch2-broadcast-metadata.env.example`（live 適用は shugo で `apply_ch2_metadata.sh`）
8. カタログ本番 — Ch1/Ch2 とも **上限 60**（2026-W48 時点は 40。厳しい QC の曲だけで埋める）
9. 進捗スナップショット — `ops/rotation/STATUS-2026-W48.md`
10. 無人自動化 — `ops/automation/`（suno_feed prune60・visual `--fill-to-max`・週次 pipeline timer）— 完了

## オペレーション早見

```bash
# 週次プロンプト 10 本
ops/suno-v6/scripts/weekly_batch.sh ch1 2026-W48 --compose-only

# 配備（shugo、書き込み可能なホストユーザー）
python3 ops/suno-v6/scripts/deploy_tracks.py --channel ch1 --src-dir ./wav --week 2026-W48
python3 ops/suno-v6/scripts/deploy_tracks.py --channel ch1 --prune-only --limit 60 --dry-run

# 映像差し替え
ops/suno-v6/scripts/deploy_video.sh ch1 ./loop_src.mp4 --week 2026-W48

# 無人系の再インストール / 週次セーフティネット（shugo）
bash ~/services/aoi-broadcasting/ops/automation/install_automation.sh
~/services/aoi-broadcasting/ops/automation/weekly_pipeline.sh --dry-run
```

無人ドリップの仕様: [`ops/automation/README.md`](../automation/README.md)
