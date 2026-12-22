NICTIA Radio 週次バッチ（無人実行・systemd aoi-weekly-batch）。

ops/rotation/PLAN-2027-01.md を読み、「毎週月曜（このスレッド）」の手順どおりに実行する。実行日の判定はラッパー側で済んでいる。

1. account-usage でダウンロード残を確認する。予備 4 を残せないなら、その週は曲数を減らすか延期する
2. 作る曲数は、この指示の末尾の「今回の曲数」に従う。0 曲の ch は、案出しも生成もマニフェストもしない
   Prompt Composer で対象の ch それぞれ 10 案を作る。直近 8 週のタイトルと重複させない
3. audio-create（v6, variety=0, duration=240）→ wait → 厳しい listen QC。基準は references/qc-checklist.md の生成後ゲート。vocal chops・英語ラップ・neurofunk・3:45 より前に終わるもの・本編中の長い無音は不合格。微妙なものは入れない
4. 合格したクリップだけ WAV にして ops/suno-feed/ingest_clip.py（--limit 60）で取り込む。ダウンロード URL は出力しない
5. マニフェスト ops/rotation/chN-YYYY-Www.json を書き、各 ch の件数だけを報告する

守ること:
- 採用の上限は「今回の曲数」。合格がそれに届かなくても無理に埋めない
- Visuals / video-* は呼ばない
- 追いつきや遅れの回収はしない。ダウンロード予備 4 を使った充填もしない
- 最後に、各 ch の採用数・不合格数・ダウンロード残を 1 ブロックで出力する。同じブロックに `/var/tmp/aoi-broadcasting/visual-weekly-report.txt` の1行をそのまま足す（live の visual-rotation が成功時と週次 pipeline で書く共有ファイル。orca-control の checkout 内の state は見ない）。ファイルが無ければ「映像入れ替えの記録なし」。映像の生成・差し替えはしない
