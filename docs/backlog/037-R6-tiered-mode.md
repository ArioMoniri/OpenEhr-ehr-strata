# R6: Tiered mode

- **GitHub issue:** #37
- **Epic:** 6. Retrieval
- **Size:** L
- **Type:** implementation
- **Depends on:** #33 (R2), #34 (R3), #31 (L5), #35 (R4)
- **Parallel group:** 8

## Goal
Enter at Tier 0, fuse dense, lexical and structured signals, expand along edges into Tier 1 then Tier 2.

## Acceptance criteria
- [ ] Entry candidates come only from Tier 0, band `current`.
- [ ] Items in Tier 1 and Tier 2 are reached through edges and list the edges in `reached_by`.
- [ ] Each ablation flag (`no_links`, `no_time`, `no_tier2`) changes exactly the behaviour it names (three tests).
- [ ] The caller's scope limits both results and traversal: without the Tier 2 scope no Tier 2 edge is followed.
- [ ] Fusion is reciprocal rank fusion by default, with a weighted alternative behind config.

## Files owned
- `src/ehr_strata/retrieval/tiered.py`
- `src/ehr_strata/retrieval/fusion.py`
- `tests/integration/test_tiered.py`
- `tests/unit/retrieval/test_fusion.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
