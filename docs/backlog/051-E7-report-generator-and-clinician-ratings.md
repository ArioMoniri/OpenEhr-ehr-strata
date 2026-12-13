# E7: Report generator and clinician ratings

- **GitHub issue:** #51
- **Epic:** 8. Evaluation
- **Size:** M
- **Type:** implementation
- **Depends on:** #49 (E5)
- **Parallel group:** 11

## Goal
Generate the results table and SVG charts from `results.csv`, and read clinician ratings when present.

## Acceptance criteria
- [ ] `results.md` is generated, states cohort size, question count and commit hash, and reports every mode and ablation including unfavourable ones.
- [ ] With no ratings file the clinician section says ratings are pending; the generator never invents ratings (tested).
- [ ] With a ratings CSV it reports graded metrics and inter-rater agreement.
- [ ] Charts are SVG and follow the repository's chart conventions.

## Files owned
- `src/ehr_strata/eval/report.py`
- `docs/presentation/results.md`
- `docs/presentation/results.csv`
- `docs/presentation/charts/`
- `tests/unit/eval/test_report.py`

## Note
STOP after this epic.

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
