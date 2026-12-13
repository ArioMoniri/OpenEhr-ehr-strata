# T4: Clinician overrides

- **GitHub issue:** #18
- **Epic:** 3. Tier model
- **Size:** S
- **Type:** implementation
- **Depends on:** #17 (T3)
- **Parallel group:** 4

## Goal
A clinician can pin a record to a set of tiers, and the override is visible in the assignment.

## Acceptance criteria
- [ ] An override replaces the rule result and is recorded with author, time and reason.
- [ ] Overrides are keyed on versioned object ID and entry path, so they survive a rebuild and a new composition version.
- [ ] Overrides are stored as an openEHR-side artefact or a file under version control, not only in the index (rule 1); the choice is recorded in an ADR.

## Files owned
- `src/ehr_strata/tiers/overrides.py`
- `tests/unit/tiers/test_overrides.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
