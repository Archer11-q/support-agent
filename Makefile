.PHONY: setup db-up db-down db-init run test lint clean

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

test:
	uv run pytest -q

lint:
	uv run ruff check src tests

clean:
	rm -rf .pytest_cache .ruff_cache data/runtime
