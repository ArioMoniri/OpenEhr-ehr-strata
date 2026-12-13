# D5: Hereditary generator

- **GitHub issue:** #12
- **Epic:** 2. Data
- **Size:** L
- **Type:** implementation
- **Depends on:** #8 (D1), #11 (D4)
- **Parallel group:** 6

## Goal
Generate families (at least parent, parent, child), assign variants by Mendelian inheritance, and write family history and variant entries.

## Acceptance criteria
- [ ] Property test: for every generated child and autosomal locus, one allele comes from each parent, unless the event is flagged de novo.
- [ ] X-linked and autosomal dominant and recessive modes follow the catalogue's mode of inheritance.
- [ ] The proband's EHR gets family history entries whose subject is the relative; each family member is a separate EHR.
- [ ] Each relative link carries a consent and disclosure flag, and the generator records the ground truth of who carries what.

## Files owned
- `src/ehr_strata/data/families/`
- `tests/unit/data/families/`
- `tests/integration/test_family_load.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
