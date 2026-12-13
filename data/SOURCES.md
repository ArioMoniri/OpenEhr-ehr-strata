# Data sources

Every external data source, with licence and retrieval date. Rows marked
"planned" are filled in by the issue that first downloads the source.
No real patient data is used anywhere in this project.

| Source | What we take | Licence | Version or commit | Retrieved | Status |
|---|---|---|---|---|---|
| Synthea (github.com/synthetichealth/synthea) | Generator for synthetic patients (FHIR R4) | Apache-2.0; SNOMED CT content inside output is subject to the SNOMED affiliate licence | v4.0.0 (2026-03-05) | planned | planned |
| openEHR CKM mirror (github.com/openEHR/CKM-mirror) | International archetypes (ADL 1.4) | CC BY-SA 4.0 | `1801d13` (2026-12-10) | 2026-12-13 (read only) | verified |
| FHIRconnect-mapping-lib (github.com/SevKohler/FHIRconnect-mapping-lib) | International Patient Summary OPT 1.4 templates; mapping reference | Apache-2.0 repository; CC BY-SA 4.0 archetype content | commit of 2026-10-30 | planned | planned |
| ClinVar `variant_summary` | Variant definitions and classifications (no individuals) | NCBI: no restrictions stated, attribution requested (wording to be verified) | monthly release, to be recorded | planned | planned |
| GenCC | Gene-disease validity and mode of inheritance | CC0 1.0 | to be recorded | planned | planned |
| SNOMED CT IPS Terminology | Allow-list of SNOMED CT codes usable in committed data | CC BY 4.0 | to be recorded | planned | needs fellow's registration |
| LOINC | Laboratory and vital-sign codes as emitted by Synthea | LOINC licence | as in Synthea 4.0.0 | planned | planned |

Explicitly not used: MIMIC in any form, any de-identified real dataset, any
sequenced individual's genome.
