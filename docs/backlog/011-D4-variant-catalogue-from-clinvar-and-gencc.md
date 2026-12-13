# D4: Variant catalogue from ClinVar and GenCC

- **GitHub issue:** #11
- **Epic:** 2. Data
- **Size:** S
- **Type:** implementation
- **Depends on:** #1 (F1)
- **Parallel group:** 2

## Goal
A small curated catalogue of variant definitions with gene, HGVS, classification, condition and mode of inheritance.

## Acceptance criteria
- [ ] The script builds the catalogue from a named ClinVar release and GenCC file and records release, date and checksum in `data/SOURCES.md`.
- [ ] Every row has a ClinVar accession; no HGVS string in the repository is absent from the source files (tested against the downloaded header and rows).
- [ ] The catalogue contains only variant-level records, no individual-level data.
- [ ] It includes at least one pharmacogenomic variant relevant to a common drug, for the 'inherited risk relevant to a current drug' fixture.

## Files owned
- `src/ehr_strata/data/variants/catalogue.py`
- `scripts/build_variant_catalogue.py`
- `data/variant_catalogue.csv`
- `tests/unit/data/variants/`

## Note
Needs network access to an NCBI mirror; the AWS Open Data copy is tried first.

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
