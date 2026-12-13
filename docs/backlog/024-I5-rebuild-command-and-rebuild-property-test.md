# I5: Rebuild command and rebuild property test

- **GitHub issue:** #24
- **Epic:** 4. Index
- **Size:** M
- **Type:** implementation
- **Depends on:** #23 (I4)
- **Parallel group:** 6

## Goal
Drop the index and rebuild it from the CDR alone.

## Acceptance criteria
- [ ] `strata rebuild` on an empty index database produces a working index.
- [ ] Property test: after any sequence of create, update and delete operations followed by incremental ingestion, the fingerprint equals that of a fresh rebuild.
- [ ] Property test: every record in the index resolves to a live composition UID in EHRbase.

## Files owned
- `src/ehr_strata/ingest/rebuild.py`
- `tests/property/test_rebuild.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
