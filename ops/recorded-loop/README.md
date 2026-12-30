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

**結果: 3-A で色のタグを直した `livecode-90min-ch2.mp4` は、照合の全項目に合格した**（MacBook Pro で実施。1,272,384,178 バイト、sha256 `d98540fa445701c84657198bf80b618caccb3fd57b88c944c9b282eac8d8b306`）。再エンコード（3-B）は要らなかった。下の表は直す前の値。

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
| refs、時刻の乱れ、映像と音の始まり・終わりの差、ファイルの欠け | — | 照合スクリプトで合格 |

## 3. 収録を仕様に合わせる（MacBook Pro）

**まず A。** 色のタグだけを書き換える。画も音もデータは変わらない（素材で、復号した画と音声データの一致を確認済み）。

```bash
ffmpeg -i livecode-90min-master-g48.mp4 -map 0:v:0 -map 0:a:0 -c copy \
  -color_primaries bt709 -color_trc bt709 -colorspace bt709 \
  -bsf:v h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1 \
  -movflags +faststart livecode-90min-ch2.mp4
python3 ops/recorded-loop/check_recording.py livecode-90min-ch2.mp4
```

`-color_*` と `-bsf:v` は両方要る。前者は mp4 の色情報、後者は配信先に届く H.264 の中の色情報を直す。

**A のあとの照合で、映像の項目に不合格が残ったときだけ B。** 再エンコードなので、`-g48` 版ではなく、その前の元の収録から作る（画質の劣化を重ねないため）。音はそのまま。

```bash
ffmpeg -i <元の収録>.mp4 -map 0:v:0 -map 0:a:0 \
  -vf "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709" \
  -c:v libx264 -preset slow -profile:v high -level:v 3.1 \
  -b:v 1500k -maxrate 1600k -bufsize 1600k -g 48 -keyint_min 48 -sc_threshold 0 \
  -c:a copy -movflags +faststart livecode-90min-ch2.mp4
python3 ops/recorded-loop/check_recording.py livecode-90min-ch2.mp4   # B のあとも必ず照合し直す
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

上から順に行い、確認が通らなければそこで止める。手順7までは、流れている映像と音は変わらない。**`docker logs` をそのまま表示しない**（ffmpeg の出力に配信キーが入る）。

VPS での作業は `ssh contabo`（shugo）で、`cd ~/services/aoi-broadcasting` してから行う。月曜 03:15〜06:00 は週次の自動処理と重なるので避ける。

| # | すること | 確認 |
|---|---|---|
| 1 | MacBook Pro で 3-A を行い、照合する（済み） | 全項目が合格（終了コード 0） |
| 2 | 映像回転を止める PR を用意する: `ops/visual-rotation/config.json` の `channels.ch2.enabled` を `false` に。日次と週次の両方で CH2 だけが止まる。**収録ループ中は `deploy_video.sh ch2 ...`（既定が `--replace-set`）を実行しない**。理由はルートの README「映像回転と replace-set を止める」 | PR の差分が `ch2` の1行だけ |
| 3 | PR #27 と手順2の PR をマージし、VPS で `git pull --ff-only`（5-3） | `git status --porcelain` が空、CH2 の `enabled` が `False` |
| 4 | staging にある収録を、sha256 を確かめてから置く（5-4） | `OK: 置いた` が出る |
| 5 | 今のイメージに名前を付けて残し、ビルドする（5-5） | `OK: ビルドした` が出る |
| 6 | コンテナの中で、配信に送らずに試す（5-6） | 照合が全項目合格、収録のパスが出る、`OK: 書き出せた` が出る |
| 7 | 配信の題名と説明欄を直す（6章） | YouTube Studio と Kick の画面 |
| 8 | 切り替える（5-8）。**ここで配信が数十秒切れる** | 下の「切り替え後の確認」 |

任意の確認（手順4の前に MacBook Pro で。全編を復号するので数分かかる）: 何も表示されずに終われば、壊れたコマはない。

```bash
ffmpeg -v error -i output/livecode-90min-ch2.mp4 -f null -
```

以下はすべて VPS で行う。ファイル名は変数にせず、そのまま書いてある。別の収録を使うときは、名前と sha256 を書き換える。

```bash
# 5-3 取り込み
cd ~/services/aoi-broadcasting
git pull --ff-only && git status --porcelain
python3 -c "import json; print(json.load(open('ops/visual-rotation/config.json'))['channels']['ch2']['enabled'])"   # False

