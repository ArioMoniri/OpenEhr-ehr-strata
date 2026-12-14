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

## Amendment, 2026-12-13: what was found about the IPS templates (issue #5)

Status of the decision on the IPS composition template: **pending with the
owner.** This section records findings and options; it does not decide.
(Decided 2026-12-14: option (a), for now; see ADR-0024.)
(2026-12-14, #121: the two SECTION templates below are dropped from the
template set; see ADR-0024, amendment.)

### The CKM IPS composition template

CKM template `1013.26.376`, "International Patient Summary" (status DRAFT,
asset version 1, last modified 2020-08-18, root
`openEHR-EHR-COMPOSITION.health_summary.v1`), was downloaded on 2026-12-13
from `https://ckm.openehr.org/ckm/rest/v1/templates/1013.26.376/opt` (SHA-256
`981c66aa2b30e7ef686ab02859f65da773c1d97fbe97adc64935e15ebf1b08ad`; its
`licence` field is empty). It uses 40 archetype IDs. 29 are in the mirror at
`1801d13`; **11 are not**. For most, only a newer major version is there.
The last column is the mirror commit that deleted the file:

| Archetype ID in the OPT | In the mirror at `1801d13` | Left the mirror |
|---|---|---|
| `openEHR-EHR-CLUSTER.dosage.v1` | `.v2` only | `846e645a`, 2021-12-24 |
| `openEHR-EHR-CLUSTER.medication.v1` | `.v2` only | `3658a9b3`, 2021-12-24 |
| `openEHR-EHR-CLUSTER.problem_qualifier.v1` | `.v2` only | `d7e325a3`, 2022-12-13 |
| `openEHR-EHR-CLUSTER.imaging_finding.v0` | none | `122efb01`, 2022-05-06 |
| `openEHR-EHR-CLUSTER.multimedia_source.v0` | none | no deletion found in the history |
| `openEHR-EHR-EVALUATION.advance_care_directive.v1` | `.v2` only | `dea82b65`, 2022-09-23 |
| `openEHR-EHR-EVALUATION.adverse_reaction_risk.v1` | `.v2` only | `9d19916b`, 2023-09-11 |
| `openEHR-EHR-EVALUATION.limitation_of_treatment.v0` | none | `90af40ec`, 2020-11-07 |
| `openEHR-EHR-EVALUATION.tobacco_smoking_summary.v1` | `.v2` only | `b1998df7`, 2026-04-27 |
| `openEHR-EHR-OBSERVATION.exclusion_pregnancy.v0` | none | `51455049`, 2022-04-08 |
| `openEHR-EHR-OBSERVATION.imaging_exam_result.v0` | `.v1` only | `35b492bd`, 2022-05-19 |

There is revision drift as well: for two archetypes that are in the mirror,
the OPT uses at-codes their ADL at `1801d13` does not define
(`EVALUATION.pregnancy_summary.v0`: at0040 to at0044, at0059 and others;
`INSTRUCTION.service_request.v1`: at0144, at0145, at0147).

The copy in github.com/SevKohler/FHIRconnect-mapping-lib (commit
`2ba7cf5dc9c37d135e06571ae0a8e58b702b3471`, 2026-10-30), named under Evidence
above, is newer: its composition OPT still uses 2 archetype IDs that are not
in the mirror (`openEHR-EHR-EVALUATION.tobacco_smoking_summary.v1` and
`openEHR-EHR-OBSERVATION.exclusion_pregnancy.v0`); its five section OPTs use
only archetypes in the mirror.

CKM project `1013.30.135`, "International Patient Summary (IPS)", has two
section templates, status INITIAL, licence field CC BY-SA 4.0, every
archetype and every at-code of which is in the mirror at `1801d13`:
`1013.26.1363` "IPS Problem List" and `1013.26.1365` "IPS Allergies and
Intolerances". Both are rooted in `openEHR-EHR-SECTION.adhoc.v1`. EHRbase
2.40.0 accepts them, but no composition with clinical content can be
committed against them (`templates/README.md`).

### Options (decision pending with the owner)

- **(a)** Use the CKM IPS composition OPT as it is. The attribution would
  record the 11 superseded archetypes against the last mirror commit that
  held each, and the check would read the mirror's history, not `1801d13`.
  This bends the rule that every archetype exists at the pinned commit.
- **(b)** Ship only the two CKM IPS section templates, which pass the check,
  and reuse their constraints. Nothing clinical can be committed against them
  as they are.
- **(c)** Do not reuse the CKM IPS composition template; build every
  template, a summary composition included, in Archetype Designer on the
  archetype versions present at `1801d13`, from `docs/templates/TEMPLATE_SPEC.md`.

Issue #5 implements (b) as the base that bends no rule, and specifies the
summary composition of (c) in `TEMPLATE_SPEC.md` so that (c) is buildable.
Choosing between (a) and (c), or both, is open.

### Two further findings that need a decision

- **Composition category.** At `1801d13`, `COMPOSITION.encounter.v1`,
  `COMPOSITION.problem_list.v2`, `COMPOSITION.medication_list.v1`,
  `COMPOSITION.health_summary.v1` and `COMPOSITION.family_history.v0` fix the
  category to `event` (`openehr::433`). Of all COMPOSITION archetypes in the
  mirror only three drafts allow `persistent` (431):
  `COMPOSITION.care_plan.v0` (listed above), `COMPOSITION.advance_care.v0` and
  `COMPOSITION.therapeutic_precautions.v0`. A template cannot widen an
  archetype's constraint. The Tier 1 rules `T1-PERSISTENT` and
  `T1-LONG-TERM-MEDICATION`, and SPEC section 6, assume a persistent problem
  list and medication list. Open: key those rules on the composition
  archetype, use a local specialisation with category 431, ask CKM, or
  another way.
- **Genomic result.** The "Test result" slot of
  `OBSERVATION.laboratory_test_result.v1` (1.2.8) admits only the analyte and
  panel clusters, not `CLUSTER.genomic_variant_result.v1`. `TEMPLATE_SPEC.md`
  places the variant in the analyte's open slot "Analyte result detail"; the
  alternative is the result's open slot "Structured test diagnosis".

### Licence statements

The mirror's `LICENSE` file at `1801d13` names CC BY-SA 3.0 Unported; every
archetype and both CKM section templates used state CC BY-SA 4.0 in their own
licence field. `third_party/ckm/` is distributed under CC BY-SA 4.0, as the
files state; the disagreement is recorded in `third_party/ckm/ATTRIBUTION.md`
and `NOTICE` and is a question for the openEHR Foundation.

## Addition, 2026-12-14: `CLUSTER.therapeutic_direction.v1` (issue #111)

`CLUSTER.therapeutic_direction.v1` (revision 1.4.2, published) is one of the
project's archetypes. It fills the slot at0177 "Structured dose and timing
directions" of `INSTRUCTION.medication_order.v3`
(`/activities[at0001]/description[at0002]/items[at0177]`), as
`docs/templates/TEMPLATE_SPEC.md` already uses it in the medication list. Its
item at0066 Direction duration (`DV_CODED_TEXT` with local at0067 Indefinite
and at0068 Indefinite - not to be discontinued) is the coded basis of the
long-term medication rule. Read from the ADL file in the mirror at `1801d13`.

The composition-category finding above is resolved by the owner's decision of
2026-12-14: Tier 1 is decided by entry archetypes and qualifiers, and no tier
rule reads `persistent` (ADR-0016 amendment of 2026-12-14, rule file 0.3).
