.DEFAULT_GOAL := help
.PHONY: help setup lint typecheck test licences format up down test-int

# Tests that need the running compose stack are excluded from `make test`.
UNIT_MARKERS := not integration and not golden and not smoke and not eval_smoke

# Compose reads .env by itself. The tests get the same file through uv, which,
# like Compose, lets a variable already set in the shell win over the file.
ENV_FILE := $(if $(wildcard .env),--env-file .env)

help: ## List the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/'

setup: ## Install the locked dependencies into .venv
	uv sync --frozen

lint: ## Lint, check formatting, check skip markers
	uv run --frozen ruff check .
	uv run --frozen ruff format --check .
	uv run --frozen python scripts/check_skips.py tests

typecheck: ## Type-check the package in strict mode
	uv run --frozen mypy --strict src

test: ## Run unit, contract and property tests (no services)
	uv run --frozen pytest -m "$(UNIT_MARKERS)" --cov --cov-report=term-missing

up: ## Start the compose stack and wait until every service is healthy
	docker compose up -d --wait

down: ## Stop the compose stack and remove its volumes
	docker compose down -v

test-int: ## Run integration and golden tests against the running stack
	uv run --frozen $(ENV_FILE) pytest -m "integration or golden"

licences: ## Check dependency licences against ADR-0010
	uv run --frozen python scripts/check_licences.py

format: ## Apply formatting and safe lint fixes
	uv run --frozen ruff format .
	uv run --frozen ruff check --fix .
