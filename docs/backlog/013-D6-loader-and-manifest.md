# D6: Loader and manifest

- **GitHub issue:** #13
- **Epic:** 2. Data
- **Size:** M
- **Type:** implementation
- **Depends on:** #4 (F4), #8 (D1)
- **Parallel group:** 6

## Goal
Load a cohort into EHRbase idempotently and record what went where.

## Acceptance criteria
- [ ] Loading the same cohort twice creates no duplicate EHRs or compositions.
- [ ] Event compositions are filed into one FOLDER per episode through the directory API.
- [ ] The manifest maps every generator ID to EHR ID and composition UID, and is the only place evaluation ground truth gets UIDs from.
- [ ] A composition rejected by EHRbase stops the load with the offending generator ID.

## Files owned
- `src/ehr_strata/data/loader.py`
- `tests/integration/test_loader.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
