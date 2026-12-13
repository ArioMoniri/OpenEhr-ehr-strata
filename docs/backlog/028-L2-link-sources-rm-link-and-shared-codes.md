# L2: Link sources: RM LINK and shared codes

- **GitHub issue:** #28
- **Epic:** 5. Links
- **Size:** M
- **Type:** implementation
- **Depends on:** #27 (L1), #16 (T2)
- **Parallel group:** 5

## Goal
Edges from explicit RM LINKs and from entries that share a clinical code across tiers.

## Acceptance criteria
- [ ] An RM LINK from an encounter diagnosis to a problem-list entry yields one `rm_link` edge with the link's meaning and type as evidence.
- [ ] An acute diagnosis and a problem-list entry with the same code yield a `shared_code` edge; entries in the same tier do not.
- [ ] Very common codes (configurable) do not produce edges.

## Files owned
- `src/ehr_strata/links/rm_link.py`
- `src/ehr_strata/links/shared_code.py`
- `tests/unit/links/test_rm_link.py`
- `tests/unit/links/test_shared_code.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
