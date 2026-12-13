# L4: Hereditary link sources

- **GitHub issue:** #30
- **Epic:** 5. Links
- **Size:** M
- **Type:** implementation
- **Depends on:** #27 (L1), #11 (D4)
- **Parallel group:** 5

## Goal
Edges from a chronic problem to family history and variants, from a drug to a pharmacogenomic variant, and from patient to relative.

## Acceptance criteria
- [ ] A problem whose code matches a family history problem yields `condition_to_family_history`.
- [ ] A problem whose condition is associated with a variant's gene in the catalogue yields `condition_to_variant`, with the catalogue row as evidence.
- [ ] `patient_to_relative` edges are produced only when the relative link's disclosure flag allows.
- [ ] No edge states or implies causation; evidence records only the association source.

## Files owned
- `src/ehr_strata/links/hereditary.py`
- `tests/unit/links/test_hereditary.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
