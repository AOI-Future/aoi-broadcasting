# aoi-broadcasting

Headless streaming server — static background image + WAV playlist to YouTube/Kick via ffmpeg.

## Customization Points

Before running, adjust these to match your environment:

| File | Line | What to change |
|------|------|----------------|
| `docker-compose.yml` | `volumes: - ./music:/data/music` | Change `./music` to your WAV files directory (relative or absolute path) |
| `.env` | `YOUTUBE_URL` / `YOUTUBE_KEY` | Your YouTube Live RTMP ingest URL and stream key |
| `.env` | `KICK_URL` / `KICK_KEY` | Your Kick RTMP ingest URL and stream key (optional) |
| `assets/` | `background.jpg` | Replace with your own background image (JPG or PNG) |

## Quick Start

```bash
# 1. Clone
git clone https://github.com/AOI-Future/aoi-broadcasting.git
cd aoi-broadcasting

# 2. Configure
cp .env.example .env
# Edit .env with your stream keys

# 3. Add media
# Place background image (jpg/png) in assets/
# Place WAV files in music/

# 4. Run
docker compose up -d
docker logs -f aoi-broadcasting
```

## Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `YOUTUBE_URL` | At least one pair | RTMP ingest URL for YouTube |
| `YOUTUBE_KEY` | At least one pair | YouTube stream key |
| `KICK_URL` | At least one pair | RTMP ingest URL for Kick |
| `KICK_KEY` | At least one pair | Kick stream key |
| `ARCHIVE_DAYS` | Optional | Days before music files are moved to `archive/` (default: 30) |
| `ARCHIVE_RETENTION_DAYS` | Optional | Days before archived files are deleted (default: 0 = disabled) |
| `WAIT_NO_MUSIC` | Optional | Seconds to wait before rechecking when no music is found (default: 30) |
| `RESTART_DELAY` | Optional | Base seconds before restarting after ffmpeg exits (default: 5) |
| `MAX_RESTART_DELAY` | Optional | Max seconds for exponential backoff after ffmpeg failures (default: 60) |
| `NORMALIZE_MAX_FILES_PER_CYCLE` | Optional | 配信中のバックグラウンド正規化で1回あたり処理する最大件数 (default: 8) |
| `NORMALIZE_BOOTSTRAP_BATCH` | Optional | 起動/再起動直後にまとめて先行正規化する件数 (default: 50) |
| `NORMALIZE_DURING_STREAM_INTERVAL` | Optional | 配信中に未処理音源を正規化する間隔（秒）(default: 120) |
| `NORMALIZE_TARGET_I` | Optional | loudnormの目標Integrated Loudness (LUFS, default: -16) |
| `NORMALIZE_TARGET_LRA` | Optional | loudnormの目標Loudness Range (default: 11) |
| `NORMALIZE_TARGET_TP` | Optional | loudnormの目標True Peak (dBTP, default: -1.5) |
| `NORMALIZE_NICE_LEVEL` | Optional | 正規化ffmpegプロセスのnice値。大きいほど低優先度 (default: 10) |
| `FFMPEG_NORMALIZE_TIMEOUT` | Optional | 1ファイル正規化ffmpegのタイムアウト秒 (default: 1800) |
| `FFMPEG_LOOP_PREENCODE_TIMEOUT` | Optional | 背景ループ動画の事前エンコードタイムアウト秒 (default: 120) |
| `RECORDED_LOOP_FILE` | Optional | 音つき動画1本をその音のまま繰り返す（ファイル名だけ。未設定 = 通常の再生）。「収録ループ」参照 |
| `RECORDED_LOOP_PLAYS` | Optional | 収録ループで ffmpeg 1回あたりに再生する回数 (default: 1) |
| `RECORDED_LOOP_MIN_SEC` | Optional | これより短い収録は流さない（秒, default: 600） |
| `LOG_LEVEL` | Optional | Logging level (default: INFO) |
| `STREAM_KEY` format | Note | Keys with leading/trailing spaces, control characters, or `|[]` are rejected for safety |
| `music/` filename safety | Note | 制御文字を含む危険なファイル名はスキップされます |

