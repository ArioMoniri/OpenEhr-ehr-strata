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
Every composition is validated before it is loaded into the target CDR, in
two steps.

1. The builder checks every ELEMENT value against the web template of its
   template: the `_type` must be one the template allows at that path, and a
   quantity must carry units the template allows.
2. The composition is committed to a disposable EHRbase of the same pinned
   version. Any answer that is not 2xx fails the build, 500 included.

Committing to EHRbase is necessary but not sufficient, which is why step 1
exists. An offline Python validator (oehrpy 0.20.0) is evaluated in the
builder issue; its coverage of template constraints is unverified.

Amended 2026-12-13 (issue #4 findings, verified against EHRbase 2.40.0). This
section used to say "with all validation flags on. Anything rejected fails
the build."

- The flags exist and are on. `application.yml` at tag v2.40.0 sets
  `ehrbase.validation.check-for-extra-nodes`, `validate-rm-constraints`,
  `validate-folders` and `validate-temporal-patterns` to `true`; neither the
  `docker` profile nor our Compose file changes them. External terminology
  validation (`validation.external-terminology.enabled`) is `false` by
  default and stays off: the stack has no terminology server.
- With those defaults EHRbase 2.40.0 stores wrong data value types with 201
  or 204. In an element that the test template constrains to DV_TEXT it
  stored a DV_QUANTITY, a DV_COUNT, a DV_BOOLEAN and a DV_DATE_TIME, among
  others, and a DV_CODED_TEXT with an unknown terminology or code. It rejects
  values that are invalid as RM objects in themselves (a DV_QUANTITY without
  units is 422, an unknown `_type` is 400).
- Some mistakes are answered with 500 instead of a client error. Reproduced
  here: a NUL character in a DV_TEXT, and a FLAT composition with a missing
  or unknown `templateId`. With the test template no wrong data value type
  gave a 500; the reviewer of issue #4 reports such cases with other
  templates, which this issue did not reproduce. The rule above does not
  depend on which: any non-2xx is a failure.
- Pinned by `test_what_ehrbase_validation_lets_through` in
  `tests/integration/test_openehr_client.py`.

## Consequences
Bulk Synthea output is never committed; only the seeds and the recipe are.
