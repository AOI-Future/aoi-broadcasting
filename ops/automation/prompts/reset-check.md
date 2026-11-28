Suno ダウンロード枠のリセット確認（無人実行・systemd aoi-suno-reset-check）。

ops/rotation/PLAN-2026-12.md の「ダウンロード枠」を読み、suno MCP の account-usage を呼んで、ダウンロード残が 60 に戻っているかを確認する。

報告する内容（短く）:
- ダウンロード残、次回リセット日時、renews_on
- 60 未満なら差分と、11/30 の週次（両ch +7 = 14、予備 4）を予定どおり実行できるか

楽曲の生成・ダウンロード・ingest はしない。ファイルは書かない。