At least one destination (YouTube or Kick) must be configured.

## Security Hardening

デフォルトの `docker-compose.yml` は長期運用向けに以下の設定を有効化しています。

- **非rootユーザーで実行**（UID/GID: `10001`）
- **`read_only: true`** によるルートFSの書き込み禁止
- **`no-new-privileges` と `cap_drop: ALL`** による権限削減
- **`/tmp` を tmpfs でマウント**（一時ファイル専用）

ホスト側の `music/` `archive/` `normalized/` ディレクトリは UID/GID `10001` が書き込める権限にしてください。

## Architecture

```
┌─────────────────────────────────────────┐
│  aoi-broadcasting container             │
│                                         │
│  main.py (Python)                       │
│    ├─ Collects WAV files from /data/music│
│    ├─ Normalizes WAV in background      │
│    ├─ Builds ffmpeg concat playlist     │
│    ├─ Pre-encodes background → loop.flv │
│    └─ Streams via ffmpeg tee muxer      │
│         ├─ → YouTube RTMP               │
│         └─ → Kick RTMP                  │
│                                         │
│  Volumes:                               │
│    ./music   → /data/music   (WAV files)│
│    ./archive    → /data/archive (auto-aged)│
│    ./normalized → /data/normalized (cached loudness)│
│    ./assets     → /app/assets   (bg image) │
└─────────────────────────────────────────┘
```

### Streaming Cycle

1. **Idle Maintenance** — 古い音源を `archive/` へ移動し、不要な正規化キャッシュを掃除
2. **Bootstrap Normalize** — 配信開始前に未処理WAVを先行正規化（件数上限あり）
3. **Collect** — 正規化済みWAVのみでプレイリストを構築（音量の一貫性を保証）
4. **Stream** — ffmpeg streams the normalized playlist with background image
5. **During Stream** — 配信を止めずに低優先度で未処理音源をバックグラウンド正規化
6. **Loop** — when playlist ends, cycle restarts with fresh shuffle


### Loudness Stabilization Strategy (CPU最適化)

- 配信経路ではリアルタイム正規化を行わず、**事前正規化済みWAVのみを配信**します。
- 新規音源は配信中でもバックグラウンドで低優先度（nice）処理し、配信停止を回避します。
- `NORMALIZE_BOOTSTRAP_BATCH` と `NORMALIZE_MAX_FILES_PER_CYCLE` で、初期処理と定常処理の負荷を分離して制御できます。
- 元ファイルが更新された場合はシグネチャが変わるため自動で再生成され、不要キャッシュは自動削除されます。

## 収録ループ（CH2 で音つきの長尺収録を流す）

`.env.ch2` に `RECORDED_LOOP_FILE` があるときだけ、曲と映像クリップの代わりに `<MUSIC_DIR>/recorded/` の動画1本を流す。映像も音も再エンコードせず（`-c copy`）、音量の処理もしない。CH1 は `.env.ch1` に書かない限り変わらない。

### 収録の条件

H.264 + AAC。そのまま送るので、キーフレームの間隔も収録のものになる（YouTube Live の推奨は4秒以下）。置く前に確かめる。

```bash
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height,bit_rate -of compact rec.mp4
# キーフレームの時刻（先頭60秒）。隣どうしの差が4秒を超えるなら、置く前に再エンコードする
ffprobe -v error -select_streams v:0 -skip_frame nokey -read_intervals '%+60' -show_entries frame=pts_time -of csv=p=0 rec.mp4
```

間隔が長い場合（映像だけ再エンコード。24fps で2秒ごと、音はそのまま）:

```bash
ffmpeg -i rec.mp4 -c:v libx264 -preset slow -b:v 1500k -maxrate 2000k -bufsize 4000k \
  -g 48 -keyint_min 48 -sc_threshold 0 -pix_fmt yuv420p -c:a copy -movflags +faststart rec-g48.mp4
```

