# I2: Serialiser and embedder backends

- **GitHub issue:** #21
- **Epic:** 4. Index
- **Size:** M
- **Type:** implementation
- **Depends on:** #7 (T1)
- **Parallel group:** 3

## Goal
Turn a canonical record into a short text and a vector, behind a swappable interface.

## Acceptance criteria
- [ ] The serialiser output for each fixture record matches a reviewed snapshot and contains name, coded displays, values with units and the entry date.
- [ ] The hashing embedder is deterministic across processes and platforms.
- [ ] The model2vec backend loads `potion-base-8M` and returns vectors of the declared dimension (integration marker, needs the model).
- [ ] Every backend passes the same contract test.

## Files owned
- `src/ehr_strata/embed/`
- `tests/unit/embed/`
- `tests/contract/test_embedder_contract.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
