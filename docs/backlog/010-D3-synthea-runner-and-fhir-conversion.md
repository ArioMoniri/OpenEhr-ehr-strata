# D3: Synthea runner and FHIR conversion

- **GitHub issue:** #10
- **Epic:** 2. Data
- **Size:** L
- **Type:** implementation
- **Depends on:** #8 (D1)
- **Parallel group:** 6

## Goal
Run pinned Synthea reproducibly and convert its FHIR R4 bundles into compositions against our templates.

## Acceptance criteria
- [ ] `scripts/run_synthea.sh` runs Synthea 4.0.0 in a container with fixed seeds and reference date; two runs give byte-identical bundles.
- [ ] Conditions, medication requests, allergies, observations (labs and vitals) and encounters convert to the corresponding entries, each keeping code, units and time.
- [ ] A resource type or code we do not convert is counted and reported; nothing is dropped silently.
- [ ] Every converted composition passes validation; the conversion emits a manifest of generator event ID to composition.

## Files owned
- `src/ehr_strata/data/synthea/`
- `scripts/run_synthea.sh`
- `tests/unit/data/synthea/`
- `tests/integration/test_synthea_conversion.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
