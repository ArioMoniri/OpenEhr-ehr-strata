# L1: Contract: edges and LinkSource

- **GitHub issue:** #27
- **Epic:** 5. Links
- **Size:** S
- **Type:** contract (merges before the implementation issues of its epic)
- **Depends on:** #20 (I1)
- **Parallel group:** 4

## Goal
The `Edge` model, the edge types and the `LinkSource` Protocol.

## Acceptance criteria
- [ ] A contract test pins `Edge` and the `EdgeType` values.
- [ ] An edge must name its source and carry evidence; an edge without evidence is rejected.
- [ ] A fake source passes the Protocol conformance test.

## Files owned
- `src/ehr_strata/contracts/links.py`
- `tests/contract/test_links_contract.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
