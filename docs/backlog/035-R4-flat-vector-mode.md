# R4: Flat vector mode

- **GitHub issue:** #35
- **Epic:** 6. Retrieval
- **Size:** M
- **Type:** implementation
- **Depends on:** #32 (R1), #22 (I3), #21 (I2)
- **Parallel group:** 6

## Goal
Baseline: one nearest-neighbour search over all records the caller may see.

## Acceptance criteria
- [ ] Results equal the top-k of the per-tier searches merged by distance; Tier 2 is not copied into a shared index.
- [ ] Without the Tier 2 scope, no Tier 2 item is returned and `withheld_tiers` says so.
- [ ] Every item carries provenance.

## Files owned
- `src/ehr_strata/retrieval/flat_vector.py`
- `tests/integration/test_flat_vector.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
