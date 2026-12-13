# I4: Ingestion worker and change detection

- **GitHub issue:** #23
- **Epic:** 4. Index
- **Size:** M
- **Type:** implementation
- **Depends on:** #22 (I3), #21 (I2), #16 (T2), #17 (T3), #4 (F4)
- **Parallel group:** 5

## Goal
Detect new, changed and deleted compositions through AQL and keep the index in step.

## Acceptance criteria
- [ ] After a composition is created, updated or deleted in EHRbase, one worker cycle makes the index reflect it (three integration tests).
- [ ] The change query uses VERSION and `commit_audit/time_committed`, as in ADR-0008.
- [ ] Running a cycle twice with no CDR change changes nothing.
- [ ] A composition that fails to flatten is logged with its UID and does not stop the cycle.

## Files owned
- `src/ehr_strata/ingest/worker.py`
- `src/ehr_strata/ingest/changes.py`
- `tests/integration/test_ingest.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