# 5-4 staging から置く。sha256 が違えば移さない。同名のファイルがあれば上書きしない
cat > /tmp/livecode-90min-ch2.sha256 <<'EOF'
d98540fa445701c84657198bf80b618caccb3fd57b88c944c9b282eac8d8b306  livecode-90min-ch2.mp4
EOF
install -d -m 755 /opt/suno-mcp/music_data/ch2/recorded
(cd /home/shugo/nictia-staging && sha256sum -c /tmp/livecode-90min-ch2.sha256) &&
  test ! -e /opt/suno-mcp/music_data/ch2/recorded/livecode-90min-ch2.mp4 &&
  mv -n /home/shugo/nictia-staging/livecode-90min-ch2.mp4 /opt/suno-mcp/music_data/ch2/recorded/ &&
  chmod 644 /opt/suno-mcp/music_data/ch2/recorded/livecode-90min-ch2.mp4 &&
  (cd /opt/suno-mcp/music_data/ch2/recorded && sha256sum -c /tmp/livecode-90min-ch2.sha256) &&
  echo 'OK: 置いた'

# 5-5 ビルド。before-recorded が既にあれば止まる（2回目に新しいイメージで上書きしないため）
cd ~/services/aoi-broadcasting
if docker image inspect aoi-broadcasting-ch2:before-recorded >/dev/null 2>&1; then
  echo '中止: before-recorded が既にある'
else
  docker tag aoi-broadcasting-ch2:latest aoi-broadcasting-ch2:before-recorded &&
    docker compose build ch2 && echo 'OK: ビルドした'
fi

# 5-6 試す（配信先には送らない）
cd ~/services/aoi-broadcasting
docker compose run --rm --no-deps -T ch2 \
  python - /data/music/recorded/livecode-90min-ch2.mp4 < ops/recorded-loop/check_recording.py
docker compose run --rm --no-deps -T -e RECORDED_LOOP_FILE=livecode-90min-ch2.mp4 ch2 \
  python -c 'import main; print(main.recorded_loop_source())'
docker compose run --rm --no-deps -T ch2 \
  ffmpeg -v warning -nostdin -y -t 20 -i /data/music/recorded/livecode-90min-ch2.mp4 \
  -map 0:v:0 -map 0:a:0 -c copy -tag:v 7 -tag:a 10 \
  -f tee '[f=flv]/tmp/a.flv|[f=flv]/tmp/b.flv' && echo 'OK: 書き出せた'

# 5-8 切り替え。設定の行が、期待する値で1行だけのときに限り、コンテナを作り直す
cd ~/services/aoi-broadcasting
grep -q '^RECORDED_LOOP_FILE=' .env.ch2 ||
  printf '\nRECORDED_LOOP_FILE=livecode-90min-ch2.mp4\n' >> .env.ch2
if [ "$(grep '^RECORDED_LOOP_FILE=' .env.ch2)" = 'RECORDED_LOOP_FILE=livecode-90min-ch2.mp4' ]; then
  bash ops/recorded-loop/recreate_ch2.sh   # restart では .env.ch2 を読み直さない
else
  echo '中止: .env.ch2 の RECORDED_LOOP_FILE が違う'
fi
```

- 5-5 が「中止」になったとき: `before-recorded` は最初に残した切り替え前のイメージなので、そのまま使う。ビルドだけやり直すなら `docker compose build ch2`
- 5-8 が「中止」になったとき: `.env.ch2` の `RECORDED_LOOP_FILE` の行を直してから、もう一度行う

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
   cd ~/services/aoi-broadcasting
   sed -i '/^RECORDED_LOOP_FILE=/d' .env.ch2
   bash ops/recorded-loop/recreate_ch2.sh
   ```

2. **イメージごと前に戻す**

   ```bash
   cd ~/services/aoi-broadcasting
   docker tag aoi-broadcasting-ch2:before-recorded aoi-broadcasting-ch2:latest
   bash ops/recorded-loop/recreate_ch2.sh --no-build
   ```

   配信用フォルダのコードは新しいまま残る。このあと `docker compose build ch2` や `up --build` をすると、また新しい `main.py` のイメージになる。古いコードのままにするなら、PR #27 を取り消す PR をマージして `git pull --ff-only` する

3. **映像回転を戻す**: `channels.ch2.enabled` を `true` に戻す PR をマージし、`git pull --ff-only`。`deploy_video.sh ch2` も使ってよくなる
4. 題名と説明欄を元に戻す

