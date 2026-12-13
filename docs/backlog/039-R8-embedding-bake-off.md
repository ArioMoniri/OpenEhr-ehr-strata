# R8: Embedding bake-off

- **GitHub issue:** #39
- **Epic:** 6. Retrieval
- **Size:** S
- **Type:** implementation
- **Depends on:** #38 (R7), #26 (I7)
- **Parallel group:** 10

## Goal
Measure the shortlisted embedding models and lexical baselines on the development set and pick one.

## Acceptance criteria
- [ ] The script reports recall@10, nDCG@10, memory and throughput per model on the development questions, with the commit hash.
- [ ] Each model card's licence is re-read and recorded before the model is pinned.
- [ ] ADR-0006 is updated with the measured result and the choice, including if no model clearly wins.

## Files owned
- `scripts/bakeoff_embedding.py`
- `docs/bakeoff/embedding.md`

## Note
GPU part runs on the fellow's Lambda instance.

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
