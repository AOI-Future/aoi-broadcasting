# ループ映像運用（差し替え）

Suno Visual は使わない。Antigravity（nano-banana2 等）や Gemini で生成した動画を圧縮して配備する。

## 仕様

| 項目 | 値 |
|------|-----|
| 尺 | **Ch1 15 秒** / Ch2 60–120 秒 |
| アスペクト | 16:9 |
| 配置 | `/opt/suno-mcp/music_data/chN/video/` に **複数本可**（配信側が `VIDEO_SHUFFLE` でローテ） |
| 推奨本数 | **Ch1: 8 本（15s×8 ≈ 2 分）** / Ch2: 4–6 本 |
| ポリシー | `--replace-set` で週次セット差し替え / `--append` で追加 |

## 圧縮（現行正本）

```bash
ffmpeg -i input.mp4 -c:v libx264 -crf 28 -r 10 \
  -vf scale=1280:720 -an -movflags +faststart \
  chN_week_YYYYWww_compressed.mp4 -y
```

配信コンテナはこれをさらに 720p / 24fps / 1500k FLV に再エンコードして RTMP 出力する。

クリップ切替は concat のため、エンコード時に両端へソフトフェードを焼く。Ch1 の 15 秒クリップは `VIDEO_FADE_SEC=0.5`（長いフェードだとクリップの大半が溶ける）。Ch2 は既定 `1.5`。`0` で無効。

## 週次ブリーフ方針

その週の 10 曲バッチの共通ムードから 1 本:

- **Ch1**: **80sアニメ調で揃える**（実写／フォトリアルは混ぜない）。セル画、冬のコート・タクシー車窓・雨窓・湾の夜景。夏のプール／ヤシは使わない。CRT は弱め。歌詞・テロップなし。動きはゆっくり。
- **Ch2**: 深夜のデスク、雨窓、抽象的な液体・光の流れ、落ち着いたフォーカス。攻撃的なフラッシュは避ける。

## 配備手順

1. 圧縮ファイルを作成
2. `video/` 内の既存 `*.mp4` / `*.mov` を削除
3. 新ファイルを配置
4. `docker compose restart chN`（または次サイクルの video cache 再生成を確認）

## 完成までのマイルストーン

| ID | 内容 | 状態 |
|----|------|------|
| V0 | 圧縮仕様 + `deploy_video.sh` | 完了 |
| V1 | 現行ループが ch1/ch2 `video/` で配信中 | 完了 |
| V2 | Ch1 新ループ生成（Antigravity/Gemini） | ブリーフ: `ops/rotation/drafts/video-briefs/ch1-2026-W48.md` |
| V3 | Ch2 新ループ生成（同） | ブリーフ: `ops/rotation/drafts/video-briefs/ch2-2026-W48.md` |
| V4 | 圧縮 → 差し替え → restart | `deploy_video.sh`（shugo・素材待ち） |
| V5 | 週次への組み込み | `ops/rotation/RUNBOOK-remaining.md` 節 C |

完成: V2+V3 素材が V4 で両チャンネルに入り、週次差し替え可能であること。
