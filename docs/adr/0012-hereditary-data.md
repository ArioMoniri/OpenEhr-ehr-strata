# ADR-0012: Hereditary data

## Decision
- Each family member is a separate EHR. A trio is three EHRs.
- The proband's record holds family history entries (subject is the relative,
  as `PARTY_RELATED`) and the proband's own variant results. Parents' variant
  results are in the parents' own EHRs.
- Patient-to-relative edges exist only in the Tier 2 index, and only when the
  generator marks the relative as having consented to disclosure. Following
  one needs the Tier 2 scope and access to the relative's EHR.
- The variant catalogue is a small curated subset of ClinVar variant records
  (definitions and classifications), joined with GenCC for mode of
  inheritance. The catalogue file records accession, retrieval date and
  source release.
- The generator assigns genotypes by Mendelian inheritance from the parents
  and is tested with property tests (a child's alleles come one from each
  parent; de novo events are explicit and flagged).

## Candidates for the catalogue
- **ClinVar `variant_summary` plus GenCC** (chosen). NCBI places no
  restrictions on the use or distribution of the data, asks for
  acknowledgment, and notes that submitters may hold rights (NCBI's general
  data-usage policy; the ClinVar-specific page could not be read; wording quoted in
  `data/SOURCES.md`, read 2026-12-13); GenCC is CC0.
- **Hand-written variants.** Rejected: invites invented HGVS strings.
- **Sequenced individuals' genomes** (for example 1000 Genomes). Forbidden by
  the project rules.

## Evidence
- ClinVar documentation and AWS Open Data registry entry, read through search
  on 2026-12-13. NCBI's general data-usage policy wording and the column list
  of `variant_summary` were verified from the downloaded file and policy page in
  issue #11 (`data/SOURCES.md`). The ClinVar-specific maintenance and use page
  could not be read (it is served behind a browser check).
- OMIM: ClinVar's phenotype fields contain OMIM identifiers and OMIM-style
  titles. Decision of the fellow, 2026-12-13: the catalogue keeps ClinVar's
  fields verbatim with an OMIM notice in `NOTICE` and `data/SOURCES.md`; the
  generator must take condition identifiers and names from the MONDO and
  GenCC per-condition table, not from ClinVar's phenotype fields; GenCC
  states that its download does not include OMIM data.
- GenCC terms (CC0 1.0).

## Ethics note
Family data places relatives' information in a patient's record. The design
therefore records consent and disclosure status per relative link and tests
that a caller without the Tier 2 scope cannot see or traverse them.
