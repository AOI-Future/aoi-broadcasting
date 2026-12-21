# CH3 ループ配信係（Tokyo WFH Radio）

集中用アンビエントを YouTube に24時間流すための、CH1・CH2 とは別の小さな配信係。
`main.py`・`docker-compose.yml`・CH1/CH2 の監視には触らない。

- 映像: 音なしのループ1本（例: 60秒）。`-stream_loop -1` で繰り返し、`-c:v copy`（再エンコードしない）
- 音: 61分の WAV 1本。`-stream_loop -1` で繰り返し、毎周 WAV から AAC 192k にする。**音量の処理（loudnorm）はしない**
- 映像と音は長さが違ってよい。それぞれが自分の長さで周回し、時刻はそれぞれの入力から付く
- 送り先: `STREAM_URL` + `STREAM_KEY`（環境変数だけ）。flv で1か所にだけ送る（Kick には出さない）

## 素材の用意

映像は copy で送るので、送る前の圧縮で配信の形が決まる（720p・10fps・crf 28）。
キーフレームは YouTube の求める4秒以内にするため、2秒おき（10fps なら `-g 20`）にする。

```bash
ffmpeg -i <正本のループ映像> -vf scale=1280:720,fps=10 \
  -c:v libx264 -crf 28 -g 20 -pix_fmt yuv420p -an -movflags +faststart video.mp4
```

ホストの `${LOOP_MEDIA_DIR_CH3:-/opt/aoi-loop/ch3}` に `video.mp4` と `audio.wav` を置く（コンテナからは読み取り専用）。

## 起動と停止（必ず `-p` と `-f` を付ける）

```bash
cp loop/.env.loop.example .env.loop.ch3   # STREAM_KEY はオーナーが YouTube Studio で作ったものを入れる
docker compose -p aoi-loop-ch3 -f docker-compose.loop.yml up -d --build
docker compose -p aoi-loop-ch3 -f docker-compose.loop.yml logs -f
docker compose -p aoi-loop-ch3 -f docker-compose.loop.yml down   # CH3 だけが止まる
```

YouTube の枠とストリームキーは、オーナーが YouTube Studio で手で作る（最初は「非公開」、自動終了はオフ）。
`ops/yt_go_live.py` は CH3 には使わない（下の「別の PR の案」を参照）。

## 途切れたときの動き

| 起きたこと | 配信係の動き |
|---|---|
| ffmpeg が終わった（送り先が落ちた、接続が切れた） | 5秒から始めて倍ずつ、最大60秒まで待ってつなぎ直す。10分以上続いた回のあとは5秒に戻す |
| ffmpeg は動いているが送れていない | `-progress` の `out_time` が30秒進まなければ止まったとみなし、ffmpeg を止めてつなぎ直す（プロセスがあるかどうかでは判断しない） |
| ソケットが15秒止まった | ffmpeg の `-rw_timeout` でエラーになり、上と同じくつなぎ直す |
| 1時間に5回つなぎ直した | `ALERT` をログに出す（`DISCORD_WEBHOOK_URL` があれば通知）。1時間に1回まで |
| 配信係そのものが落ちた | Docker の `restart: unless-stopped` で戻る |

つなぎ直しは周の頭（映像・音とも 0:00）から始める。YouTube の枠は自動では作り直さない。

Docker の healthcheck（`loop/healthcheck.py`）は、`out_time` が進むたびに更新される `/tmp/loop_heartbeat` が60秒より古いと unhealthy にする。Docker は unhealthy では再起動しないので、止まったときの復帰は `stream.py` 自身の監視が受け持つ。

## 秘密の扱い

- ストリームキーと webhook は環境変数からだけ読む。`.env.loop.ch3` は `.gitignore`（`.env.*`）の対象
- ログ・ffmpeg のエラー行・通知では、送り先 URL 全体とキーを `***` に置き換える
- ffmpeg の引数にはキーが入るので、ホストの `ps` では見える（CH1・CH2 と同じ）

## 確かめ方（送らない試験）

`loop/verify_loop.py` は、flv に録った出力について次を数値で見る。

- 映像・音のパケットの間隔（1/fps、1024/標本化周波数）と、理想の時刻からのずれ
- 映像と音のずれ（それぞれの理想の時刻からのずれの差）
- 映像のコマが元の周期どおりに繰り返しているか（境目でコマの欠けも重なりもない）
- キーフレームの最大の間隔

```bash
# 例: ファイルへ録る（LOOP_REALTIME=false なら早送り。時間を見る試験では true のまま）
python3 loop/verify_loop.py out.flv --fps 10 --video-frames 600   # 60秒×10fps
```

## 別の PR の案: `ops/yt_go_live.py` を CH3 に使えるようにするなら

いまの形では CH3 に使えない（必ず公開で枠を作る、知らないチャンネル名に CH1 の認証を使う）。直すなら次の2点を別の PR で行う。

1. 公開範囲を引数（`--privacy private|unlisted|public`、既定は private）で受け、広告の設定も引数にする
2. チャンネル名と認証ファイルの対応を明示の表にし、表にない名前はエラーで止める（CH1 の認証に落とさない）
