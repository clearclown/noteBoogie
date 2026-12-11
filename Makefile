.PHONY: run frontend check ruff database lint api start-all stop-all status clean-cache worker worker-start worker-stop worker-restart
.PHONY: docker-buildx-prepare docker-buildx-clean docker-buildx-reset
.PHONY: docker-push docker-push-latest docker-release docker-build-local tag export-docs
.PHONY: release-test release-stack release-stack-down

# Get version from pyproject.toml
VERSION := $(shell grep -m1 version pyproject.toml | cut -d'"' -f2)

# Image names for both registries
DOCKERHUB_IMAGE := lfnovo/open_notebook
GHCR_IMAGE := ghcr.io/lfnovo/open-notebook

# Build platforms
PLATFORMS := linux/amd64,linux/arm64

database:
	docker compose up -d surrealdb

run:
	@echo "⚠️  Warning: Starting frontend only. For full functionality, use 'make start-all'"
	cd frontend && npm run dev

frontend:
	cd frontend && npm run dev

lint:
	uv run python -m mypy .

ruff:
	ruff check . --fix

# === Docker Build Setup ===
docker-buildx-prepare:
	@docker buildx inspect multi-platform-builder >/dev/null 2>&1 || \
		docker buildx create --use --name multi-platform-builder --driver docker-container
	@docker buildx use multi-platform-builder

docker-buildx-clean:
	@echo "🧹 Cleaning up buildx builders..."
	@docker buildx rm multi-platform-builder 2>/dev/null || true
	@docker ps -a | grep buildx_buildkit | awk '{print $$1}' | xargs -r docker rm -f 2>/dev/null || true
	@echo "✅ Buildx cleanup complete!"

docker-buildx-reset: docker-buildx-clean docker-buildx-prepare
	@echo "✅ Buildx reset complete!"

# === Release Testing (see .github/RELEASE_PROCESS.md) ===

# Automated image gate: fresh install + upgrade against real images.
# Usage: make release-test TAG=1.12.0 OLD_TAG=1.11.0
release-test:
	@test -n "$(TAG)" || (echo "usage: make release-test TAG=<new> [OLD_TAG=<previous>]"; exit 1)
	bash scripts/release-test/release-image-test.sh all \
		"$(DOCKERHUB_IMAGE):$(TAG)" \
		$(if $(OLD_TAG),"$(DOCKERHUB_IMAGE):$(OLD_TAG)")

# Browsable RC stack for manual verification (optionally with a data dump).
# Usage: make release-stack TAG=1.12.0 [DUMP=/tmp/dev-dump.surql]
release-stack:
	@test -n "$(TAG)" || (echo "usage: make release-stack TAG=<tag> [DUMP=<dump.surql>]"; exit 1)
	bash scripts/release-test/rc-stack.sh up "$(TAG)" $(DUMP)

release-stack-down:
	bash scripts/release-test/rc-stack.sh down "$(or $(TAG),unused)"

# === Docker Build Targets ===

# Build production image for local platform only (no push)
docker-build-local:
	@echo "🔨 Building production image locally ($(shell uname -m))..."
	docker build \
		-t $(DOCKERHUB_IMAGE):$(VERSION) \
		-t $(DOCKERHUB_IMAGE):local \
		.
	@echo "✅ Built $(DOCKERHUB_IMAGE):$(VERSION) and $(DOCKERHUB_IMAGE):local"
	@echo "Run with: docker run -p 5055:5055 -p 3000:3000 $(DOCKERHUB_IMAGE):local"

# Build and push version tags ONLY (no latest) for both regular and single images
docker-push: docker-buildx-prepare
	@echo "📤 Building and pushing version $(VERSION) to both registries..."
	@echo "🔨 Building regular image..."
	docker buildx build --pull \
		--platform $(PLATFORMS) \
		--progress=plain \
		-t $(DOCKERHUB_IMAGE):$(VERSION) \
		-t $(GHCR_IMAGE):$(VERSION) \
		--push \
		.
	@echo "🔨 Building single-container image..."
	docker buildx build --pull \
		--platform $(PLATFORMS) \
		--progress=plain \
		--target single \
		-t $(DOCKERHUB_IMAGE):$(VERSION)-single \
		-t $(GHCR_IMAGE):$(VERSION)-single \
		--push \
		.
	@echo "✅ Pushed version $(VERSION) to both registries (latest NOT updated)"
	@echo "  📦 Docker Hub:"
	@echo "    - $(DOCKERHUB_IMAGE):$(VERSION)"
	@echo "    - $(DOCKERHUB_IMAGE):$(VERSION)-single"
	@echo "  📦 GHCR:"
	@echo "    - $(GHCR_IMAGE):$(VERSION)"
	@echo "    - $(GHCR_IMAGE):$(VERSION)-single"

