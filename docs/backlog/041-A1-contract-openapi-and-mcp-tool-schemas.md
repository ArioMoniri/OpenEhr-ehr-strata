# A1: Contract: OpenAPI and MCP tool schemas

- **GitHub issue:** #41
- **Epic:** 7. API and MCP
- **Size:** S
- **Type:** contract (merges before the implementation issues of its epic)
- **Depends on:** #32 (R1)
- **Parallel group:** 6

## Goal
The REST schema and the three MCP tool schemas, generated from the contract models.

## Acceptance criteria
- [ ] A contract test fails if the generated OpenAPI document differs from the committed one.
- [ ] The three tool input and output schemas equal the REST ones.
- [ ] The scope model (tiers and EHR IDs) is part of the contract.

## Files owned
- `src/ehr_strata/contracts/api.py`
- `docs/api/openapi.json`
- `tests/contract/test_api_contract.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
