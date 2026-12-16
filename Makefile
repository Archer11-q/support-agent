.PHONY: setup db-up db-down db-init run mcp-run eval-all test lint clean web-install web-dev web-build

setup:
	uv sync --python 3.11

db-up:
	docker compose up -d

db-down:
	docker compose down

db-init:
	uv run python -m support_agent.storage.init_db

run:
	uv run uvicorn support_agent.api.app:app --reload --host 0.0.0.0 --port 8000

mcp-run:
	uv run python -m support_agent.mcp_server.server

eval-all:
	uv run python -m eval.eval_rag
	uv run python -m eval.eval_router
	uv run python -m eval.eval_e2e

web-install:
	cd web && npm install

web-dev:
	cd web && npm run dev

web-build:
	cd web && npm run build

test:
	uv run pytest -q

lint:
	uv run ruff check src tests eval

clean:
	rm -rf .pytest_cache .ruff_cache data/runtime
