# F6: CI: integration job with EHRbase

- **GitHub issue:** #6
- **Epic:** 1. Foundations
- **Size:** S
- **Type:** implementation
- **Depends on:** #2 (F2), #3 (F3)
- **Parallel group:** 3

## Goal
Integration tests run against the Compose stack on every pull request, and a red build blocks merging.

## Acceptance criteria
- [ ] The job starts the stack with the product's `compose.yaml`, waits on health checks, and runs `make test-int`.
- [ ] Service logs are uploaded as an artefact on failure.
- [ ] Branch protection on the default branch requires the lint, unit and integration checks.

## Files owned
- `.github/workflows/integration.yml`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