収録が使えないときや、ffmpeg が60秒もたずに5回続けて終わったときは、手を出さなくても通常の再生に戻る。`recorded/` のファイルは残しておいて害はない。

## 6. 題名と説明欄の案

`.env.ch2` の `YOUTUBE_BROADCAST_*` は、配信枠を作り直すときにだけ使われる。今の枠は YouTube Studio で、Kick は Kick の画面で直す。枠の作り直しに備え、`.env.ch2` にも同じ内容を入れる（改行は `\n`）。AI 開示の設定は今のまま変えない。

今の題名・説明（Liquid DnB の作業用 BGM）は収録の内容と合わないので、期間中は差し替える。

```
NICTIA のライブコーディング演奏の収録（約103分）を、繰り返し流しています。
A recorded live coding performance by NICTIA, playing on a loop.

演奏に使ったソフト / Made with Strudel (@strudel/web 1.4.0, unmodified)
https://strudel.cc
Strudel source code: https://codeberg.org/uzu/strudel
Strudel is free software, licensed under the GNU AGPL v3.0 or later.

ドラムの音はすべて自作の合成音です。
All drum samples were synthesized by NICTIA.
```

表記について（法的な助言ではない）:

- 使ったのは `@strudel/web` 1.4.0 で、改変していない（npm の表示は AGPL-3.0-or-later）。サンプルは自前で合成したドラム5種だけなので、Strudel の既定の音源についての表記は要らない
- AGPL が対象にするのは Strudel のプログラムで、演奏した音や録画に自動で及ぶものではないと読んでいる。上は、画面に写るソフトの出所とライセンスを示すための表記

## 7. 切れ目なしで回す

既定（`RECORDED_LOOP_PLAYS=1`）は1周ごとに ffmpeg を起動し直すので、送信が約6秒切れる。回数を増やすと、1本の接続のまま頭に戻る。切断のあとの待ちを直した `main.py` が要るので、初回はビルドする。

**ファイルを1つ作り直す。** AAC の頭には、プレーヤーが読み飛ばす助走（と末尾の詰め物）がある。`-c copy` はそれも送るので、そのまま繰り返すと継ぎ目ごとに約70ミリ秒の余分な音が挟まる。`make_loop_file.py` はその数パケットだけを除く（映像と残りの音は同じデータ）。手では呼ばず、nictia-studio の `finish_loop.py` に任せる（`finish_mix.py --target ch2` が最後に呼ぶ）。この道具で `-loop.mp4` を作り、形式と、拍のずれ・音の途切れ・映像の飛びを測り、合格したときだけ配信用の名前にして、証 `<名前>-loop.mp4.gate.json` を隣に残す。

```bash
# 自分の中の受け口に送り、継ぎ目を測る。配信先には送らない。89分までは早送りし、継ぎ目は実時間でまたぐ
python3 ops/recorded-loop/seam_test.py livecode-90min-vol2-ch2-loop.mp4 --plays 3 --burst 5340 --seconds 240
```

反映するのは、証があり、sha256 が合う動画だけにする（`verify_proof.py` が確かめる）。証は動画と一緒に転送する。証を手で書かない。`finish_loop.py` が書く項目（計測値、照合の版など）が欠けた証と、コミットしていない変更のある道具で作った証は止まる。署名は無いので、全部の項目をわざと真似た証までは防げない。

**回数は、合計が7日になる数にする**（90分なら 112）。合計は20日を超えない。送信の時刻は 32 ビットのミリ秒で、24.8 日を過ぎると壊れる（手元で再現した）。回数が終わると今までどおり約6秒切れて、頭から始まる。

配信先が1つのチャンネル（CH2 は YouTube だけ）で使う。接続が切れると ffmpeg がすぐ終わり、`main.py` が5秒後につなぎ直して頭から流す。60秒以上流れたあとの切断なら、何度目でも待ちは5秒。すぐ終わる失敗が続くときだけ 10、20、40、60 秒と延びる。配信先が2つ以上だと、片方だけ切れたときに ffmpeg が終わらず、残りの回数が終わるまで戻らない。

`seam_test.py` は、1秒を超える休止を、送信側が黙っていた（`sender was silent`）か、受け口がデータを受け取らなかった（`receiver held the data up`）かに分けて出す。後者は測り直す。この記録を足す前に、56秒の休止が1度出た。再現せず、どちら側の休止だったかも分からない。

### 反映（VPS）

上から順に行い、`OK` が出なければそこで止める。`docker logs` と `.env.ch2` をそのまま表示しない（配信キーが入っている）。