### 切り替え方

1. 収録を `/opt/suno-mcp/music_data/ch2/recorded/` に置く。コンテナは UID 10001 で読むので、フォルダは `755`、ファイルは `644` にする。`video/` には置かない（映像回転と `--replace-set` の対象になる）
2. 下の「映像回転と replace-set を止める」を済ませる
3. 初回だけ、配信用フォルダで新しい `main.py` を取り込み、CH2 のイメージを作る（流れている配信はまだ変わらない）

   ```bash
   cd ~/services/aoi-broadcasting
   git pull --ff-only
   docker compose build ch2
   ```

4. 配信には送らずに、コンテナの中で収録を試す。`F` はファイル名。1つ目は収録のパス、2つ目は `OK` が出ればよい。`None` やエラーが出たら、ここで止める

   ```bash
   F=nictia-livecoding.mp4
   docker compose run --rm --no-deps -e RECORDED_LOOP_FILE="$F" ch2 \
     python -c 'import main; print(main.recorded_loop_source())'
   docker compose run --rm --no-deps ch2 \
     ffmpeg -v warning -y -t 20 -i "/data/music/recorded/$F" \
     -map 0:v:0 -map 0:a:0 -c copy -tag:v 7 -tag:a 10 \
     -f tee '[f=flv]/tmp/a.flv|[f=flv]/tmp/b.flv' && echo OK
   ```

5. `.env.ch2` に `RECORDED_LOOP_FILE=<ファイル名>` を足す
6. `docker compose up -d --no-deps --force-recreate ch2`（`restart` では `.env.ch2` を読み直さない）
7. `docker logs aoi-broadcasting-ch2` に `Recorded loop: <ファイル名>` が出ることを確かめる

流している収録は上書きしない。差し替えるときは別名で置き、手順4で試してから、設定を書き換えて手順6を行う。

### 戻し方

`.env.ch2` から `RECORDED_LOOP_FILE` を消し、CH2 のコンテナを作り直すだけ。ビルドは要らない。

```bash
docker compose up -d --no-deps --force-recreate ch2
```

収録ループ中は曲の選択・正規化・映像の再エンコード・キャッシュの掃除を行わないので、`normalized/ch2` と `video_cache/ch2` は切り替え前のまま残り、すぐ通常の再生に戻る。映像回転を止めた場合は、それも元に戻す。

### 動き

- 1回流し終わるたびに ffmpeg を起動し直し、頭から流す（`RESTART_DELAY`、既定5秒の切れ目）。片方の配信先だけが切れたとき、つなぎ直すのは ffmpeg の起動時だけなので、既定は1回ごと
- `RECORDED_LOOP_PLAYS` を増やすと、その回数だけ切れ目なく続く。そのぶん、切れた配信先が戻るのも遅くなる
- 次のときは `ERROR` をログに出して通常の再生に戻り（配信は止めない）、通常の再生を1周するごとに収録を見直す
  - ファイルが無い・読めない、値がファイル名でない、H.264 + AAC でない
  - 尺が `RECORDED_LOOP_MIN_SEC`（既定600秒）より短い、または転送が途中で切れていてファイルが足りない
  - ffmpeg が60秒もたずに終わることが5回続いた。全部の配信先に数分つながらないときも、これに当たる
- 途中からの再開はしない。watchdog や healthcheck がコンテナを作り直したとき、手で再起動したときも、収録は頭に戻る

### 映像回転と replace-set を止める

どちらも `recorded/` には触らないので、動いていても収録は消えない。止めるのは、使わない映像の生成（費用）と、CH2 の不要な再起動を避けるため。

