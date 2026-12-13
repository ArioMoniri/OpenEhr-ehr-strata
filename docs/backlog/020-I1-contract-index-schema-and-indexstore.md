# I1: Contract: index schema and IndexStore

- **GitHub issue:** #20
- **Epic:** 4. Index
- **Size:** M
- **Type:** contract (merges before the implementation issues of its epic)
- **Depends on:** #7 (T1), #3 (F3)
- **Parallel group:** 3

## Goal
The database schema of SPEC section 8 as migrations, and the `IndexStore` Protocol.

## Acceptance criteria
- [ ] Migrations create schemas `tier0`, `tier1`, `tier2`, the child tables, the edge tables, `meta`, and one HNSW index per tier.
- [ ] Role `strata_reader` gets permission denied on any object in `tier2`; `strata_reader_t2` can read it (integration test).
- [ ] Quantities are `double precision` with a units column; no numeric value is stored only as text.
- [ ] A contract test pins the `IndexStore` method signatures.

## Files owned
- `src/ehr_strata/contracts/index.py`
- `src/ehr_strata/index/migrations/`
- `tests/contract/test_index_contract.py`
- `tests/integration/test_index_schema.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