```bash
# 7-1 ファイルと証を置く（どちらも staging へ転送済みのもの）。証が無いか sha256 が違えば置かない。同名があれば上書きしない
F=livecode-90min-vol2-ch2-loop.mp4   # 反映する動画。7-3 でも使う
D=/opt/suno-mcp/music_data/ch2/recorded; S=/home/shugo/nictia-staging; P=$F.gate.json
git -C ~/services/aoi-broadcasting fetch origin main &&
  git -C ~/services/aoi-broadcasting show origin/main:ops/recorded-loop/verify_proof.py > /tmp/verify_proof.py &&
  python3 /tmp/verify_proof.py "$S/$F" && test ! -e "$D/$F" && test ! -e "$D/$P" &&
  mv -n "$S/$P" "$S/$F" "$D/" && chmod 644 "$D/$F" "$D/$P" &&
  python3 /tmp/verify_proof.py "$D/$F" && echo 'OK: 置いた'

# 7-2 コードを取り込んでビルドする（復帰待ちの直しが main.py に入っている）。CH1 はビルドも作り直しもしない
cd ~/services/aoi-broadcasting
# 切り替え前のイメージに付ける名前は、最初の1回だけ付ける。失敗したら、直してからこの 7-2 をそのままやり直してよい
if ! git pull --ff-only; then
  echo '失敗: git pull。ビルドしていない'
elif ! docker image inspect aoi-broadcasting-ch2:before-seamless >/dev/null 2>&1 &&
  ! docker tag aoi-broadcasting-ch2:latest aoi-broadcasting-ch2:before-seamless; then
  echo '失敗: 切り替え前のイメージを残せない。ビルドしていない'
elif docker compose build ch2; then
  echo 'OK: ビルドした'
else
  echo '失敗: ビルド。流れている配信は変わっていない'
fi

# 7-3 証をもう一度確かめ、控えを取って設定を変え、2行が期待どおりで1行ずつのときに限り作り直す。ここで配信が十数秒切れる
if ! python3 ops/recorded-loop/verify_proof.py "${D:?7-1 の F と D を先に入れる}/${F:?}"; then
  echo '中止: 証と合わない。.env.ch2 は変えていない'
elif ! cp -p .env.ch2 .env.ch2.bak-before-seamless; then
  echo '中止: 控えを取れない。.env.ch2 は変えていない'
elif sed -i -e "s/^RECORDED_LOOP_FILE=.*/RECORDED_LOOP_FILE=$F/" -e '/^RECORDED_LOOP_PLAYS=/d' .env.ch2 &&
  printf '\nRECORDED_LOOP_PLAYS=112\n' >> .env.ch2 &&
  [ "$(grep -E '^RECORDED_LOOP_(FILE|PLAYS)=' .env.ch2)" = "RECORDED_LOOP_FILE=$F
RECORDED_LOOP_PLAYS=112" ]; then
  # この間だけ CH2 の見張りを止め、終わったら戻す。作り直す前に終われば、設定も控えから戻る
  if PROOF_CHECKED=1 RESTORE_ENV=.env.ch2.bak-before-seamless bash ops/recorded-loop/recreate_ch2.sh; then
    echo 'OK: 切り替えた'
  else
    echo '失敗: 上の行を見る。配信と見張りの状態を先に確かめる'
  fi
else
  cp -p .env.ch2.bak-before-seamless .env.ch2 &&   # 変えた行を残すと、監視が作り直したときに使われる
    echo '中止: .env.ch2 の収録ループの行が違う。控えから戻した。コンテナは作り直していない'
fi
```

`recreate_ch2.sh` は、CH2 の見張り（`aoi-broadcasting-watchdog@ch2.timer`）を作り直しの間だけ止める。止めないと、5分ごとの実行が十数秒の停止に重なり、「停止を検知→起動」と誤って知らせる（2026-12-30 に1度出た）。

- 成功、失敗、途中の中断のどれでも、終わるときに見張りを戻し、動いていることを確かめる。スクリプトごと消えても、15分後に戻す予約が残る。端末が再起動したときは、timer が有効のままなので自動で動く
- 見張りが動いている最中なら、終わるまで最大2分待つ。終わらなければ、コンテナに触らず終了コード 2 で止まる。急いで戻したいときだけ、`docker compose up -d --no-deps --force-recreate ch2` を直接使う（誤った通知が1度出ることがある）
- `RESTORE_ENV` に控えを渡すと、コンテナに触る前に終わったとき（途中の中断も含む）、`.env.ch2` を控えから戻してから見張りを動かす。強制終了（SIGKILL）のときだけは戻らないので、手で戻す。控えが無いか読めないときは、始めずに終了コード 2 で止まる
- 直接動かすと、流す動画の合格の証を見ていないと警告を出す（止めない）。7-3 は証を確かめてから `PROOF_CHECKED=1` を付けて呼ぶ。手では付けない
- CH1 の見張りは止めない

