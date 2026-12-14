.DEFAULT_GOAL := help
.PHONY: help setup lint typecheck test test-model licences verify-catalogue format up down test-int eval-smoke

# Tests that need the running compose stack or a model download are excluded
# from `make test`, and so is the check that needs the downloaded ClinVar and
# GenCC files.
UNIT_MARKERS := not integration and not golden and not smoke and not eval_smoke and not source_data and not model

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

# Needs a clean commit: the harness refuses a dirty tree. Writes results.csv,
# the run files and duration_seconds.txt to $STRATA_EVAL_SMOKE_OUT, by default
# cohorts/out/eval-smoke/ (not committed). Asserts no score threshold.
eval-smoke: ## Run the 50-patient evaluation smoke run against the running stack
	uv run --frozen $(ENV_FILE) pytest -m "eval_smoke" -s

# The model2vec backend is inactive until the licence decision in ADR-0006:
# without its libraries these tests skip (#21); with them, they download the
# pinned model once and fail if it cannot be loaded.
test-model: ## Run the tests that load the pinned embedding model (skip while it is inactive)
	uv run --frozen --all-extras pytest -m "model" -s

up: ## Start the compose stack and wait until every service is healthy
	docker compose up -d --wait

down: ## Stop the compose stack and remove its volumes
	docker compose down -v

test-int: ## Run integration and golden tests against the running stack
	uv run --frozen $(ENV_FILE) pytest -m "integration or golden"

# The check counts every declared extra as runtime and reports one that is not
# installed, so it runs in an environment that has them all. `make setup`
# installs none; with no extra declared `--all-extras` changes nothing.
licences: ## Check dependency licences against ADR-0010, extras included
	uv run --frozen --all-extras python scripts/check_licences.py

verify-catalogue: ## Check the variant catalogue against its sources: CLINVAR=file GENCC=file
	EHR_STRATA_CLINVAR_VARIANT_SUMMARY="$(CLINVAR)" EHR_STRATA_GENCC_SUBMISSIONS="$(GENCC)" \
		uv run --frozen pytest -m source_data

format: ## Apply formatting and safe lint fixes
	uv run --frozen ruff format .
	uv run --frozen ruff check --fix .
