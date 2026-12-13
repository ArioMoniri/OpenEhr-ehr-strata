# R5: Flat AQL mode

- **GitHub issue:** #36
- **Epic:** 6. Retrieval
- **Size:** M
- **Type:** implementation
- **Depends on:** #32 (R1), #4 (F4)
- **Parallel group:** 6

## Goal
Baseline: answer from EHRbase directly with a library of AQL queries selected by the request's structured filters.

## Acceptance criteria
- [ ] Each query in the library runs on EHRbase 2.40.0 and is documented with the archetype paths it reads.
- [ ] Results are ordered by time descending and carry composition UID and path from the query itself.
- [ ] The mode does not touch the index database (tested by running with it stopped).

## Files owned
- `src/ehr_strata/retrieval/flat_aql.py`
- `src/ehr_strata/retrieval/aql_library/`
- `tests/integration/test_flat_aql.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