# Update v1-latest tags to current version (both regular and single images)
docker-push-latest: docker-buildx-prepare
	@echo "📤 Updating v1-latest tags to version $(VERSION)..."
	@echo "🔨 Building regular image with latest tag..."
	docker buildx build --pull \
		--platform $(PLATFORMS) \
		--progress=plain \
		-t $(DOCKERHUB_IMAGE):$(VERSION) \
		-t $(DOCKERHUB_IMAGE):v1-latest \
		-t $(GHCR_IMAGE):$(VERSION) \
		-t $(GHCR_IMAGE):v1-latest \
		--push \
		.
	@echo "🔨 Building single-container image with latest tag..."
	docker buildx build --pull \
		--platform $(PLATFORMS) \
		--progress=plain \
		--target single \
		-t $(DOCKERHUB_IMAGE):$(VERSION)-single \
		-t $(DOCKERHUB_IMAGE):v1-latest-single \
		-t $(GHCR_IMAGE):$(VERSION)-single \
		-t $(GHCR_IMAGE):v1-latest-single \
		--push \
		.
	@echo "✅ Updated v1-latest to version $(VERSION)"
	@echo "  📦 Docker Hub:"
	@echo "    - $(DOCKERHUB_IMAGE):$(VERSION) → v1-latest"
	@echo "    - $(DOCKERHUB_IMAGE):$(VERSION)-single → v1-latest-single"
	@echo "  📦 GHCR:"
	@echo "    - $(GHCR_IMAGE):$(VERSION) → v1-latest"
	@echo "    - $(GHCR_IMAGE):$(VERSION)-single → v1-latest-single"

# Full release: push version AND update latest tags
docker-release: docker-push-latest
	@echo "✅ Full release complete for version $(VERSION)"

tag:
	@version=$$(grep '^version = ' pyproject.toml | sed 's/version = "\(.*\)"/\1/'); \
	echo "Creating tag v$$version"; \
	git tag "v$$version"; \
	git push origin "v$$version"


dev:
	docker compose -f examples/docker-compose-dev.yml --project-directory . up --build

full:
	docker compose -f examples/docker-compose-full-local.yml --project-directory . up --build


api:
	uv run --env-file .env run_api.py

.PHONY: export-audiobook

# Export an audiobook into one human-readable folder + playlist (ID3-tagged mp3s).
#   make export-audiobook AUDIOBOOK=audiobook:xxxx [OUT=data/audiobooks]
#   make export-audiobook AUDIOBOOK=audiobook:xxxx M4B=1 AUTHOR="著者名"
#     → 章マーカー付きの <書名>.m4b も作る（ffmpeg 必須。Apple Books 等で章送り可）
export-audiobook:
	uv run --env-file .env python scripts/export_audiobook.py \
		--audiobook "$(AUDIOBOOK)" --out "$(or $(OUT),data/audiobooks)" \
		$(if $(M4B),--m4b) $(if $(AUTHOR),--author "$(AUTHOR)")

.PHONY: resume-audiobook

# Re-queue every chapter that has no audio yet (failed, or orphaned by a gateway
# restart). Chapters still generating are left alone.
#   make resume-audiobook AUDIOBOOK=audiobook:xxxx
resume-audiobook:
	curl -fsS -X POST "$(or $(GATEWAY),http://localhost:8088)/audiobooks/$(AUDIOBOOK)/resume"; echo

.PHONY: set-book-models

# Select the models Book Navigator uses (script + defaults in one shot).
# Examples:
#   make set-book-models                                        # cloud defaults
#   make set-book-models LLM=claude-haiku-4-5                   # cheaper scripts
#   make set-book-models TTS_PROVIDER=openai_compatible TTS=kokoro  # local TTS
set-book-models:
	uv run --env-file .env python scripts/setup_book_navigator_models.py \
		--provider $(or $(PROVIDER),anthropic) \
		--language-model $(or $(LLM),claude-sonnet-5) \
		--tts-provider $(or $(TTS_PROVIDER),google) \
		--tts-model "$(or $(TTS),gemini-3.1-flash-tts-preview)" \
		--set-defaults

.PHONY: convert-book ingest-book book-stack

# SuperBook PDF converter (sibling dev repo; run from its dir so it finds
# ./ai_venv and ./ai_bridge). Usage:
#   make convert-book PDF=input/本.pdf [OUT=data/books/本] [PAGES="--max-pages 30"]
SUPERBOOK := ../Rust_DN_SuperBook_PDF_Converter/superbook-pdf

convert-book:
	cd $(SUPERBOOK) && PATH="$$HOME/.cargo/bin:$$PATH" cargo build --release
	cd $(SUPERBOOK) && ./target/release/superbook-pdf markdown "$(abspath $(PDF))" \
		-o "$(abspath $(or $(OUT),data/books/$(basename $(notdir $(PDF)))))" \
		--generate-metadata --gpu $(PAGES)

# Ingest a converted book into Open Notebook (Notebook+Source+figures+embedding).
#   make ingest-book DIR=data/books/本 PDF=input/本.pdf [TITLE=本の題名]
ingest-book:
	uv run --env-file .env python scripts/ingest_book.py --dir "$(DIR)" \
		$(if $(PDF),--pdf "$(PDF)") $(if $(TITLE),--title "$(TITLE)")

