.DEFAULT_GOAL := help
.PHONY: help setup secrets models lint typecheck test check eval documents up smoke down logs clean

help: ## Show the available targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-10s %s\n", $$1, $$2}'

setup: secrets models ## Install all dependencies and the embedding model, create local secrets
	cd backend && uv sync --locked
	cd mock-systems && uv sync --locked
	cd frontend && pnpm install --frozen-lockfile

secrets: ## Create local development secrets (once)
	./scripts/dev-secrets.sh

models: ## Download the pinned embedding model for tests (about 135 MB, checked by SHA-256)
	cd backend && uv run --no-project --python 3.13 python -I scripts/fetch_models.py

lint: ## Lint and check formatting
	cd backend && uv run ruff check . && uv run ruff format --check .
	cd mock-systems && uv run ruff check . && uv run ruff format --check .
	cd frontend && pnpm lint

typecheck: ## Static type checks
	cd backend && uv run mypy
	cd mock-systems && uv run mypy
	cd frontend && pnpm typecheck

test: ## Unit tests
	cd backend && uv run pytest
	cd mock-systems && uv run pytest
	cd frontend && pnpm test

check: lint typecheck test ## Everything CI runs before building images

eval: ## Eval sets with the real model, to Langfuse if keyed (ADR-0027); ARGS="--simulated" etc.
	cd backend && uv run python -m evals $(ARGS)

documents: ## Render the synthetic PDFs into data/documents, to look at them
	cd mock-systems && uv run python -m mock_systems.pdfgen --out ../data/documents

up: secrets ## Build and start the stack, wait until healthy; drops replaced images
	docker compose up --build --detach --wait --wait-timeout 300
	@docker image prune --force --filter label=com.docker.compose.project=exhibition-assistant > /dev/null

smoke: ## End-to-end smoke test of the running stack
	./scripts/smoke-test.sh

down: ## Stop the stack (keeps data)
	docker compose down

logs: ## Follow logs of all services
	docker compose logs --follow

clean: ## Stop the stack and delete its data volumes
	docker compose down --volumes
