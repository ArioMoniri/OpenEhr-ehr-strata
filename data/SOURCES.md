# Data sources

Every external data source, with licence and retrieval date. Rows marked
"planned" are filled in by the issue that first downloads the source.
No real patient data is used anywhere in this project.

| Source | What we take | Licence | Version or commit | Retrieved | Status |
|---|---|---|---|---|---|
| Synthea (github.com/synthetichealth/synthea) | Generator for synthetic patients (FHIR R4) | Apache-2.0; SNOMED CT content inside output is subject to the SNOMED affiliate licence | v4.0.0 (2026-03-05) | planned | planned |
| openEHR CKM mirror (github.com/openEHR/CKM-mirror) | International archetypes (ADL 1.4) | CC BY-SA 4.0 | `1801d13` (2026-12-10) | 2026-12-13 (read only) | verified |
| FHIRconnect-mapping-lib (github.com/SevKohler/FHIRconnect-mapping-lib) | International Patient Summary OPT 1.4 templates; mapping reference | Apache-2.0 repository; CC BY-SA 4.0 archetype content | commit of 2026-10-30 | planned | planned |
| ClinVar `variant_summary` | Variant definitions and classifications (no individuals); 43 rows in `data/variant_catalogue.csv` | NCBI places no restrictions on use or distribution; acknowledgment requested; submitters may hold rights (quoted below) | weekly file, Last-Modified Wed, 09 Dec 2026 03:04:57 GMT | 2026-12-13 | downloaded, checksum below |
| GenCC submissions export | Mode of inheritance per gene and condition (no individuals) | CC0 1.0; attribution requested (quoted below) | weekly file, Last-Modified Sun, 13 Dec 2026 06:01:32 GMT | 2026-12-13 | downloaded, checksum below |
| SNOMED CT IPS Terminology | Allow-list of SNOMED CT codes usable in committed data | CC BY 4.0 | to be recorded | planned | needs fellow's registration |
| LOINC | Laboratory and vital-sign codes as emitted by Synthea | LOINC licence | as in Synthea 4.0.0 | planned | planned |

Explicitly not used: MIMIC in any form, any de-identified real dataset, any
sequenced individual's genome.

## Variant catalogue sources (issue 11)

`scripts/build_variant_catalogue.py` downloads both files, builds
`data/variant_catalogue.csv` (43 variants, from ClinVar) and
`data/variant_conditions.csv` (170 rows, from GenCC: the mode of inheritance
of each condition of a variant) and writes the same facts, plus the SHA-256
of the source line or record behind every row, to
`data/variant_catalogue.provenance.json`. The source files are not committed.
`make verify-catalogue CLINVAR=<file> GENCC=<file>` checks the committed files
against the two downloads and fails if either is absent or is another release.
Both hold records about variants, genes and conditions only; neither holds
data about an individual.

### ClinVar `variant_summary`

- URL: https://ftp.ncbi.nlm.nih.gov/pub/clinvar/tab_delimited/variant_summary.txt.gz
- Release: the file is regenerated weekly and has no release number. The
  server reported Last-Modified `Wed, 09 Dec 2026 03:04:57 GMT`.
- Retrieved: 2026-12-13T11:48:06Z
- Size: 459,392,210 bytes
- SHA-256: `317873b4521a42fe77aa8114ee0af0f7c508d013f4c4352b32162730bf858065`
- MD5: `b17bd8f0b44ad456b1478b38cbb1ecb7`, equal to the value NCBI publishes
  in `variant_summary.txt.gz.md5`.
- Column names are read from the file header. The descriptions are in
  https://ftp.ncbi.nlm.nih.gov/pub/clinvar/README.txt ("Last updated January
  13, 2026"). The header spells one column `PhenotypeIDS`; the README spells
  it `PhenotypeIDs`.
