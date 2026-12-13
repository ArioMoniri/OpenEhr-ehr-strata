# D1: Composition builders

- **GitHub issue:** #8
- **Epic:** 2. Data
- **Size:** M
- **Type:** implementation
- **Depends on:** #5 (F5)
- **Parallel group:** 5

## Goal
Functions that build valid compositions for each template from plain Python values.

## Acceptance criteria
- [ ] For every template there is a builder whose output EHRbase accepts with all validation flags on.
- [ ] A builder given a value that violates the template (wrong units, missing mandatory element) raises before any HTTP call, or the validation instance rejects it and the build fails.
- [ ] Builders set composition category, context start time and, for entries about a relative, `PARTY_RELATED` with a coded relationship.
- [ ] Every archetype path a builder writes is taken from the web template, not typed by hand (tested).

## Files owned
- `src/ehr_strata/data/builders/`
- `tests/integration/test_builders.py`
- `tests/unit/data/test_builders.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