### 反映後の確認

```bash
# 直後: 「Recorded loop: <反映した動画> (112 play(s) per run)」が出て、ERROR が出ないこと
docker logs --since 5m aoi-broadcasting-ch2 2>&1 | grep -v rtmp | grep -E 'Recorded loop|ERROR|exited'
# CH2 の見張りが動いていること（active と出る）
systemctl --user is-active aoi-broadcasting-watchdog@ch2.timer
# healthy で、CH1 の起動時刻が変わっていないこと
docker inspect -f '{{.Name}} {{.State.Health.Status}} {{.State.StartedAt}}' aoi-broadcasting-ch1 aoi-broadcasting-ch2
```

- 直後と10分後: YouTube の視聴画面で、映像と音が進んでいる
- 約95分後: 上の1つ目を `--since 100m` でもう一度。最初の `Recorded loop` だけで `exited` が無ければ、送信をつないだまま頭に戻っている。視聴画面で時計が頭に戻り、流れ続けていることも見る

### 戻す

前に流していた動画へ戻すときは、証を求めない（証を残し始める前の動画には無い）。下は1本目へ戻す例。1本目は 17分15秒から約22こま止まるので、急いで戻すときだけに使う。

```bash
cd ~/services/aoi-broadcasting
sed -i -e 's/^RECORDED_LOOP_FILE=.*/RECORDED_LOOP_FILE=livecode-90min-v3-ch2.mp4/' -e '/^RECORDED_LOOP_PLAYS=/d' .env.ch2
[ "$(grep -E '^RECORDED_LOOP_(FILE|PLAYS)=' .env.ch2)" = 'RECORDED_LOOP_FILE=livecode-90min-v3-ch2.mp4' ] &&
  bash ops/recorded-loop/recreate_ch2.sh
```

新しいイメージのままで前の動きに戻る。イメージも戻すときは、先に `docker tag aoi-broadcasting-ch2:before-seamless aoi-broadcasting-ch2:latest` を行い、`recreate_ch2.sh` に `--no-build` を付ける。

## 8. 使った収録を YouTube に残す

収録を差し替えたら、前と同じ形で NICTIA のチャンネル（CH2 のライブと同じ）に動画として上げる。

1. `recorded/` のファイルの sha256 が、照合したものと同じことを確かめる
2. VPS で YouTube Data API の `videos.insert` を使い、**非公開**で上げる。Python は `ops/yt-venv`、認証は `ops/credentials/token_ch2.json`（値は表示しない）。先に `channels.list(mine=True)` の ID がライブのチャンネルと同じこと、同じ題名の動画がないことを確かめる。配信と回線を分け合うので、約5MB/秒に抑える
3. 題名は `NICTIA Live Coding Techno Mix #<回> (90 min) — <使い始めた日>`。説明欄には、いつから CH2 で使ったか（日本時間）、長さと曲数、AI のライブコーディングによる収録であることを日英で書く。「子ども向けではない」にし、ほかは既定のまま
4. 処理が終わり、長さが合い、再生できることを確かめてから **公開** にする。ログインしていない状態で視聴ページを開いて確かめる
5. サムネイルは `make_thumbnail.py` で作る（Pillow が要る）。明るく、コードと映像の両方が見える秒を2〜3か所試し、168x94 に縮めても読めるものを選んで `thumbnails.set` で付ける
   `python3 ops/recorded-loop/make_thumbnail.py <収録>.mp4 <秒> <回> out.jpg --font ~/Library/Fonts/HackNerdFontMono-Bold.ttf`（1回目は 5180 秒）
6. ライブの説明欄の「いま流れているもの」も新しい収録に合わせる。`videos.update(part=snippet)` は送らなかった項目が消えるので、今の題名・カテゴリ・言語・タグを読んでそのまま送り返す

`.env.ch2` の `YOUTUBE_BROADCAST_DESCRIPTION` は、配信枠を作り直すときに使われる。直していなければ、作り直しで古い説明に戻る。
