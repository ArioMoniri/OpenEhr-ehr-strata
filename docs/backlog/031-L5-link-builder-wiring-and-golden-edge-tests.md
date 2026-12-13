# L5: Link builder wiring and golden edge tests

- **GitHub issue:** #31
- **Epic:** 5. Links
- **Size:** M
- **Type:** implementation
- **Depends on:** #28 (L2), #29 (L3), #30 (L4), #23 (I4), #9 (D2)
- **Parallel group:** 7

## Goal
Run all sources during ingestion, deduplicate, store, and match the fixtures' expected edges.

## Acceptance criteria
- [ ] For every fixture patient the stored edges equal `expected_edges.yaml`.
- [ ] Edges into Tier 2 are stored in `tier2.edges` and are invisible to `strata_reader`.
- [ ] The rebuild property test still passes with edges included in the fingerprint.

## Files owned
- `src/ehr_strata/links/builder.py`
- `tests/golden/test_edges.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
