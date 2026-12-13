# R9: Reranker interface and bake-off

- **GitHub issue:** #40
- **Epic:** 6. Retrieval
- **Size:** S
- **Type:** implementation
- **Depends on:** #37 (R6)
- **Parallel group:** 9

## Goal
An optional reranking stage and a measured decision on whether to enable it.

## Acceptance criteria
- [ ] With reranking off the pipeline output is unchanged (test).
- [ ] The bake-off reports quality gain and added latency for both candidates.
- [ ] ADR-0007 records the decision.

## Files owned
- `src/ehr_strata/retrieval/rerank.py`
- `scripts/bakeoff_reranker.py`
- `docs/bakeoff/reranker.md`
- `tests/unit/retrieval/test_rerank.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