# Full stack for book workflows: DB + API + worker + sidecar + gateway.
book-stack:
	@docker compose -f examples/docker-compose-dev.yml up -d surrealdb
	@sleep 3
	@uv run --env-file .env run_api.py &
	@sleep 3
	@uv run --env-file .env surreal-commands-worker --import-modules commands &
	@sleep 2
	@uv run --env-file .env --group sidecar python -m sidecar.podcast_sidecar &
	@sleep 2
	@cd gateway && PATH="$$HOME/.cargo/bin:$$PATH" cargo build --release
	@./gateway/target/release/gateway &
	# Gateway must run from the repo root: the API hard-codes DATA_FOLDER=./data
	# (open_notebook/config.py) and serves chapter audio from ./data/podcasts.
	@sleep 2
	@echo "✅ book-stack: DB:8000 API:5055 sidecar:50069 gateway:8088 (frontend: make run)"

.PHONY: sidecar sidecar-proto

# Python gRPC sidecar (podcast-creator: outline/transcript LLM + TTS) for the Rust gateway.
sidecar:
	uv run --env-file .env --group sidecar python -m sidecar.podcast_sidecar

# Regenerate Python gRPC stubs from protos/podcast.proto into sidecar/gen/.
sidecar-proto:
	uv run --group sidecar python -m grpc_tools.protoc -I protos \
		--python_out=sidecar/gen --grpc_python_out=sidecar/gen protos/podcast.proto

.PHONY: worker worker-start worker-stop worker-restart

worker: worker-start

worker-start:
	@echo "Starting surreal-commands worker..."
	uv run --env-file .env surreal-commands-worker --import-modules commands --max-tasks "$${OPEN_NOTEBOOK_WORKER_MAX_TASKS:-5}"

worker-stop:
	@echo "Stopping surreal-commands worker..."
	pkill -f "surreal-commands-worker" || true

worker-restart: worker-stop
	@sleep 2
	@$(MAKE) worker-start

# === Service Management ===
start-all:
	@echo "🚀 Starting Open Notebook (Database + API + Worker + Frontend)..."
	@echo "📊 Starting SurrealDB..."
	@docker compose -f examples/docker-compose-dev.yml up -d surrealdb
	@sleep 3
	@echo "🔧 Starting API backend..."
	@uv run --env-file .env run_api.py &
	@sleep 3
	@echo "⚙️ Starting background worker..."
	@uv run --env-file .env surreal-commands-worker --import-modules commands --max-tasks "$${OPEN_NOTEBOOK_WORKER_MAX_TASKS:-5}" &
	@sleep 2
	@echo "🌐 Starting Next.js frontend..."
	@echo "✅ All services started!"
	@echo "📱 Frontend: http://localhost:3000"
	@echo "🔗 API: http://localhost:5055"
	@echo "📚 API Docs: http://localhost:5055/docs"
	cd frontend && npm run dev

stop-all:
	@echo "🛑 Stopping all Open Notebook services..."
	@pkill -f "next dev" || true
	@pkill -f "surreal-commands-worker" || true
	@pkill -f "run_api.py" || true
	@pkill -f "uvicorn api.main:app" || true
	@docker compose down
	@echo "✅ All services stopped!"

status:
	@echo "📊 Open Notebook Service Status:"
	@echo "Database (SurrealDB):"
	@docker compose ps surrealdb 2>/dev/null || echo "  ❌ Not running"
	@echo "API Backend:"
	@pgrep -f "run_api.py\|uvicorn api.main:app" >/dev/null && echo "  ✅ Running" || echo "  ❌ Not running"
	@echo "Background Worker:"
	@pgrep -f "surreal-commands-worker" >/dev/null && echo "  ✅ Running" || echo "  ❌ Not running"
	@echo "Next.js Frontend:"
	@pgrep -f "next dev" >/dev/null && echo "  ✅ Running" || echo "  ❌ Not running"

# === Documentation Export ===
export-docs:
	@echo "📚 Exporting documentation..."
	@uv run python scripts/export_docs.py
	@echo "✅ Documentation export complete!"

# === Cleanup ===
clean-cache:
	@echo "🧹 Cleaning cache directories..."
	@find . -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
	@find . -name ".mypy_cache" -type d -exec rm -rf {} + 2>/dev/null || true
	@find . -name ".ruff_cache" -type d -exec rm -rf {} + 2>/dev/null || true
	@find . -name ".pytest_cache" -type d -exec rm -rf {} + 2>/dev/null || true
	@find . -name "*.pyc" -type f -delete 2>/dev/null || true
	@find . -name "*.pyo" -type f -delete 2>/dev/null || true
	@find . -name "*.pyd" -type f -delete 2>/dev/null || true
	@echo "✅ Cache directories cleaned!"