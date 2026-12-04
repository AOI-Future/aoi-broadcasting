# WAV 取得（このスレッドの公式 MCP）

`audio-download` は **この Claude Code セッション（Sonnet 5.5）** の公式 `suno` MCP で実行する。`claude -p` や `cursor-agent` は使わない。

1. `audio-download` を `confirm` なしで呼ぶ。`requires_credit` なら確認後に `confirm: true`
2. 返ったファイル、または https URL を ingest する（URL はログに出さない）

```bash
cd /var/lib/orca-control/project/aoi-broadcasting

python3 ops/suno-feed/ingest_clip.py \
  --channel ch1 \
  --src /path/to/clip.wav \
  --title "タイトル" \
  --clip-id <CLIP_ID>
```

`--url` で MCP のダウンロード URL を渡してもよい。ingest は `deploy_tracks.py` 経由で Docker コピー（uid 1000, chmod 644, catalog≤60）する。orca から `/opt/suno-mcp/music_data` へ直接書き込めないことが前提。
