# I7: GPU embedder backend and Lambda runbook

- **GitHub issue:** #26
- **Epic:** 4. Index
- **Size:** S
- **Type:** implementation
- **Depends on:** #21 (I2)
- **Parallel group:** 4

## Goal
A sentence-transformers backend and a documented, non-provisioning runbook for the A10 instance.

## Acceptance criteria
- [ ] The backend passes the embedder contract test with a tiny model on CPU.
- [ ] `scripts/lambda_runbook.sh` prints the commands and exits; it makes no API call and reads no credential (tested by running it with no network).
- [ ] `docs/GPU.md` states measured memory and throughput per shortlisted model once the bake-off has run.

## Files owned
- `src/ehr_strata/embed/st_backend.py`
- `scripts/lambda_runbook.sh`
- `docs/GPU.md`
- `tests/unit/embed/test_st_backend.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
