# T5: Golden tier tests and unassigned report

- **Epic:** 3. Tier model
- **Size:** M
- **Type:** implementation
- **Depends on:** T2, T3, D2, D6
- **Parallel group:** 7

## Goal
The ten fixture patients get exactly the expected tier membership end to end.

## Acceptance criteria
- [ ] For every fixture patient, loading into EHRbase, flattening and assigning gives exactly `expected_tiers.yaml`.
- [ ] `strata tiers report` lists every unassigned entry with its archetype and reason; the unknown-archetype fixture appears in it.
- [ ] The count of entries in equals the count assigned plus the count reported.

## Files owned
- `tests/golden/test_tiers.py`
- `src/ehr_strata/tiers/report.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
