# A2: REST service

- **GitHub issue:** #42
- **Epic:** 7. API and MCP
- **Size:** M
- **Type:** implementation
- **Depends on:** #41 (A1), #37 (R6), #36 (R5)
- **Parallel group:** 9

## Goal
FastAPI service exposing context, descend, provenance and health.

## Acceptance criteria
- [ ] `POST /v1/context` returns a `LayeredContext` for a fixture patient in each of the three modes.
- [ ] A token without the Tier 2 scope gets Tier 0 and Tier 1 and `withheld_tiers == [2]`; a token for another EHR gets 403.
- [ ] Every call is audit-logged with caller, scope, EHR ID and returned record IDs, and no clinical content.
- [ ] The service makes no write to EHRbase.

## Files owned
- `src/ehr_strata/api/`
- `tests/integration/test_rest.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
