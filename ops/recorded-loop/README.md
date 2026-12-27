# 収録ループの仕様・照合・配置手順（CH2）

収録モード（`RECORDED_LOOP_FILE`）は映像も音も再エンコードせずに送る（`-c copy`）。ファイルの中身がそのまま YouTube と Kick に届くので、置く前に今の配信仕様と照合する。モードの動きと設定は、ルートの README「収録ループ」を参照。

## 1. 配信仕様

「決めているもの」は `main.py`（`_encode_video_clip` と `run_ffmpeg`）の引数。「実測」は 2026-12-27 に CH2 で流れていた `/data/video_cache` の flv 6本（コンテナの ffmpeg 7.1.5、x264 core 164）。

| 項目 | 決めているもの | 実測 | 照合の合格条件 |
|---|---|---|---|
| コーデック / profile / level | `libx264`（profile・level は指定なし） | H.264 High 3.1 | High、3.1 以下 |
| 解像度 | `scale` + `pad` で 1280x720 | 1280x720 | 1280x720 |
| pix_fmt / 走査 | `format=yuv420p` | yuv420p / progressive | 同じ |
| fps | `-r 24` | 24/1、時刻の乱れなし | 24/1、乱れ 0 か所 |
| 平均ビットレート | `-b:v 1500k` | 1530〜1588 kb/s | 1200〜1650 kb/s |
| maxrate / bufsize | **指定なし** | 1秒窓の最大 3518〜6467 kb/s | 1秒窓 3500 kb/s 以下 |
| キーフレーム | `-g 48`（場面の切り替わりでも入る） | 最大 2.000 秒、最小 0.166 秒 | 最大 2.000 秒 |
| B フレーム | 指定なし（`-preset slow` の既定） | **あり**、並べ替え 2 | 並べ替え 2 以下 |
| refs | 指定なし（`-preset slow` の既定） | 5（SPS の値） | 5 以下 |
| 色 | `-color_range tv` だけ | 週替わりの2本は tv / 行列 bt470bg、`rot_*` の4本は無指定 | tv・bt709、または無指定 |
| timebase / コンテナ | `-f flv` | 1/1000、flv | mp4（送るときに flv へ詰め替える） |
| 音声 | `-c:a aac -b:a 192k -ar 44100`（元の WAV が2ch） | 配信中の音は未実測 | AAC LC、44100Hz、2ch、150〜215 kb/s |
| 出力 | `-f tee`、宛先ごとに `[f=flv:onfail=ignore]` | — | 収録モードも同じ |

`main.py` の引数と実測に食い違いはない。`ffprobe` の `refs` は 1 と出るが、これは復号しないときの初期値で、SPS の `max_num_ref_frames` は 5。

## 2. 収録との突き合わせ

対象: `livecode-90min-master-g48.mp4`（1,272,384,126 バイト、6186.6 秒）。値は MacBook Pro での実測の申告。

| 項目 | 収録 | 判定 |
|---|---|---|
| High / level 31 / 1280x720 / yuv420p / 24fps | 同じ | 合う |
| B フレーム | あり（`has_b_frames` 2） | 合う（今の配信も B フレームありで 2） |
| キーフレーム間隔 | 2.000 秒 | 合う |
| 平均 / 1秒窓の最大 | 約 1.4 Mb/s / 2.267 Mb/s | 合う（今の配信より山が低い） |
| 音声 | AAC LC 44100Hz 2ch 192k | 合う |
| timebase | 1/12288 | 差はあるが問題なし（flv に入るとき 1/1000 に丸まる） |
| 色の範囲・行列・原色 | tv・bt709・bt709 | 合う |
| **色の伝達特性** | **iec61966-2-1（sRGB）** | **合わない**。今の配信は無指定。配信が止まる原因とは考えにくいが、bt709 に揃える |
| refs、時刻の乱れ、映像と音の始まり・終わりの差、ファイルの欠け | 未確認 | 照合スクリプトで見る |

## 3. 収録を仕様に合わせる（MacBook Pro）

**まず A。** 色のタグだけを書き換える。画も音もデータは変わらない（素材で、復号した画と音声データの一致を確認済み）。

```bash
ffmpeg -i livecode-90min-master-g48.mp4 -map 0:v:0 -map 0:a:0 -c copy \
  -color_primaries bt709 -color_trc bt709 -colorspace bt709 \
  -bsf:v h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1 \
  -movflags +faststart livecode-ch2.mp4
python3 ops/recorded-loop/check_recording.py livecode-ch2.mp4
```

