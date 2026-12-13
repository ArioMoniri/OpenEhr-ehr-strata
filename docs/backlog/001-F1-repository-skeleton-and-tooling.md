# F1: Repository skeleton and tooling

- **GitHub issue:** #1
- **Epic:** 1. Foundations
- **Size:** S
- **Type:** implementation
- **Depends on:** none
- **Parallel group:** 1

## Goal
A Python package that installs, lints, type-checks and runs an empty test suite, with every dependency pinned.

## Acceptance criteria
- [ ] `make setup lint typecheck test` exits 0 on a clean clone.
- [ ] `uv lock --check` passes; no dependency in `pyproject.toml` is unpinned.
- [ ] A test asserts `ehr_strata.__version__` matches `pyproject.toml`.
- [ ] A lint rule fails on `pytest.mark.skip` without an issue number in the reason.

## Files owned
- `pyproject.toml`
- `uv.lock`
- `Makefile`
- `src/ehr_strata/__init__.py`
- `tests/conftest.py`
- `.pre-commit-config.yaml`
- `CHANGELOG.md`
- `.gitignore`
- `README.md`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
