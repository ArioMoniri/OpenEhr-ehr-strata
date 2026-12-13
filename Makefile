.DEFAULT_GOAL := help
.PHONY: help setup lint typecheck test test-model licences format

# Tests that need the running compose stack or a model download are excluded
# from `make test`.
UNIT_MARKERS := not integration and not golden and not smoke and not eval_smoke and not model

help: ## List the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/'

setup: ## Install the locked dependencies and every extra into .venv
	uv sync --frozen --all-extras

lint: ## Lint, check formatting, check skip markers
	uv run --frozen ruff check .
	uv run --frozen ruff format --check .
	uv run --frozen python scripts/check_skips.py tests

typecheck: ## Type-check the package in strict mode
	uv run --frozen mypy --strict src

test: ## Run unit, contract and property tests (no services)
	uv run --frozen pytest -m "$(UNIT_MARKERS)" --cov --cov-report=term-missing

test-model: ## Run the tests that load the pinned embedding model (downloads it once)
	uv run --frozen --all-extras pytest -m "model" -s

licences: ## Check dependency licences against ADR-0010
	uv run --frozen python scripts/check_licences.py

format: ## Apply formatting and safe lint fixes
	uv run --frozen ruff format .
	uv run --frozen ruff check --fix .
