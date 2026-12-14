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

## Amendment of 2026-12-13: relative links, and how the hereditary edges are matched (#30)

### Problem
The decision above says that patient-to-relative edges exist only "when the
generator marks the relative as having consented to disclosure", but it does
not say how a relative link is represented or which records it joins. The
first version of the link sources (#30) took the link's relationship code as
the selector. That leaks between relatives who share a code: when a proband
has entries about two siblings and only sibling B's link is disclosed, the
entry about sibling C would also be joined to B's records. The variant source
also needed a convention for how a variant result names its catalogue row,
and that convention has to match what the flattener (ADR-0021) actually
writes.

### Decision
**The relative link is a contract.** `RelativeLink` and `EntryRef` are in
`ehr_strata.contracts` (module `contracts/links.py`). A `RelativeLink` has:

- `link_id`;
- `proband_ehr_id` and `relative_ehr_id`, which must differ;
- `proband_entries`, a non-empty set of `EntryRef(versioned_object_id,
  entry_path)`;
- `relationship_terminology` and `relationship_code`;
- `disclosure_allowed`, a strict `bool`, so `1`, `"true"` and `None` are
  refused rather than read as `True`.

An `EntryRef` is the override key of ADR-0019: the versioned object ID,
without system ID and version, plus the entry path. It holds for every
version of the composition as long as the entry path is unchanged.
`record_id` is the SHA-256 of the same two values, so it is equally stable,
but it is a hash; the pair can be read and checked by a person. The
generator (#12) produces one link per relative and records which of the
proband's entries are about that relative.

**`patient_to_relative` (`RelativeLinkSource`):**
- **Sources:** only the entries the link names. Each must be given, in
  Tier 2, in the proband's EHR, have a relative as its subject and carry the
  link's relationship code. The code is a consistency guard, not a selector:
  a named entry with another code gives no edge.
- **Destinations:** the records of the relative's EHR that are in Tier 2
  and whose subject is the relative themself (`subject_is_relative` false).
  These are the relative's own Tier 2 records (in practice their variant
  results). The relative's own family
  history about third people is never reached, and neither is anything
  outside Tier 2.
- **Closed by default:**
  - an entry that does not validate gives no edge;
  - if it names a link ID (a non-blank string), every entry with that ID is
    closed, and if it names a proband and a relative EHR, every link for
    that pair is closed;
  - a link ID given twice with different content is closed;
  - every link that names an `EntryRef` also named by a link of the same
    proband to a different relative's EHR is closed, whatever the flags: one
    entry is about one relative;
  - if any link for a (proband, relative) pair has `disclosure_allowed`
    other than `True`, the whole pair is closed;
  - a `RelativeLink` object is validated again from its dump, so one built
    with `model_construct` is refused like a mapping would be.

**`condition_to_variant` (`ConditionVariantLinkSource`):**
- **How a variant result names its catalogue row.** The generator writes
  the catalogue row's `name` verbatim as the DV_PARSABLE value of ELEMENT
  at0101 ("Variant") of `CLUSTER.genomic_variant_result.v1`. The flattener
  writes a DV_PARSABLE as the text item `(element name, value)`, without a
  path and without the formalism (ADR-0021). The link source matches the
  value exactly, with no trimming or case folding, in a text item named
  "Variant", in a Tier 2 entry that contains the cluster. The name is
  ClinVar's label for the allele (for example
  `NM_007294.4(BRCA1):c.190T>G (p.Cys64Gly)`). It is not asserted to be
  strict HGVS.
- **Conditions per variant.** A condition counts only if it is in the rows
  of the variant's own catalogue row, not in any row for the gene. The
  per-condition table holds a GenCC submission for a variant only when
  ClinVar reports that condition for that variant. A condition of another
  variant of the same gene is not stated for this one by any source.
- **The patient's own result only.** A variant result whose subject is a
  relative is never a destination.
- **`gencc_classification` in evidence** is the CURIE of the GenCC curation's
  classification of gene and condition. It is provenance of that curation,
  so a reader can find the submission, and is never rendered as text about
  the patient.
- **Matching a problem's condition.** A `MONDO` code on the problem matches
  directly. Any other code matches only through a `condition_map` supplied
  as data. No SNOMED CT to MONDO map is in the repository.

### Consequences
- #12 writes `RelativeLink` records, naming the proband's entries by
  `EntryRef`, and writes the catalogue name verbatim at at0101.
  `docs/templates/TEMPLATE_SPEC.md` refers to this convention.
- #31 builds `RelativeLinkSource` from those links. For each edge it decides
  which EHR's `replace_edges` call carries it.
- `drug_to_variant` waits for data. The catalogue names drugs only in
  ClinVar's free-text phenotype list, and no map from drug codes to
  catalogue rows is in the repository.

## Amendment of 2026-12-14: variant results deferred (#12, #125)

