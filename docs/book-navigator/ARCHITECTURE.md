# アーキテクチャ

## 全体像

```
スキャンPDF（縦書き和書）
  │  superbook-pdf markdown（別リポ・Rust）
  │    PDFラスタライズ → 傾き/回転補正 → YomiToku OCR（MPS）
  │    章見出し検出（第N章 + フォントサイズ）/ 図切り出し / 表復元 / 読み順ソート
  ▼
本.md + images/ + book_manifest.json
  │  scripts/ingest_book.py（in-process、生テキストのHTTP APIは存在しないため）
  │    図→Claude visionキャプション → mdへ【図:…】埋め込み
  ▼
SurrealDB
  ├─ notebook / source(full_text) / reference
  ├─ book_figure（migration 25: 図＋キャプション＋章対応）
  ├─ source_embedding（workerが embed_source ジョブで生成）
  └─ audiobook / episode（migration 24/26/33: 章リンク・生成エラー・形式 mode）
  │
  ├─ FastAPI :5055 …… chat / ask（LangGraph）・章音声の配信・mentor REST（/api/mentor/*）
  ├─ MCP stdio …… scripts/book_mcp_server.py（search/ask/figures）
  └─ Rust gateway :8088（reinhardt-web）
        │  POST /audiobooks/generate（mode: commentary | narration）
        │    章分割（chapters.rs）→ 章episode作成 → tokio::spawn ループ
        │  POST /audiobooks/{id}/resume … 音声の無い章を再投入
        │  POST /chapters/{id}/retry …… 1章だけ再投入（生成中なら 409）
        │    生成中の章はプロセス内レジストリで claim し、二重生成を防ぐ
        ▼
     Python sidecar :50069（gRPC / protos/podcast.proto）
        解説: transcript LLM → **品質ゲート**（採点→未達なら批評付き再生成1回→棄却）→ TTS → mp3
        （採点は eval_transcript の正規表現指標。棄却は TTS 前 = 費用ゼロで止まる）
        朗読: 本文を読み上げ用に整形（sidecar/narration.py）→ 文単位で分割 → TTS → mp3
        どちらも生成前に clips/ を空にし、前回失敗分の断片が混ざらないようにする
        │  結果は gateway が episode に永続化（audio_file は PODCASTS_FOLDER 相対）
        ▼
     フロント :3000（Next.js）
        オーディオブックタブ: gateway からメタ/図、API :5055 から音声blob（認証付き）
```

## コンポーネントの責務

| コンポーネント | 責務 | 主要ファイル |
|---|---|---|
| gateway（Rust） | オーディオブックのCRUD・章分割・生成オーケストレーション・図API | `gateway/src/{handlers,repo,chapters,sidecar,models}.rs` |
| sidecar（Python） | LLM/TTS 実行（podcast-creator をラップ、Rust に等価物が無い部分だけ）・朗読用の本文整形 | `sidecar/{podcast_sidecar,podcast_runner,narration}.py` |
| export | 完成章の集約・ID3 タグ・章マーカー付き m4b | `scripts/export_audiobook.py` |
| ingest | 変換出力の取り込み・キャプション・埋め込み投入 | `scripts/ingest_book.py` |
| MCP | 蔵書ナレッジの外部公開 | `scripts/book_mcp_server.py` |
| mentor | 師匠グラフ（recall→respond→memorize、傾斜再ランク）と UI 用 REST（consult/speak/messages/memories/weights） | `open_notebook/graphs/mentor.py`, `api/mentor_service.py`, `api/routers/mentor.py` |
| 評価/最適化 | 台本採点・モデル比較・RLプロンプト改善 | `scripts/{eval_transcript,optimize_briefing}.py` |

## 章分割のガードレール（gateway/src/chapters.rs）

OCR本文の「ほぼ空の章」から LLM が尤もらしい台本を捏造する事故を防ぐ:

1. H1 が2つ以上あれば **H1のみ**で分割（H2は章内の節）
2. **連続する同名章をマージ**（柱＝ランニングヘッダの再検出対策）
3. **本文200字未満の章は次章へ折り込み**（目次ページ・前付け断片対策）

