# A3: MCP server

- **GitHub issue:** #43
- **Epic:** 7. API and MCP
- **Size:** M
- **Type:** implementation
- **Depends on:** #41 (A1), #37 (R6)
- **Parallel group:** 9

## Goal
An MCP server exposing `get_layered_context`, `descend` and `explain_provenance` over stdio and Streamable HTTP.

## Acceptance criteria
- [ ] An MCP client in the test lists exactly the three tools and calls each successfully on a fixture patient.
- [ ] Tool output is bounded by `k_per_tier` and every item carries composition UID and path.
- [ ] Tools are read-only and their descriptions are static strings.
- [ ] Scope restrictions apply as in REST.

## Files owned
- `src/ehr_strata/mcp_server/`
- `tests/integration/test_mcp.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
