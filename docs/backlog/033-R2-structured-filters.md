# R2: Structured filters

- **GitHub issue:** #33
- **Epic:** 6. Retrieval
- **Size:** M
- **Type:** implementation
- **Depends on:** #32 (R1), #22 (I3)
- **Parallel group:** 6

## Goal
Translate structured filters into SQL over the code and quantity tables.

## Acceptance criteria
- [ ] Numeric predicates (<, <=, =, >=, >, between) compare magnitudes as numbers and only within the same units.
- [ ] Code, archetype and time-range filters combine with AND.
- [ ] All values are bound parameters; a test passes hostile strings and checks the query is unchanged.

## Files owned
- `src/ehr_strata/retrieval/filters.py`
- `tests/unit/retrieval/test_filters.py`
- `tests/integration/test_filters_sql.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