- Terms, from "Website and Data Usage Policies and Disclaimers",
  https://www.ncbi.nlm.nih.gov/home/about/policies/ (read 2026-12-13),
  section "Molecular Data Usage":

  > Databases of molecular data on the NCBI Web site include such examples as
  > nucleotide sequences (GenBank), protein sequences, macromolecular
  > structures, molecular variation, gene expression, and mapping data. They
  > are designed to provide and encourage access within the scientific
  > community to sources of current and comprehensive information. Therefore,
  > NCBI itself places no restrictions on the use or distribution of the data
  > contained therein. Nor do we accept data when the submitter has requested
  > restrictions on reuse or redistribution. However, some submitters of the
  > original data (or the country of origin of such data) may claim patent,
  > copyright, or other intellectual property rights in all or a portion of
  > the data (that has been submitted). NCBI is not in a position to assess
  > the validity of such claims and since there is no transfer of rights from
  > submitters to NCBI, NCBI has no rights to transfer to a third party.
  > Therefore, NCBI cannot provide comment or unrestricted permission
  > concerning the use, copying, or distribution of the information contained
  > in the molecular databases.

  Section "Copyright Status of Webpages" of the same page:

  > Information that is created by or for the US government on this site is
  > within the public domain. Public domain information on the National
  > Library of Medicine (NLM) Web pages may be freely distributed and copied.
  > However, it is requested that in any subsequent use of this work, NLM be
  > given appropriate acknowledgment.

- OMIM content inside ClinVar. The same section of the policy page names
  OMIM among resources with material "that may be protected by U.S. and
  foreign copyright laws", and says that those "reproducing, redistributing,
  or making commercial use of this information are expected to adhere to the
  terms and conditions asserted by the copyright holder". OMIM is a trademark
  of Johns Hopkins University and its content has its own terms of use.
  ClinVar's `PhenotypeIDS` and `PhenotypeList` fields contain OMIM numbers as
  cross-references and some condition titles in OMIM's style (for example
  titles in capitals). The catalogue copies these two ClinVar fields verbatim
  into `phenotype_ids` and `phenotype_list`, so that every row can be checked
  against its source line; no OMIM file is downloaded or used. The generator
  must not take condition identifiers or names from these two columns. It
  takes them from `data/variant_conditions.csv`, which holds MONDO
  identifiers and GenCC's titles (CC0). GenCC states on its download page
  that "Due to licensing restrictions, a GenCC download does not include OMIM
  data."
- Not read: the ClinVar page on maintenance and use,
  https://www.ncbi.nlm.nih.gov/clinvar/docs/maintenance_use/, answered with a
  browser check (reCAPTCHA) instead of its text on 2026-12-13. The wording
  above is therefore NCBI's general policy, not a ClinVar-specific statement.

### GenCC submissions export

- URL: https://thegencc.org/download/action/submissions-export-tsv?format=new
  (the format with `sgc_id` and `version_number` as the first two columns; the
  download page calls the older `uuid` format deprecated).
- Release: the file is updated weekly and has no release number. The server
  reported Last-Modified `Sun, 13 Dec 2026 06:01:32 GMT` and ETag
  `3978d3774713624ca1fabf21b3653be5`, which is the MD5 of the file.
- Retrieved: 2026-12-13T11:48:08Z
- Size: 26,029,403 bytes
- SHA-256: `b2ae17f35cab98dcc14572d5edeb3e3a1d1874ba7aeed0e7bed157bfd2b2ada8`
- Terms, from https://thegencc.org/terms (read 2026-12-13):

  > The GenCC data are available free of restriction under a CC0 1.0 Universal
  > (CC0 1.0) Public Domain Dedication. The GenCC requests that you give
  > attribution to GenCC and the contributing sources whenever possible and
  > appropriate.

  The same page, under "Citing the GenCC":

  > To cite a specific content on our website, please use the following
  > format:
  >
  > The Gene Curation Coalition. URL [date accessed].

  It also points to the GenCC flagship manuscript in Genetics in Medicine:
  https://www.gimjournal.org/article/S1098-3600(22)00746-8/fulltext
- Citation, in the format asked for: The Gene Curation Coalition.
  https://thegencc.org/download/action/submissions-export-tsv?format=new
  [accessed 2026-12-13].
- Attribution, following the page's example statement: the curated content in
  `data/variant_conditions.csv` was obtained from the Gene Curation Coalition
  (www.thegencc.org) on 2026-12-13 and includes contributions from the
  following organisations: Ambry Genetics, ClinGen, G2P, Genomics England
  PanelApp, Labcorp Genetics (formerly Invitae), Laboratory for Molecular
  Medicine, Myriad Women's Health, Natera, PanelApp Australia (70 submissions,
  classified Definitive or Strong). The submitter of every row is in its
  `submitter_title` column.
- Not joined: drug-response rows. GenCC curates gene-disease relationships, so
  the pharmacogenomic rule sets `join_inheritance = false` and those rows have
  no mode of inheritance.