- **映像回転**: `ops/visual-rotation/config.json` の `channels.ch2.enabled` を `false` にする PR を出し、マージ後に配信用フォルダで `git pull --ff-only`。毎日の `aoi-visual-rotation.timer` と、週次の `weekly_pipeline.sh`（`--fill-to-max`）の両方で CH2 だけが止まる。戻すときは `true` にする。timer 自体を止めると CH1 も止まるので使わない
- **replace-set**: 自動では動かない。収録ループ中は `ops/suno-v6/scripts/deploy_video.sh ch2 ...` を実行しない。`--replace-set`（既定）は `video/` の中身を消し、最後に CH2 を再起動するので、収録が頭に戻る。次の映像を先に入れておくなら `--append --no-restart` を付ける
- 曲の追加と60本への整理（`deploy_tracks.py` / `ingest_clip.py`）は `music_data/ch2/` 直下の音源だけが対象なので、続けてよい

## Directory Structure

```
aoi-broadcasting/
├── README.md
├── .gitignore
├── .env.example
├── docker-compose.yml
├── Dockerfile
├── main.py
├── assets/          # Place background.jpg here
│   └── .gitkeep
├── music/           # Place WAV files here
│   └── .gitkeep
└── normalized/      # Auto-generated loudness-normalized cache
    └── .gitkeep
```

## Release & Security Operations

公開運用に向けた最低限の運用は以下です。

- CI (`.github/workflows/ci.yml`) で `py_compile` + `unittest` を必須化
- CodeQL (`.github/workflows/codeql.yml`) による静的解析をPR/定期実行（`ENABLE_CODEQL=true` の場合）
- Dependabot (`.github/dependabot.yml`) で Docker / GitHub Actions 更新を週次追従
- 脆弱性対応手順は `SECURITY.md` を参照

## Troubleshooting

### No tracks found
```
No tracks found in /data/music. Waiting 30s...
```
Place WAV files in `music/` directory. The streamer will detect them on the next cycle.

### No stream destinations configured
```
No stream destinations configured. Set YOUTUBE_URL/KEY or KICK_URL/KEY.
```
Check `.env` file — at least one YouTube or Kick destination is required.
`|` や `[]` を含む stream key、先頭/末尾スペース付き key は拒否されます。

### Background image not found
```
Background image not found: /app/assets/background.jpg
```
Place a JPG or PNG image in `assets/` directory.

### ffmpeg exits immediately
Check stream keys are valid and the ingest server is reachable. The container will automatically retry after 5 seconds.

## Monitoring (Prometheus)

このリポジトリは Prometheus 監視の実装を内蔵していないため、必要に応じて運用環境側で以下の前提条件と設定を用意してください。
Prometheus を導入しない場合は、`docker logs -f aoi-broadcasting` による基本監視でも運用可能です。

### 前提条件

- **Prometheus サーバが稼働していること**（v2.x 系を想定、任意）
- **監視対象ホストにエクスポータが導入されていること**
  - 推奨: `node_exporter`（CPU/メモリ/ディスク）
  - 推奨: `cadvisor`（コンテナのCPU/メモリ/ネットワーク）
- **Docker のメトリクス取得が許可されていること**
  - `cadvisor` か Docker Engine API へのアクセス権

### 必要な設定（例）

1. **node_exporter**
   - ポート: `9100`
   - 例: `docker run -d --name node_exporter -p 9100:9100 prom/node-exporter`
2. **cadvisor**
   - ポート: `8080`
   - 例: `docker run -d --name cadvisor -p 8080:8080 --privileged gcr.io/cadvisor/cadvisor:latest`
3. **Prometheus の scrape 設定**
   ```yaml
   scrape_configs:
     - job_name: "node_exporter"
       static_configs:
         - targets: ["<server-ip>:9100"]
     - job_name: "cadvisor"
       static_configs:
         - targets: ["<server-ip>:8080"]
   ```

### 推奨アラート（例）

- **ディスク使用率が高い**（アーカイブの増加を検知）
- **コンテナ再起動が頻発**（ffmpeg の失敗を検知）
- **配信先へのネットワーク不通**（RTMP 接続失敗率）

上記は運用環境の構成に合わせて調整してください。

## License

Private — AOI-Future
