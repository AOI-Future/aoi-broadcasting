# AOI Broadcasting 自動運用

最終更新: 2026-12-22

既存の **suno_feed**（楽曲ドリップ）と **visual-rotation**（rot_*.mp4）を本番仕様に揃え、週次セーフティネットを足した仕組み。

**意図した曲の正本は Claude Code（Sonnet 5.5）の aoi-broadcasting スレッド**（公式 suno MCP + `ops/suno-feed/ingest_clip.py`）。下の timer はバックアップの無人ドリップで、`claude -p --model claude-sonnet-5-5` の週次上限に当たると止まる。

## コンポーネント

| 仕組み | 役割 | タイマー |
|--------|------|----------|
| `ops/suno-feed/` | バックアップ無人ドリップ（**2026-12 は `enabled: false`**。正本は週次このスレッド） | `aoi-suno-feed.timer` 毎日 04:30（無効中は no-op） |
| `ops/visual-rotation/` | Mac mflux → `rot_*.mp4`。`--fill-to-max` で枠不足を補充 | `aoi-visual-rotation.timer` 毎日 05:30（`interval_days` から既定1時間の余裕。見送りと失敗だけ Discord、成功は週次ログ1行） |
| `ops/automation/weekly_pipeline.sh` | 週次: 両 ch prune60 + visual fill-to-max + 件数ログ | `aoi-weekly-pipeline.timer` 月曜 03:15 |
| `ops/automation/live_drift_check.sh` | 配信用フォルダの `git status --porcelain` が空でなければ Discord 通知（同じ内容は24時間に1回、きれいに戻ったら1回） | `aoi-live-drift-check.timer` 毎時 |

週次 **+10 本バッチ**（Prompt Composer → MCP → `deploy_tracks`）は引き続き `ops/suno-v6/scripts/weekly_batch.sh` + Claude Code（Sonnet 5.5）。無人ドリップとは役割が違う。

## 週次バッチ（orca-control）

`aoi-weekly-batch.timer`（月曜 10:07 JST）→ `run_claude_task.sh weekly-batch`。日付は `weekly-batch-dates.txt` にある月曜だけ。

- **曲数**: CH1 は「7 −（前の週の月曜 10:00 JST からバッチ開始までに CH1 に入った `ace_` の曲数）」。0 なら作らない。数えられなければ 7。CH2 は 7。数えるのは `ch1_topup.py` で、結果だけをプロンプトに渡す
- **結果**: `logs/weekly-batch-*.log` に `CH1 週次結果: ローカル n曲・Suno n曲・不足 n曲` を1行残す
- **一時フォルダ**: drop-in `10-claude-tmpdir.conf` で `/var/lib/orca-control/claude-tmp` に固定（`/tmp/claude-994` が root 所有になり 12/14 と 12/21 に起動できなかったため）
- **失敗通知**: drop-in `20-notify-on-failure.conf` → `aoi-task-failure-notify@.service`。orca-fleet の `run-with-alert.sh` で、unit 名・終了コード・時刻だけを既存の Discord に送る
- 確認（Claude は起動しない）: `run_claude_task.sh weekly-batch --dry-run`。予定日以外は skip と出る
- unit の配置: `sudo bash ops/automation/systemd-orca/install-root.sh`

## インストール（VPS / shugo）

```bash
cd ~/services/aoi-broadcasting
git pull --ff-only
bash ops/automation/install_automation.sh            # --dry-run で差分だけ表示
```

配信用フォルダ（`~/services/aoi-broadcasting`）の中でだけ動く。ほかのクローンや orca ミラーから実行すると止まる（スクリプトを live へコピーする方式は、live と main のずれの原因になったので廃止）。ユニットは中身が変わったときだけ `~/.config/systemd/user/` へ置き、`aoi-suno-feed` / `aoi-visual-rotation` / `aoi-weekly-pipeline` / `aoi-live-drift-check` の user timer を enable --now する。冪等。

## 配信用フォルダの運用

- `~/services/aoi-broadcasting` は `main` をそのまま置く場所。変更は PR → マージ → `git pull --ff-only` で入れる。
- 配信用フォルダを直接直すのは緊急時だけ。直したら **その日のうちに同じ差分を PR にする**。マージ後に `git pull --ff-only` で揃え、`git status --porcelain` が空に戻ったことを確かめる。
- 実行時に出るファイル（`.env`、ログ、`video_cache/`、`state/` など）は `.gitignore` 済み。新しい生成物を足すときは同じ PR で `.gitignore` にも足す。
- `aoi-live-drift-check.timer` が毎時ずれを検出して Discord に知らせる。手で確かめるときは `bash ops/automation/live_drift_check.sh --dry-run`。

## 手動実行

```bash
# 楽曲（間隔無視）
python3 ~/services/aoi-broadcasting/ops/suno-feed/suno_feed.py --force
python3 ~/services/aoi-broadcasting/ops/suno-feed/suno_feed.py --channel ch2 --dry-run

# 映像を max まで埋める（wipe 後など）
python3 ~/services/aoi-broadcasting/ops/visual-rotation/rotate_visuals.py --fill-to-max --force

# 週次セーフティネット
~/services/aoi-broadcasting/ops/automation/weekly_pipeline.sh
~/services/aoi-broadcasting/ops/automation/weekly_pipeline.sh --dry-run
```

## Ch2 厳格 instrumental

`config.json` の ch2 は vocal chops / singing を `negative_style` と `banned_terms` で禁止。ドリップ生成も W48 本番 QC と同じ基準。

## week_* と rot_*

配信は `video/*.mp4` 全部を `VIDEO_SHUFFLE` する。`max_rotation_clips`（既定 4）は **合計 mp4 数** の上限として扱う。

- `deploy_video.sh` の `chN_week_*` が 4 本ある間、visual-rotation は自動追加しない（playlist full）
- wipe 後に枠が空いたときだけ `--fill-to-max` が `rot_*.mp4` を補充
- `rot_*` 以外は rotation が削除しない（手動 / week セット保護）

## 映像生成バックエンド（macbook / comfy_cloud）

`ops/visual-rotation/config.json` の `"backend"` で切替。リポジトリの config.json は `comfy_cloud`（2026-12 から正式）。キーが無い config ではコード側が `macbook`（従来の ssh + mflux）に戻る。

- `comfy_cloud`: Comfy Cloud API（有料プラン）で 1920x1088 静止画を生成し、VPS 上の docker ffmpeg で 1280x720 の 90 秒 Ken Burns mp4 にエンコード。取り込み・旧クリップの `video-retired/` 退避は macbook と同じ。
- API キーは環境変数 `COMFY_API_KEY`、または `~/.config/aoi-visual-rotation/comfy.env`（`COMFY_API_KEY=...`、mode 600）。リポジトリ・ログには書かない。
- 切替前に無課金の事前確認: `python3 ops/visual-rotation/rotate_visuals.py --check-backend`（キー有効性と workflow のモデル名を `object_info` で検証）
- 目安費用: 1 クリップ数セント（GPU 実行 数秒〜数十秒）＋月額プラン。週次運用では `--force` / `--fill-to-max` を使わない。

## shugo での timer 反映

ユニットと wants シンボリックは配備済み。ユーザーセッションの daemon-reload が必要な場合:

```bash
systemctl --user daemon-reload
systemctl --user list-timers 'aoi-*'
```