`-color_*` と `-bsf:v` は両方要る。前者は mp4 の色情報、後者は配信先に届く H.264 の中の色情報を直す。

**A のあとの照合で、映像の項目に不合格が残ったときだけ B。** 再エンコードなので、`-g48` 版ではなく、その前の元の収録から作る（画質の劣化を重ねないため）。音はそのまま。

```bash
ffmpeg -i <元の収録>.mp4 -map 0:v:0 -map 0:a:0 \
  -vf "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709" \
  -c:v libx264 -preset slow -profile:v high -level:v 3.1 \
  -b:v 1500k -maxrate 1600k -bufsize 1600k -g 48 -keyint_min 48 -sc_threshold 0 \
  -c:a copy -movflags +faststart livecode-ch2.mp4
```

照合は全項目が合格なら終了コード 0。1つでも不合格なら 1 で、項目名が最後の行に出る。

## 4. 今のモードとの違いで止まりうる点

| 違い | 起こりうること | 確認の結果 |
|---|---|---|
| mp4 → flv の詰め替え | tee が mp4 のタグ（avc1）を渡し、flv が拒んで全出力が失敗する | `-tag:v 7 -tag:a 10` で対応済み。7.1.5 で通過 |
| 時刻（B フレームで dts が負から始まる） | 映像と音のずれ、時刻の逆戻り | 7.1.5 で dts は 0 から始まり、逆戻りなし。元と比べた映像と音のずれは 0.1ms 以下 |
| `-re` | 今は映像の入力だけに付き、音は映像を待つ。収録は1つの入力なので両方に効く | 30 秒の素材を 29.7 秒で送出。3回連続（8 秒 × 3）も 23.8 秒で、2周目以降も実時間 |
| 音を再エンコードしない | 収録の音の時刻の飛びや形式の違いが、そのまま配信先に届く（今は AAC を作り直すので均される） | 照合スクリプトで、形式・時刻の乱れ・欠けを見る |
| 長さ | 1回の接続が約20分から約103分に延びる | 片方の宛先だけが切れると次の周まで戻らない（watchdog が見る）。実送信は未確認 |

`main.py` の追加の直しは要らなかった。試験は CH2 のコンテナの中で、`main.py` の `build_recorded_cmd` を使って `/tmp` の flv に書き出したもの（配信先には送っていない）。映像・音のデータは2出力とも元と一致し、復号エラーはなかった。

## 5. 配置の手順

上から順に行い、確認が通らなければそこで止める。手順5までは、流れている配信は変わらない。**`docker logs` をそのまま表示しない**（ffmpeg の出力に配信キーが入る）。

VPS での作業は `ssh contabo`（shugo）で、`cd ~/services/aoi-broadcasting` してから行う。月曜 03:15〜06:00 は週次の自動処理と重なるので避ける。

| # | すること | 確認 |
|---|---|---|
| 1 | MacBook Pro で 3-A を行い、照合する | 全項目が合格（終了コード 0） |
| 2 | 収録を送る（下の 5-2） | 両方の sha256 が同じ |
| 3 | PR #27 をマージし、VPS で `git pull --ff-only` | `git status --porcelain` が空 |
| 4 | 今のイメージに名前を付けて残し、ビルドする（5-4） | `docker images aoi-broadcasting-ch2` に `before-recorded` がある |
| 5 | コンテナの中で、配信に送らずに試す（5-5） | 照合が全項目合格、収録のパスが出る、`OK` が出る |
| 6 | 配信の題名と説明欄を直す（6章） | YouTube Studio と Kick の画面 |
| 7 | 切り替える（5-7）。**ここで配信が数十秒切れる** | 下の「切り替え後の確認」 |

