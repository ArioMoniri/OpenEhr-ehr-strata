# I6: Retier job

- **GitHub issue:** #25
- **Epic:** 4. Index
- **Size:** S
- **Type:** implementation
- **Depends on:** #23 (I4)
- **Parallel group:** 6

## Goal
Recompute time-dependent membership for a new `as_of` without re-reading the CDR.

## Acceptance criteria
- [ ] Advancing `as_of` past the recent window moves a fixture observation from band `current` to `past` and changes nothing else.
- [ ] The result equals a rebuild with the same `as_of` (fingerprint).

## Files owned
- `src/ehr_strata/ingest/retier.py`
- `tests/integration/test_retier.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
