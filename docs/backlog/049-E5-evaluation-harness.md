# E5: Evaluation harness

- **GitHub issue:** #49
- **Epic:** 8. Evaluation
- **Size:** M
- **Type:** implementation
- **Depends on:** #47 (E3), #48 (E4), #38 (R7), #42 (A2)
- **Parallel group:** 10

## Goal
Run every mode and ablation over a question set and write `results.csv`.

## Acceptance criteria
- [ ] One command runs tiered, flat AQL and flat vector plus the three ablations and writes one row per combination.
- [ ] Each row carries cohort size, question count and the commit hash; a dirty working tree is refused.
- [ ] Per-question outputs are stored so the rating sheet can be filled from real results.
- [ ] The harness reads ground truth only for scoring, never during retrieval (tested by making it unreadable during the run).

## Files owned
- `src/ehr_strata/eval/harness.py`
- `tests/integration/test_harness.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
