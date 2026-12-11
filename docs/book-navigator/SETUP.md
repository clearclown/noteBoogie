# セットアップ

## 1. 前提ツール

| ツール | 用途 | 備考 |
|---|---|---|
| macOS + Apple Silicon | OCR の MPS 加速 | Intel/Linux でも CPU で動作（遅い） |
| Rust 1.96（rustup） | gateway / PDF変換 | Homebrew の rustc 1.95 では不可。`gateway/rust-toolchain.toml` が自動選択 |
| Python 3.11+ / uv | API・sidecar・スクリプト | `uv sync --group sidecar` |
| Node 22 / npm | フロント | `cd frontend && npm ci` |
| Docker または Podman | SurrealDB | `examples/docker-compose-dev.yml` を使用 |
| protoc | gateway のビルド（gRPC codegen） | `brew install protobuf` |
| poppler または ImageMagick | PDF ラスタライズ | `brew install poppler` |

## 2. 姉妹リポ（PDF変換）

```bash
cd ..   # noteBoogie の親ディレクトリ
git clone https://github.com/clearclown/Rust_DN_SuperBook_PDF_Converter
cd Rust_DN_SuperBook_PDF_Converter/superbook-pdf

# YomiToku 用 venv は ai_bridge/ai_venv に置く（この場所は規約。他の場所では検出されない）
uv venv ai_bridge/ai_venv
ai_bridge/ai_venv/bin/pip install yomitoku torch

# 動作確認（MPS が True なら加速有効）
ai_bridge/ai_venv/bin/python -c "import torch; print(torch.backends.mps.is_available())"
```

`Makefile` の `SUPERBOOK` 変数が `../Rust_DN_SuperBook_PDF_Converter/superbook-pdf` を指しています。別の場所に置く場合は `make convert-book SUPERBOOK=/path/to/superbook-pdf ...` で上書きしてください。

## 3. 環境変数（.env）

`.env.example` をコピーして作成します。Book Navigator が使うもの:

| 変数 | 用途 |
|---|---|
| `ANTHROPIC_API_KEY` | 台本生成・図の vision キャプション（claude-sonnet-5） |
| `GOOGLE_API_KEY` | TTS（gemini-3.1-flash-tts-preview）と埋め込み（gemini-embedding-001） |
| `DEEPSEEK_API_KEY` | （任意）eval_transcript の低コスト比較。**キー名は DEEPSEEK_API_KEY**（DEEP_SEEK_… ではない） |
| `SURREAL_URL` ほか | DB 接続（既定で compose の SurrealDB に一致） |
| `GATEWAY_BIND_ADDR` | gateway の bind（既定 127.0.0.1:8088） |
| `SIDECAR_GRPC_ADDR` | gateway→sidecar（既定 http://127.0.0.1:50069） |
| `NEXT_PUBLIC_GATEWAY_URL` | フロント→gateway の上書き（未設定ならアクセス元ホスト名から実行時導出、frontend 側の env） |
| `MENTOR_TTS_VOICE` | 師匠回答の読み上げボイス（既定 kore） |
| `SIDECAR_GATE` / `SIDECAR_GATE_THRESHOLD` | 台本の品質ゲート（既定 ON / 閾値 0.6）。未達は批評付き再生成1回→棄却 |
| `SIDECAR_NARRATION_CHUNK_CHARS` / `SIDECAR_NARRATION_FIGURES` | 朗読モードの1回あたりのTTS文字数（既定500・最小80）と、図キャプションを読むか（既定 ON） |
| `SUPERBOOK_DIR` | GUI 取り込みジョブが使うコンバータの場所（既定 ../Rust_DN_SuperBook_PDF_Converter/superbook-pdf） |
| `ASK_EVIDENCE_FLOOR` / `MENTOR_EVIDENCE_FLOOR` | Self-RAG の根拠下限（既定 0.4）。検索類似度がこれ未満なら「根拠なし」と正直に断る |

`DATA_FOLDER` は Open Notebook 本体が `./data` に固定しているため、**gateway もリポジトリルートから起動する**必要があります（`make book-stack` はそうなっています）。

## 4. サービス起動

```bash
make book-stack   # SurrealDB + API(:5055) + worker + sidecar(:50069) + gateway(:8088)
make run          # フロント(:3000)（別ターミナル）
```

- API 起動時にマイグレーション（24〜28 含む）が自動適用されます
- **worker（surreal-commands）が埋め込みジョブを処理**します。worker 無しだと取り込み後の埋め込みが進みません
- 停止は `make stop-all`

## 5. モデル登録（初回のみ）

```bash
uv run --env-file .env python scripts/setup_book_navigator_models.py \
  --provider anthropic --language-model claude-sonnet-5 \
  --tts-provider google --tts-model gemini-3.1-flash-tts-preview \
  --set-defaults
```

- `book_navigator`（episode profile）と `book_navigator_mentor`（speaker profile）にモデルをリンク
- `--set-defaults` で chat / transformation / tools / large_context / embedding / TTS の DefaultModels も一括設定（chat・ask・埋め込みに必須）
- モデルはクレデンシャル未リンクで登録され、実行時に環境変数のキーへフォールバックします

## 6. Docker / Podman で全部起動（Tailscale 対応）

ホストにツール群を入れずに全サービスをコンテナで動かす場合:

```bash
podman compose -f docker-compose.book.yml up -d --build   # docker compose でも可
```

起動するもの: SurrealDB / open_notebook（フロント:8502 + API:5055 + worker）/
sidecar（LLM+TTS, :50069 内部）/ gateway（:8088）。`./data` を全コンテナで共有します。

**Tailscale からのアクセス**: 5055/8088/8502 は 0.0.0.0 に公開されるため、同じ
tailnet の端末から `http://<マシンのtailscale名>:8502` でそのまま使えます。
フロントの gateway 接続先は**アクセス元のホスト名から実行時に導出**されるので
追加設定は不要です（SurrealDB:8000 のみ既定クレデンシャルのため localhost 限定）。

注意:
- PDF変換（superbook-pdf）はホスト側で実行します（MPS はコンテナから使えないため）。
  `make convert-book` → `make ingest-book` はホストで実行し、`./data` 経由で共有
- ホストで ingest した図の絶対パスは、gateway コンテナ側で `/app/data` に自動リマップされます
