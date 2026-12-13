# E4: Metrics

- **GitHub issue:** #48
- **Epic:** 8. Evaluation
- **Size:** S
- **Type:** implementation
- **Depends on:** #45 (E1)
- **Parallel group:** 7

## Goal
Recall@k, precision@k, nDCG@k, MRR, latency percentiles and bootstrap confidence intervals.

## Acceptance criteria
- [ ] Each metric is tested against hand-computed examples, including empty and all-relevant cases.
- [ ] Bootstrap intervals are reproducible with a seed.
- [ ] Metrics accept graded relevance for the clinician ratings.

## Files owned
- `src/ehr_strata/eval/metrics.py`
- `tests/unit/eval/test_metrics.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
