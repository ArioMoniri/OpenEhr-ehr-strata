# ADR-0005: Templates and archetypes

## Decision
Use international CKM archetypes pinned to CKM-mirror commit `1801d13`
(2026-12-10). Reuse the published International Patient Summary OPT 1.4 files
where they fit. For what they do not cover (event encounter, persistent
problem list, medication list, family history, genomic result), the fellow
exports OPT 1.4 from Archetype Designer from a written template specification.
The export is first attempted by browser automation (Playwright) against the
hosted Archetype Designer, as the fellow asked on 2026-12-13; this needs an
account for the tool. All CKM-derived files live in `third_party/ckm/` under CC BY-SA 4.0.

## Why a manual step
EHRbase accepts only OPT 1.4. No open-source tool was found that generates
OPT 1.4 from archetypes: Archie 4.1.0 produces OPT 2 only, and LinkEHR is
proprietary. Archetype Designer is free and is the tool named in the project
proforma for template modelling. The alternative, writing our own OPT 1.4
generator, is a project in itself and was rejected.

## Archetypes (state read from the ADL files in the mirror)
Published: `EVALUATION.problem_diagnosis.v1` (1.7.4),
`CLUSTER.problem_qualifier.v2` (2.1.1), `INSTRUCTION.medication_order.v3`
(3.2.1), `EVALUATION.medication_summary.v1`, `ACTION.medication.v1`,
`EVALUATION.adverse_reaction_risk.v2` (2.0.2),
`OBSERVATION.laboratory_test_result.v1` (1.2.8),
`CLUSTER.laboratory_test_analyte.v1`, the vital-sign observations
(`blood_pressure.v2`, `pulse.v2`, `body_temperature.v2`, `pulse_oximetry.v1`,
`respiration.v2`, `body_weight.v2`, `height.v2`), `COMPOSITION.encounter.v1`,
`COMPOSITION.problem_list.v2`, `COMPOSITION.medication_list.v1`,
`COMPOSITION.health_summary.v1`, `CLUSTER.genomic_variant_result.v1` (1.1.1)
and its variant clusters, `CLUSTER.family_prevalence.v1`.

**In development, not published:** `EVALUATION.family_history.v2`
(2.0.5-alpha), `COMPOSITION.family_history.v0`, `COMPOSITION.care_plan.v0`,
`INSTRUCTION.service_request.v1` (1.1.3-alpha).

## Consequences
- Tier 2 rests on a draft archetype. We pin the exact revision, say so in the
  documentation, and report what we learn to CKM.
- There is no genetic-test OBSERVATION archetype. Variant results are carried
  as `CLUSTER.genomic_variant_result.v1` inside
  `OBSERVATION.laboratory_test_result.v1`.
- No archetype links a relative's variant result to the patient, and there is
  no trio or pedigree model. We document this gap and propose it to CKM.
- The mirror tracks CKM trunk, so a revision may be ahead of the last
  published one. The template issue checks each against CKM.

## Evidence
- github.com/openEHR/CKM-mirror HEAD `1801d13` (2026-12-10): 691 ADL 1.4
  files, 44 OET files, no OPT files.
- github.com/SevKohler/FHIRconnect-mapping-lib,
  `projects/org.openehr/IPS/resources/openehr/templates/International Patient
  Summary.opt` and section OPTs; the embedded archetype text is CC BY-SA 4.0.
