# L3: Link sources: composition context, FOLDER, ITEM_TAG

- **GitHub issue:** #29
- **Epic:** 5. Links
- **Size:** M
- **Type:** implementation
- **Depends on:** #27 (L1), #4 (F4)
- **Parallel group:** 5

## Goal
Edges from shared composition, shared episode FOLDER, and tags where the CDR supports them.

## Acceptance criteria
- [ ] Entries in the same composition get `same_composition` edges only across tiers.
- [ ] Compositions in the same episode FOLDER get `same_folder` edges (integration test using the directory API).
- [ ] With tags disabled the ITEM_TAG source yields nothing and logs once; with tags enabled on EHRbase it yields `item_tag` edges.

## Files owned
- `src/ehr_strata/links/context.py`
- `src/ehr_strata/links/folder.py`
- `src/ehr_strata/links/item_tag.py`
- `tests/unit/links/test_context.py`
- `tests/integration/test_folder_links.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