### Problem
The generator (#12) writes through the composition builders (#8). Their only
committable template, the 2020 IPS draft (CKM `1013.26.376`, ADR-0024), holds
neither `CLUSTER.genomic_variant_result` nor `EVALUATION.family_history`
(checked against the archetype IDs in
`third_party/ckm/templates/international_patient_summary.opt`).

### Decision
- No variant results are written. The rule above, that each member's variant
  results are in their own EHR, is **not met yet**. The relatives' EHRs exist
  and are empty, so `patient_to_relative` has no destinations, and
  `condition_to_variant` has no data: no entry carries a catalogue name at
  at0101. Who carries what is in the generator's ground truth only
  (`Family.ground_truth()`).
- The proband's family history entry is the IPS `problem_diagnosis` with a
  `PARTY_RELATED` subject (Tier 2 by T2-RELATIVE-SUBJECT). All of a family's
  such entries go in one composition, one per problem section (the template
  allows one in "Problem List" and one in "Past History of Illnesses"), so a
  third affected relative needs a second composition.
- The template's mandatory sections are filled with the fixed medication
  absence statement and an allergy whose substance is
  `SYNTHETIC no allergy recorded` (`ehr_strata.data.families.load.NO_ALLERGY`).
  These are about the proband: the allergy is in Tier 0 and Tier 1 (tier
  model 0.4, #123), the medication absence statement in Tier 0 only. The loader returns them as
  `LoadedFamily.filler_entries`. Ground truth, the question generator and the
  evaluation must exclude them, preferably through `filler_entries` or by that
  exact substance text and the medication absence entry.
- Deferred to #125: variant results and `condition_to_variant` data, once a
  project template on current archetypes with the genomic variant cluster
  exists. That is option (c) of ADR-0005 and ADR-0024, which awaits the
  owner's decision.

## Amendment of 2026-12-14 (third): variant results on the project template (#125, towards #14)

### Problem
The project template `ehr_strata.project_summary.v0` (ADR-0026) holds
`EVALUATION.family_history.v2` and `CLUSTER.genomic_variant_result.v1`
inside `CLUSTER.laboratory_test_analyte.v1` of
`OBSERVATION.laboratory_test_result.v1`. The web template EHRbase 2.40.0
gives for it names ELEMENT at0101 of the cluster `variant`, a DV_PARSABLE
with no constraint on its formalism, and makes every entry optional. The
deferral of the previous amendment can be lifted for cohorts built on it.

### Decision
- Recipes with `generator: project-builder` (`cohorts/ci50-v2.yaml`,
  `cohorts/eval500-v2.yaml`) build every patient on the project template.
  `ci50.yaml` and `eval500.yaml` keep the IPS path of the previous amendment
  unchanged.
- **Variant results in their own EHR.** Every member who carries at least one
  variant allele gets, in their own EHR, a laboratory test result whose
  analyte holds a genomic variant result: the catalogue row's `name`
  verbatim as the value of at0101, with formalism `text/plain` (the name is
  ClinVar's label, not asserted to be strict HGVS), and an allelic state of
  the archetype's list from the genotype. The archetype defines at0101 as
  the variation at the genomic level following the HGVS nomenclature; here
  it is used as the carrier of ClinVar's label for the allele, which is
  often transcript-level (`NM_...:c.`) and is not claimed to be genomic-level
  HGVS. A reader must not parse it as such. Allelic state: one allele (X-linked male)
  "Hemizygous", two variant alleles "Homozygous", otherwise "Heterozygous".
  Non-carriers get no result. The rule of the original decision is met for
  these cohorts.
- **Family history.** The proband gets one `EVALUATION.family_history.v2`
  entry per affected relative, one per composition (the builder writes each
  node once). Its subject is the relative (`PARTY_RELATED` with the openEHR
  relationship code), so the relative link names it and `RelativeLinkSource`
  reads its relationship as before. Its per-problem name is coded with the
  locus's MONDO identifier from the per-condition table (GenCC).
- **The condition of an affected member.** Every affected member gets a
  problem about themself whose name is coded with the same MONDO identifier,
  as `MONDO` / `MONDO:nnnnnnn`, verbatim from the per-condition table. It is
  recorded as Active, Chronic and Ongoing, a modelling choice that puts it in
  Tier 1. For a susceptibility condition such as the BRCA1/BRCA2
  "breast-ovarian cancer, familial, susceptibility to" entries, this records
  the predisposition as an active chronic problem, not a cancer diagnosis. It is what `condition_to_variant` matches to the variant result in
  the same EHR. No other code is written and no SNOMED CT map is assumed.
- Each patient's indefinite medication order is in the composition of the
  chronic problem it treats, so it is never dated before that problem's
  onset.
- No filler entry is written on this path; `filler_entries` is empty.

### Consequences
- On the loaded `ci50-v2` cohort the link builder gives
  `condition_to_variant` and `patient_to_relative` edges
  (`tests/integration/test_cohort_recipes_v2.py`).
- The first recipes' manifests and counts do not change.
