# D7: Cohort recipes: 50 for CI, 500 for evaluation

- **GitHub issue:** #14
- **Epic:** 2. Data
- **Size:** S
- **Type:** implementation
- **Depends on:** #10 (D3), #12 (D5), #13 (D6)
- **Parallel group:** 7

## Goal
Two reproducible cohort recipes.

## Acceptance criteria
- [ ] `strata cohort build cohorts/ci50.yaml` yields 50 patients; the 500 recipe yields 500 with at least 50 having family, variant and trio entries (asserted on the manifest).
- [ ] A recipe fixes seeds, the Synthea version and the reference instant; building twice gives the same manifest apart from server-assigned UIDs.
- [ ] No generated cohort data is committed.

## Files owned
- `cohorts/ci50.yaml`
- `cohorts/eval500.yaml`
- `src/ehr_strata/data/cohort.py`
- `tests/unit/data/test_cohort.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
