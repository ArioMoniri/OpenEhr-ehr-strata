# ADR-0004: Synthea to openEHR through our own builder

## Decision
Pin Synthea 4.0.0. Convert its FHIR R4 bundles with a small builder in this
repository that writes compositions against our templates. The published
FHIRconnect IPS mappings are used as a reference for field correspondences,
and are credited in NOTICE.

## Candidates
- **Own builder** (chosen).
- **openFHIR engine 3.0.8** with FHIRconnect mappings. Apache-2.0, active
  (release 2026-11-30).

## Criteria and reasoning
| Criterion | Own builder | openFHIR |
|---|---|---|
| Ground truth for evaluation | The builder knows which generator event became which entry. | A second mapping layer to trace through. |
| Coverage of what we need | We write exactly the entries our templates need. | Mapping library covers IPS problem, allergy, medication, lab; no encounter, family history or genomic mappings found. |
| Input profile | Reads Synthea's US Core output directly. | IPS mappings expect IPS-profiled FHIR. |
| Moving parts | One language, no extra service. | A Java service; the engine supports FHIRconnect 0.9.0 while the spec is at 1.0.0. |
| Hereditary data | Not FHIR-sourced in any case. | Not applicable. |

openFHIR is the better choice for a real FHIR-to-openEHR integration. For a
synthetic-data generator whose main requirement is known ground truth, it adds
a dependency without removing work.

## Evidence
- github.com/synthetichealth/synthea tag v4.0.0 (2026-03-05), Apache-2.0,
  JDK 17+. Run with fixed `-s` and `-cs` seeds and a fixed reference date.
- github.com/openFHIR/openfhir (3.0.8, 2026-11-30); README says the open
  edition is not intended for production use.
- github.com/SevKohler/FHIRconnect-mapping-lib (2026-10-30), Apache-2.0,
  116 mapping files, including `projects/org.openehr/IPS`.
- EHRbase fhir-bridge is no longer maintained (last commit 2024-04-08).

## Validation
Every composition is validated before it is loaded into the target CDR, by
committing it to a disposable EHRbase of the same pinned version with all
validation flags on. Anything rejected fails the build. An offline Python
validator (oehrpy 0.20.0) is evaluated in the builder issue; its coverage of
template constraints is unverified.

## Consequences
Bulk Synthea output is never committed; only the seeds and the recipe are.
