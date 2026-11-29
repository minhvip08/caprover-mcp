.PHONY: ci install run run-http test lint format docker

# Run by .github/workflows/ci.yml
ci: install lint test

install:
	python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt

# stdio MCP server; reads .env when present
run:
	set -a; [ -f .env ] && . ./.env; set +a; .venv/bin/python -m caprover_mcp

# HTTP MCP server on :8000 (needs MCP_AUTH_TOKEN or MCP_AUTH_TOKENS)
run-http:
	set -a; [ -f .env ] && . ./.env; set +a; MCP_TRANSPORT=http .venv/bin/python -m caprover_mcp

test:
	.venv/bin/pytest

lint:
	.venv/bin/ruff check . && .venv/bin/ruff format --check .

format:
	.venv/bin/ruff check --fix . && .venv/bin/ruff format .

docker:
	docker build -t caprover-mcp .
