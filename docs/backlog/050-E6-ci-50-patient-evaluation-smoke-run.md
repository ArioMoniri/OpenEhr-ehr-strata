# E6: CI: 50-patient evaluation smoke run

- **GitHub issue:** #50
- **Epic:** 8. Evaluation
- **Size:** S
- **Type:** implementation
- **Depends on:** #49 (E5), #6 (F6)
- **Parallel group:** 11

## Goal
CI builds the 50-patient cohort and runs the harness to prove it works end to end.

## Acceptance criteria
- [ ] The job fails if any mode or ablation errors or if `results.csv` fails its schema.
- [ ] It asserts no score threshold, so it cannot be used to tune.
- [ ] It finishes within the runner's time limit; the measured duration is recorded.

## Files owned
- `.github/workflows/eval-smoke.yml`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
