.DEFAULT_GOAL := help
.PHONY: help setup lint typecheck test licences format

# Tests that need the running compose stack are excluded from `make test`.
UNIT_MARKERS := not integration and not golden and not smoke and not eval_smoke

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

licences: ## Check dependency licences against ADR-0010
	uv run --frozen python scripts/check_licences.py

format: ## Apply formatting and safe lint fixes
	uv run --frozen ruff format .
	uv run --frozen ruff check --fix .
