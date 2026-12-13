# P1: One-command start

- **GitHub issue:** #52
- **Epic:** 9. Packaging and docs
- **Size:** M
- **Type:** implementation
- **Depends on:** #42 (A2), #43 (A3), #13 (D6), #24 (I5)
- **Parallel group:** 10

## Goal
`docker compose up` starts everything, uploads templates, loads the fixture cohort, ingests, and passes a smoke test.

## Acceptance criteria
- [ ] From a clean clone, `docker compose up --wait` followed by `make smoke` passes with no other step.
- [ ] The default embedder is the CPU model; no GPU is needed.
- [ ] The smoke test makes one REST call and one MCP call on a fixture patient and checks provenance.
- [ ] No secret is baked into an image or committed.

## Files owned
- `Dockerfile`
- `compose.yaml (app services)`
- `scripts/bootstrap.sh`
- `tests/smoke/test_compose.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
