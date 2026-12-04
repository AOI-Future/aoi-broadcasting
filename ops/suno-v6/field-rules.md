# Suno V6 フィールドルール

公式はタグ一覧を公開していない。以下は Suno FAQ・第三者実測（2026-10〜11）と、運用者のメタタグ実例を統合した**運用正本**。

## 3 フィールド

| フィールド | 役割 | 目安上限（第三者実測） |
|------------|------|------------------------|
| **Style** | 音そのもの：ジャンル、BPM、楽器と奏法、ボーカル性格、空間・ミックス、ムード | ≈ 1000 文字 |
| **Lyrics** | 歌う言葉 ＋ セクション演出。深い構造指示（SONG_PROMPT 相当）もここ | ≈ 5000 文字 |
| **Exclude Styles** | 出したくない要素。短い語の列挙 | ≈ 1000 文字 |

生成時は **Variety = 0**（スタイル文をモデルに書き換えさせない）。

## Style

- 肯定表現のみ。`No trap drums` のような否定は Exclude へ。
- 推奨順: 言語/地域感 → ジャンル → BPM・拍子 → コア楽器 → ボーカル（Ch1）or instrumental（Ch2） → 空間・ミックス → ムード。
- アーティスト名は書かない（ブロック／書き換えされやすい）。時代・機材・奏法で記述する。
- カンマ区切りタグ列と短文のどちらも可。本運用は**密度の高いカンマ列**を正とし、足りないとき短文を足す。

## Lyrics

### 効きやすいタグ（V6）

- セクションヘッダ + パイプ演出: `[Chorus | full voice, hook up front]`
- 複数ボーカル: `[Singer A, female]` / `[Singer B, male]` / `[Both]`（行単独）
- 短いインライン演出（曲あたり 0–4）: `[beat stops]`
- 終端: `[End | clean ending]`

### 効きにくい／避ける

- Lyrics 内の単独 `[Genre:]` `[Tempo:]` `[Mood:]` → Style へ移す
- `[Chorus x2]` / `(x2)` → コーラス全文を再掲
- カッコ内の英語指示 `(softly)` → 歌われやすい。演出はヘッダの `|` 側へ

### 本運用の深度フォーマット

運用者実例に合わせ、Lyrics には次を載せてよい（文字数内に収める）:

```text
<SONG_PROMPT>
<HEADER>
[TITLE: ...]
[STYLE: ...]
[MOOD: ...]
[TEMPO: ...]
[INSTRUMENTATION: ...]
</HEADER>

<CORE-SOUND-ATTRIBUTES>
[DRUMS: ...]
[BASS: ...]
...
</CORE-SOUND-ATTRIBUTES>

<STRUCTURE>
[INTRO: ... | 演奏ロール記述]
（歌詞またはインスト指示）
[VERSE_1: ...]
...
[End | clean ending]
</STRUCTURE>
</SONG_PROMPT>
```

- **Ch1**: STRUCTURE 内に日本語詞を配置。男女デュエット等は voice タグと STYLE の両方で拘束。
- **Ch2**: 歌詞なし。STRUCTURE はバー数・ドラム／ベース／パッドのロールのみ。Style と Exclude で `instrumental` / `vocals` を明確化。

セクション演出は **Lyrics ヘッダと Style の両方に同じ内容を短く重ねる**（二重拘束）。

## Exclude

- `No` / `without` を付けず、排除したい要素名だけ列挙。
- 長くしすぎない（5–12 語程度が扱いやすい）。
- チャンネル固定セット + 曲固有の追加 1–3 語。

## キャプション／著作権

Suno UI のキャプションや style リンク群は生成後メタとして付与可能。MCP ペイロードの必須 3 フィールドとは分離する。

推奨フッタ（生成メタ／公開面）:

```text
© YYYY Shugo Nozaki All Rights Reserved.
Unauthorized use, reproduction, or distribution of lyrics, prompts, or associated material is strictly prohibited.
歌詞・プロンプト・関連資料の無断使用・複製・配布を固く禁じます。
```

## QC チェックリスト（生成ごと）

- [ ] Variety = 0
- [ ] Style に否定文がない
- [ ] Exclude にチャンネル固定セットが入っている
- [ ] Lyrics が上限内、コーラス再掲がある（Ch1）
- [ ] `[End | ...]` がある
- [ ] Ch2 は instrumental が Style にあり、Exclude に vocals/singing
- [ ] アーティスト名がない
