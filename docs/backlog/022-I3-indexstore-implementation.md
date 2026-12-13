# I3: IndexStore implementation

- **GitHub issue:** #22
- **Epic:** 4. Index
- **Size:** M
- **Type:** implementation
- **Depends on:** #20 (I1)
- **Parallel group:** 4

## Goal
The asyncpg implementation of `IndexStore`.

## Acceptance criteria
- [ ] Upsert is idempotent; a record in tiers {0, 1} has one row in each tier.
- [ ] `delete_composition` removes its records, child rows and edges.
- [ ] A quantity filter `magnitude > 7.0` with units returns exactly the expected fixture rows and ignores rows with other units.
- [ ] `fingerprint()` is independent of insertion order.
- [ ] A search without the Tier 2 role cannot return a Tier 2 row.

## Files owned
- `src/ehr_strata/index/store.py`
- `tests/integration/test_index_store.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