```bash
# 5-2 MacBook Pro で
F=livecode-ch2.mp4; D=/opt/suno-mcp/music_data/ch2/recorded
ssh contabo "install -d -m 755 $D && df -h $D | tail -1"
rsync --partial --progress "$F" "contabo:$D/.$F.part"
shasum -a 256 "$F"; ssh contabo "sha256sum $D/.$F.part"
# 同じ値なら
ssh contabo "chmod 644 $D/.$F.part && mv -n $D/.$F.part $D/$F && ls -l $D"

# 5-4 VPS で
docker tag aoi-broadcasting-ch2:latest aoi-broadcasting-ch2:before-recorded
docker compose build ch2

# 5-5 VPS で（配信先には送らない）
F=livecode-ch2.mp4
docker compose run --rm --no-deps -T ch2 \
  python - "/data/music/recorded/$F" < ops/recorded-loop/check_recording.py
docker compose run --rm --no-deps -T -e RECORDED_LOOP_FILE="$F" ch2 \
  python -c 'import main; print(main.recorded_loop_source())'
docker compose run --rm --no-deps -T ch2 \
  ffmpeg -v warning -nostdin -y -t 20 -i "/data/music/recorded/$F" \
  -map 0:v:0 -map 0:a:0 -c copy -tag:v 7 -tag:a 10 \
  -f tee '[f=flv]/tmp/a.flv|[f=flv]/tmp/b.flv' && echo OK

# 5-7 VPS で
printf '\nRECORDED_LOOP_FILE=%s\n' "$F" >> .env.ch2
grep -c '^RECORDED_LOOP_FILE=' .env.ch2        # 1 であること
docker compose up -d --no-deps --force-recreate ch2   # restart では .env.ch2 を読み直さない
```

### 切り替え後の確認

```bash
# 直後: Recorded loop: <ファイル名> が出て、ERROR が出ないこと
docker logs --since 5m aoi-broadcasting-ch2 2>&1 | grep -v rtmp | grep -E 'Recorded loop|ERROR|exited|heartbeat'
# 宛先への接続数。切り替えの前後で同じこと
docker exec aoi-broadcasting-ch2 python -c "print(sum(1 for f in ('/proc/net/tcp','/proc/net/tcp6') for l in list(open(f))[1:] if l.split()[3]=='01' and int(l.split()[2].split(':')[1],16) in (1935,443)))"
```

- 直後: YouTube と Kick の視聴画面で、映像と**収録の音**が出ている
- 5分後と30分後: 上の2つをもう一度。YouTube Studio の「ストリームの状態」に警告がない
- 約103分後: 1周して頭に戻り、両方の宛先が続いている（約5秒の切れ目は想定どおり）

### 止まったとき・戻すとき

1. **通常の再生に戻す**（数十秒）。これで直らなければ 2 へ

   ```bash
   sed -i '/^RECORDED_LOOP_FILE=/d' .env.ch2
   docker compose up -d --no-deps --force-recreate ch2
   ```

2. **イメージごと前に戻す**

   ```bash
   docker tag aoi-broadcasting-ch2:before-recorded aoi-broadcasting-ch2:latest
   docker compose up -d --no-deps --no-build --force-recreate ch2
   ```

3. 題名と説明欄を元に戻す

収録が使えないときや、ffmpeg が60秒もたずに5回続けて終わったときは、手を出さなくても通常の再生に戻る。`recorded/` のファイルは残しておいて害はない。

## 6. 題名と説明欄の案

`.env.ch2` の `YOUTUBE_BROADCAST_*` は、配信枠を作り直すときにだけ使われる。今の枠は YouTube Studio で、Kick は Kick の画面で直す。枠の作り直しに備え、`.env.ch2` にも同じ内容を入れる（改行は `\n`）。AI 開示の設定は今のまま変えない。

今の題名・説明（Liquid DnB の作業用 BGM）は収録の内容と合わないので、期間中は差し替える。

```
NICTIA のライブコーディング演奏の収録（約103分）を、繰り返し流しています。
A recorded live coding performance by NICTIA, playing on a loop.

演奏に使ったソフト / Made with Strudel
https://strudel.cc
Strudel source code: https://codeberg.org/uzu/strudel
Strudel is free software, licensed under the GNU AGPL v3.0 or later.
```

表記について（法的な助言ではない）:

- AGPL が対象にするのは Strudel のプログラムで、演奏した音や録画に自動で及ぶものではないと読んでいる。上は、画面に写るソフトの出所とライセンスを示すための表記
- **オーナーに確かめること**: (1) 使ったのは公式の strudel.cc か、手を加えた版か。手を加えた版を人が使える形で公開しているなら、その版のソースの場所も書く。(2) 使った音源（サンプル）。Strudel の既定の音源は Strudel 本体とは別のライセンスで、表記が要るものがある。例: 既定の piano は CC BY 3.0（Salamander Grand Piano V3、作者 Alexander Holm）で、使っていれば説明欄に足す。一覧は [dough-samples](https://github.com/felixroos/dough-samples/blob/main/README.md)
