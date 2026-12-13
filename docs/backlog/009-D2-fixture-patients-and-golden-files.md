# D2: Fixture patients and golden files

- **GitHub issue:** #9
- **Epic:** 2. Data
- **Size:** L
- **Type:** implementation
- **Depends on:** #8 (D1), #7 (T1)
- **Parallel group:** 6

## Goal
Ten hand-written patients small enough to read by eye, each exercising one rule or edge case, with golden expectations.

## Acceptance criteria
- [ ] The ten cases in `docs/TEST_STRATEGY.md` each exist as a YAML definition with a one-paragraph clinical story.
- [ ] Each has `expected_tiers.yaml` and `expected_edges.yaml` keyed on stable fixture IDs.
- [ ] Every definition builds into compositions that pass validation.
- [ ] Committed fixtures use only codes permitted by ADR-0011 (checked by D8 once merged).

## Files owned
- `fixtures/patients/`
- `fixtures/README.md`
- `src/ehr_strata/data/fixtures.py`
- `tests/unit/data/test_fixtures.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
