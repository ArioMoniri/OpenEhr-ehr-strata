# E1: Contract: evaluation file formats

- **GitHub issue:** #45
- **Epic:** 8. Evaluation
- **Size:** S
- **Type:** contract (merges before the implementation issues of its epic)
- **Depends on:** #32 (R1)
- **Parallel group:** 6

## Goal
Formats for questions, ground truth, clinician ratings and results.

## Acceptance criteria
- [ ] Schemas exist for the question file, the ground-truth file (generator IDs, resolved to UIDs through the manifest), the ratings CSV and `results.csv`.
- [ ] The ratings CSV schema has rater ID, question ID, item ID, a blinded mode label and a graded relevance value.
- [ ] A results row carries cohort size, question count, mode, ablation and commit hash.

## Files owned
- `src/ehr_strata/contracts/eval.py`
- `docs/eval/FORMATS.md`
- `tests/contract/test_eval_contract.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
