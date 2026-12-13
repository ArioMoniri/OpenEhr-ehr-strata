# R1: Contract: retrieval request, result, Retriever

- **GitHub issue:** #32
- **Epic:** 6. Retrieval
- **Size:** S
- **Type:** contract (merges before the implementation issues of its epic)
- **Depends on:** #27 (L1)
- **Parallel group:** 5

## Goal
The request, filter, weighting and result models and the `Retriever` Protocol.

## Acceptance criteria
- [ ] A contract test pins the models in SPEC section 7.
- [ ] `ContextItem.provenance` is mandatory; a result without it cannot be constructed.
- [ ] `LayeredContext` names withheld tiers explicitly.

## Files owned
- `src/ehr_strata/contracts/retrieval.py`
- `tests/contract/test_retrieval_contract.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
