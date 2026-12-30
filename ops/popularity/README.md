# どの曲が人気かを調べる記録（CH2 の収録ループ）

24時間のループ配信では、動画の中の時刻と配信の時刻が合わない。そこで「いつ、どの収録を頭から流し始めたか」と「1分ごとの視聴者数」を残し、後から曲ごとに集計する。

| ファイル | 役割 |
|---|---|
| `record.py ch2` | 動かし続ける記録係。`state/ch2/plays.jsonl` と `state/ch2/viewers.jsonl` に足していく（git には入らない） |
| `summarize.py state/ch2 --tracks <フォルダ>` | 曲ごとの表を出す。読むだけ |
| `aoi-song-popularity@.service` | 記録係の systemd ユニット（まだ有効にしていない） |

曲目は、nictia-studio の仕上げが動画の隣に出す `動画の名前.tracks.json`。動画の sha256 で結び付けるので、名前が同じでも中身が違えば使わない。

## 配信への影響

- `main.py`、Docker の設定、見張り、`recreate_ch2.sh` は変えていない。記録係はコンテナの外で動き、`docker logs` と `docker inspect` で読むだけ
- 記録係が止まっても、書き込めなくても、YouTube が答えなくても、配信は続く（`tests/test_popularity.py` で、本物の `main.py` が流している間に強制終了して確かめている）
- CPU は 20%、メモリは 300MB まで。収録の sha256 は、ファイルが変わったときだけ読む（約1GB）
- 配信先と鍵は記録しない。ffmpeg の出力は受け取らずに捨て、失敗は種類だけを残す

## 使う認証と回数

今ある `ops/credentials/token_ch2.json` を読むだけで、新しい鍵や権限は要らない。YouTube Data API を1日に約1,600回分使う（既定の上限は1日10,000。同じプロジェクトのほかの用途と合わせて数える）。

Kick は取らない。CH2 の配信先は YouTube だけで、公式の API には新しい鍵が要る。

## 動かし始める（反映の承認を受けてから）

```bash
cd ~/services/aoi-broadcasting && git pull --ff-only
ops/yt-venv/bin/python ops/popularity/record.py ch2 --once && tail -n 2 ops/popularity/state/ch2/*.jsonl   # 1回だけ試す
grep -c '"event": "start"' ops/popularity/state/ch2/plays.jsonl   # 1以上なら、流し始めが読めている。0 だと曲が付かない
cp ops/popularity/aoi-song-popularity@.service ~/.config/systemd/user/ && systemctl --user daemon-reload
systemctl --user enable --now aoi-song-popularity@ch2
```

コンテナは作り直さない。やめるときは `systemctl --user disable --now aoi-song-popularity@ch2`。

## 結果の読み方

- 「差」は、その曲の間の人数から同じ1周の平均を引いた値。90分の収録は1日にちょうど16周し、どの曲も毎日同じ時刻に流れるので、周ごとの平均との差で比べる
- 112周（90分の収録で丸7日）たまるまでは「まだ判定できない」と出る。たまった後は、差が誤差の幅を超えた曲だけ「高い」「低い」、ほかは「差は見えない」と出る。視聴者が数人のうちは、長くためても「差は見えない」が続くことがある
- この基準は、曲の差が無い合成データ（一定の人数、1日の波、増え続ける人数、平均1人の4通り、各200回）で、誤って「高い」「低い」が付いた回数が0だったことから決めた。同じデータで、10周・幅3倍なら10〜27%に付いた
- 人数がほとんどばらつかずに増え続けると、後ろの曲ほど高く出る。平均の人数が期間の中で何倍にもなったときは、`--since` で期間を分けて見る
- 人数は YouTube が数えた値で、どのくらい遅れて反映されるかは分からない。曲の変わり目の1〜2分は、前の曲の人数が混じりうる
- 視聴者数の項目が無い分は、視聴者 0 として数え、件数を表の下に出す。視聴者数を非公開にすると全部 0 になる
- 送信が切れて流し直したときは頭から数え直す。記録係が止まっていた間の開始時刻は、コンテナが作り直されていなければログから補う。その間の視聴者数は戻らない
