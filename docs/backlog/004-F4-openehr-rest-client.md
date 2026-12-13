# F4: openEHR REST client

- **GitHub issue:** #4
- **Epic:** 1. Foundations
- **Size:** M
- **Type:** implementation
- **Depends on:** #3 (F3)
- **Parallel group:** 3

## Goal
A thin typed async client for the openEHR endpoints listed in SPEC section 7.

## Acceptance criteria
- [ ] Integration tests against real EHRbase cover: create and get EHR, upload and fetch a template (OPT and web template), create, update, get and delete a composition (canonical JSON and FLAT), run AQL, read and write the directory, read revision history.
- [ ] HTTP errors map to typed exceptions carrying status and EHRbase's message.
- [ ] With `openehr.item_tags_enabled` the client reads and writes composition tags on the experimental endpoint; without it, the methods raise a clear error.
- [ ] No test mocks the REST API.

## Files owned
- `src/ehr_strata/openehr/`
- `tests/integration/test_openehr_client.py`
- `tests/unit/openehr/`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
