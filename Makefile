.DEFAULT_GOAL := help
.PHONY: help setup lint typecheck test licences verify-catalogue format

# Tests that need the running compose stack are excluded from `make test`, and
# so is the check that needs the downloaded ClinVar and GenCC files.
UNIT_MARKERS := not integration and not golden and not smoke and not eval_smoke and not source_data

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

verify-catalogue: ## Check the variant catalogue against its sources: CLINVAR=file GENCC=file
	EHR_STRATA_CLINVAR_VARIANT_SUMMARY="$(CLINVAR)" EHR_STRATA_GENCC_SUBMISSIONS="$(GENCC)" \
		uv run --frozen pytest -m source_data

format: ## Apply formatting and safe lint fixes
	uv run --frozen ruff format .
	uv run --frozen ruff check --fix .