## 音声パスの契約（#1030 準拠）

- sidecar は絶対パスを返す → gateway が `episodes/<id>/audio/<id>.mp3` の**相対形**に変換して保存（`repo::relative_audio_path`）
- API は `PODCASTS_FOLDER`（`./data/podcasts` 固定）配下で解決・封じ込め検証して配信
- したがって **gateway はリポジトリルートから起動**する（`make book-stack` 参照）

## マイグレーション（本フォーク追加分）

| # | 内容 |
|---|---|
| 24 | `audiobook` テーブル、`episode` に audiobook/chapter_index/chapter_title、`book_navigator`/`book_navigator_mentor` プロファイル seed（speaker を先に seed し record link で参照） |
| 25 | `book_figure` テーブル、briefing への図ナレーション指示の追記（冪等ガード付き） |
| 26 | `episode.generation_error`（失敗の可視化） |
| 27 | `mentor_memory`（師匠の長期記憶: 質問・要点・参照本） |
| 28 | `mentor_message`（/mentor 表示用の会話生ログ）+ `mentor_source_weight`（本単位 0〜2 + 章単位の学習傾斜、source UNIQUE） |
| 29 | `slide_review`（スライドレビューの5軸採点・ゲート判定・pptx 原本パス） |
| 30 | `quality_event`（ゲート/Self-RAG 判定ログ = 閾値較正・報酬蒸留のデータ）+ `episode.feedback`（章の👍/👎） |

登録は `open_notebook/database/async_migrate.py`（ハードコード必須）。upstream が番号を消費するため、マージ時は**改番**が必要になることがある（16/17→24/25 の前例）。`tests/test_book_navigator_migrations.py` が番号ギャップを監視。

## テスト戦略

| レイヤ | 手段 |
|---|---|
| gateway 単体/統合 | `cargo test`。in-memory SurrealDB（kv-mem）+ reinhardt ServerRouter 直駆動 + **モック gRPC sidecar** で生成ループまで検証 |
| Python | pytest（repo_query/anthropic/LLM をモック）。ingest/sidecar/migrations/eval/optimizer/MCP/setup |
| フロント単体 | vitest + Testing Library（fetch/API モック、`e2e/` は除外） |
| フロント統合 | Playwright。**ネットワーク層で両オリジンをモックした密閉実行**（実バックエンド不要、CI は production ビルドで起動） |
| 変換（別リポ） | cargo test（1500+）+ CLI 統合テスト + bridge の stdlib unittest |

## 既知の制約・設計上の逸脱

- `<audio>` 要素はタブ内ローカル（ページ遷移で再生停止）。連続再生設定と本ごとの章ID・秒単位の再生位置を zustand persist で保存。「この章に質問」は同じ画面で一時停止・再開する（[ADR-008](../7-DEVELOPMENT/decisions/ADR-008-chapter-listening-questions.md)）
- `book_figure.path` は絶対パス保存 → コンテナ実行時は gateway が `/data/` 以降を `/app/data` に自動リマップ（`repo::remap_into_data_folder`、共有ボリューム前提）
- gateway の Path 抽出は percent-decode されない（reinhardt-web の仕様）→ 全 id ハンドラで `decode_id()` を通す。フロントは `encodeURIComponent` した record id を送る（実ブラウザ検証で発覚。密閉モックはエンコード済みURLに一致してしまい検出できなかった）
- フロント→gateway の接続先は `window.location.hostname` から実行時導出（`:8088`）。`NEXT_PUBLIC_GATEWAY_URL` は上書き用（開発時）。Tailscale クライアントからも追加設定不要
- ask は蔵書グローバル検索（notebook スコープ不可）。メンターAI 設計（ADVANCED_ROADMAP）ではむしろ利点として扱う
- 全量変換の manifest 章リストは柱の再検出でノイズを含む（オーディオブック側はガードレールで吸収。図の章対応の精度に影響）
- converter の `--include-page-numbers` / `--validate` / `--api-provider` は未配線（help に明示）
