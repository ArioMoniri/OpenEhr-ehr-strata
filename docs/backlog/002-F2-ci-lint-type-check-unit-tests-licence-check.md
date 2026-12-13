# F2: CI: lint, type check, unit tests, licence check

- **GitHub issue:** #2
- **Epic:** 1. Foundations
- **Size:** S
- **Type:** implementation
- **Depends on:** #1 (F1)
- **Parallel group:** 2

## Goal
GitHub Actions runs lint, mypy, unit tests on Python 3.12 to 3.14 and a dependency licence check on every pull request.

## Acceptance criteria
- [ ] The workflow runs on `pull_request` and on pushes to the default branch.
- [ ] `scripts/check_licences.py` exits non-zero for a dependency whose licence is not in the allow-list (tested with a fake distribution).
- [ ] The exceptions in ADR-0010 are the only non-permissive entries allowed.
- [ ] Actions are pinned to a major version and the runner image is pinned explicitly.

## Files owned
- `.github/workflows/ci.yml`
- `scripts/check_licences.py`
- `config/licence_allowlist.toml`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
