# A4: Provenance resolution

- **GitHub issue:** #44
- **Epic:** 7. API and MCP
- **Size:** S
- **Type:** implementation
- **Depends on:** #42 (A2)
- **Parallel group:** 10

## Goal
`explain_provenance` re-reads the entry from EHRbase and shows the rule trace and edges.

## Acceptance criteria
- [ ] Property test: every item returned by any mode resolves to a live composition, and the entry at its path matches the indexed record.
- [ ] If the composition has changed since indexing, the response says the index is stale for that record.
- [ ] The response includes the rules that fired and the edges by which the item was reached.

## Files owned
- `src/ehr_strata/api/provenance.py`
- `tests/property/test_provenance.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
