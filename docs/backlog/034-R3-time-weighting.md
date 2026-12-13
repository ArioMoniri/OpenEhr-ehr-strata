# R3: Time weighting

- **GitHub issue:** #34
- **Epic:** 6. Retrieval
- **Size:** S
- **Type:** implementation
- **Depends on:** #32 (R1)
- **Parallel group:** 6

## Goal
Pure scoring functions for recency and primacy.

## Acceptance criteria
- [ ] With `recency=1, primacy=0` a newer entry never scores below an older one of equal relevance (property test).
- [ ] With `primacy=1, recency=0` the earliest entry scores highest.
- [ ] With both zero the time term is constant.
- [ ] Entries with no time get a defined neutral weight.

## Files owned
- `src/ehr_strata/retrieval/scoring.py`
- `tests/unit/retrieval/test_scoring.py`
- `tests/property/test_scoring.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
