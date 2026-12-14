# ADR-0024: The 2020 IPS draft composition template, on superseded archetypes

## Status
Accepted 2026-12-14 by the project owner (decision appended to issue #5:
"use the 2020 IPS draft templates for now (as agreed in Phase 0), recording in
an ADR that they are on superseded archetypes; a template on current
archetypes can replace them later"). This chooses option (a) of ADR-0005,
amendment of 2026-12-13, for now; option (c) stays open as the replacement.

## Problem
The template set had only two CKM IPS section templates, rooted in
`openEHR-EHR-SECTION.adhoc.v1`. EHRbase 2.40.0 accepts them but commits no
composition with clinical content against them, so nothing in the repository
could put an entry inside a SECTION on the real CDR (#106), and the composition
builders (#8) had no composition template to build for.

## Decision
`third_party/ckm/templates/international_patient_summary.opt` is the OPT 1.4
of CKM template `1013.26.376`, "International Patient Summary", byte for byte
as CKM serves it. `strata templates upload` uploads it with the two section
templates; nothing in the command changed.

| Field | Value |
|---|---|
| Source | `https://ckm.openehr.org/ckm/rest/v1/templates/1013.26.376/opt` (openEHR CKM, the openEHR IPS work) |
| CKM project | International Patient Summary, `1013.30.130`; this is its only template (`/ckm/rest/v1/templates?cid-project=1013.30.130`, 2026-12-14) |
| CKM status, version | DRAFT, asset version 1, created and last modified 2020-08-18 |
| Template UID | `937fca6c-ec24-4c0f-8986-623843b6ebca` |
| Root | `openEHR-EHR-COMPOSITION.health_summary.v1` |
| Retrieved | 2026-12-14 (same SHA-256 as the download of 2026-12-13) |
| SHA-256 | `981c66aa2b30e7ef686ab02859f65da773c1d97fbe97adc64935e15ebf1b08ad` |
| Licence | none stated in the file (empty `licence` field, empty in CKM's OET too); distributed under CC BY-SA 4.0 as an adaptation of CC BY-SA archetypes, see below |

The openEHR GitHub organisation could not be searched from the build
environment (the GitHub API answered that the session is bound to its
configured repositories), so CKM is the only source used. CKM is the openEHR
International primary source for the IPS work.

### Archetype verification
Every archetype ID was read from the OPT (`ehr_strata.data.templates.parse_opt`)
and checked against the CKM mirror (https://github.com/openEHR/CKM-mirror) at
the pinned commit `1801d1317c2bdedfae19e039417d82dba1f86d2d` and, for those
not there, against the mirror's full history. The full per-archetype record
(revision, lifecycle state, path, commit, git blob, copyright, licence,
at-code drift) is in `third_party/ckm/ATTRIBUTION.md`; the tests in
`tests/unit/data/test_ckm_templates.py` check it against the OPT and
`third_party/ckm/mirror_manifest.json`.

40 archetype IDs; 29 are in the mirror at `1801d13`. These 11 are not
(superseded or withdrawn):

| Archetype ID in the OPT | Last mirror commit holding it, revision there | Removed in | At `1801d13` |
|---|---|---|---|
| `openEHR-EHR-CLUSTER.dosage.v1` | `3658a9b3`, 1.0.6-alpha | `846e645a`, 2021-12-24 | `.v2` only |
| `openEHR-EHR-CLUSTER.medication.v1` | `c534fcfb`, 1.0.6-alpha | `3658a9b3`, 2021-12-24 | `.v2` only |
| `openEHR-EHR-CLUSTER.problem_qualifier.v1` | `3a02ff48`, 1.0.2 (deprecated) | `d7e325a3`, 2022-12-13 | `.v2` only |
| `openEHR-EHR-CLUSTER.imaging_finding.v0` | `0449500c`, 0.0.1-alpha | `122efb01`, 2022-05-06 | none |
| `openEHR-EHR-CLUSTER.multimedia_source.v0` | never in the mirror | none | none |
| `openEHR-EHR-EVALUATION.advance_care_directive.v1` | `7644297e`, 1.2.1 (deprecated) | `dea82b65`, 2022-09-23 | `.v2` only |
| `openEHR-EHR-EVALUATION.adverse_reaction_risk.v1` | `f50b6225`, 1.2.3 (deprecated) | `9d19916b`, 2023-09-11 | `.v2` only |
| `openEHR-EHR-EVALUATION.limitation_of_treatment.v0` | `970173d9`, 0.0.1-alpha | `90af40ec`, 2020-11-07 | none |
| `openEHR-EHR-EVALUATION.tobacco_smoking_summary.v1` | `7fc85035`, 1.1.1 (deprecated) | `b1998df7`, 2026-04-27 | `.v2` only |
| `openEHR-EHR-OBSERVATION.exclusion_pregnancy.v0` | `0ec04bd1`, 0.0.1-alpha | `51455049`, 2022-04-08 | none |
| `openEHR-EHR-OBSERVATION.imaging_exam_result.v0` | `af6126eb`, 0.0.1-alpha | `35b492bd`, 2022-05-19 | `.v1` only |

At-code drift, also recorded: the OPT uses at-codes that the archetype at the
commit of its row does not define for `EVALUATION.pregnancy_summary.v0` and
`INSTRUCTION.service_request.v1` (in the mirror at `1801d13`) and for
`CLUSTER.dosage.v1`, `CLUSTER.imaging_finding.v0`, `CLUSTER.medication.v1`,
`CLUSTER.problem_qualifier.v1`, `EVALUATION.limitation_of_treatment.v0`
(`at029`, a malformed code in the OPT), `EVALUATION.tobacco_smoking_summary.v1`
and `OBSERVATION.imaging_exam_result.v0` (at their last mirror commit). The
template was built from revisions older than any the mirror's history records
for these. The exact codes are in the attribution.

`openEHR-EHR-CLUSTER.multimedia_source.v0` is in no mirror commit; the
repository records no source for its definition other than the OPT itself.

### The rule this bends
Issue #5's third criterion ("every archetype ID it uses exists in the pinned
CKM mirror with the recorded revision") holds for the two section templates
and for 29 of the 40 archetypes of the IPS draft. For the other 11 the check
is against the mirror's history, as option (a) of ADR-0005 described. This is
the owner's decision, not a quiet change.

### What EHRbase 2.40.0 does with it (checked 2026-12-14)
- Upload: 201; the stored OPT means the same as the file (C14N comparison).
- The web template is a COMPOSITION with 14 `SECTION.adhoc.v1` children;
  "Medication Summary", "Allergies & Intolerances" and "Problem List" have
  `min` 1, the other 11 `min` 0. A composition without one of the three is 422
  (`…name/value='Medication Summary']: Attribute has 0 occurrences, but must
  be 1..1`).
- A composition with one EVALUATION inside each mandatory SECTION commits
  (201). This is the first template in the repository whose SECTIONs accept
  content (#106).
- "Problem List" allows at most one `EVALUATION.problem_diagnosis.v1`: a
  second is 422 (`Attribute has 2 occurrences, but must be 0..1`). Repeated
  same-name entries inside one SECTION therefore cannot be tested with this
  template; #106's case of repeated entries stays open.
- The paths EHRbase reports are in `templates/README.md` and pinned by
  `tests/integration/test_templates.py`.

### Licence
The file states no licence. The archetypes it uses state CC BY-SA 4.0 (most),
CC BY-SA 3.0 (`CLUSTER.timing_daily.v1` at `1801d13`; `CLUSTER.dosage.v1`,
`CLUSTER.medication.v1`, `CLUSTER.problem_qualifier.v1`,
`EVALUATION.tobacco_smoking_summary.v1` at their last commit) or nothing
(`ACTION.care_plan.v0`, `EVALUATION.device_summary.v0`, which the mirror's
CC BY-SA 3.0 `LICENSE` covers); for `CLUSTER.multimedia_source.v0`, in no
mirror commit, no licence statement is available at all. An adaptation of CC BY-SA material must carry
the same licence or a later version of it, so the template is distributed in
`third_party/ckm/` under CC BY-SA 4.0 with the other CKM files (ADR-0010).
That the template itself states nothing is recorded in `NOTICE` and
`third_party/ckm/ATTRIBUTION.md`; confirming the licence with the openEHR
Foundation (the CKM custodian) is open.

## Consequences
- The composition builders (#8) build for this template; paths come from its
  web template.
- Category is fixed to `event` (433) by `COMPOSITION.health_summary.v1`, as
  ADR-0005's amendment found for all current composition archetypes but three
  drafts; the Tier 1 "persistent" question there is unchanged.
- Entries built on the superseded archetypes (`adverse_reaction_risk.v1`,
  `problem_qualifier.v1`, `medication.v1`, `dosage.v1`, …) carry those archetype
  IDs into the CDR and into the index. A later template on current archetypes
  will write different archetype IDs; queries and rules keyed on archetype IDs
  must name both until the data is regenerated (cohorts are generated, not
  committed, so regeneration is possible).
- Replacement: a template built on the archetypes at `1801d13`
  (`docs/templates/TEMPLATE_SPEC.md`, option (c) of ADR-0005) replaces this one
  when it exists; this ADR is then superseded.

## Rejected
- Waiting for option (c) before having any composition template: blocks #8 and
  #106.
- Editing the OPT to swap in current archetype versions: the result would be
  a template nobody published, built by hand, with paths and codes not taken
  from a primary source.
- The FHIRconnect-mapping-lib copy (ADR-0005): not an openEHR International
  source, and still 2 archetypes outside the mirror.

## Amendment, 2026-12-14: the two SECTION templates are dropped (#121)

Owner decision of 2026-12-14 (issue #121): EHRbase 2.40.0 accepts no
composition with clinical content against the two SECTION-rooted CKM IPS
templates, CKM `1013.26.1363` "IPS Problem List" and `1013.26.1365` "IPS
Allergies and Intolerances" (ADR-0005, amendment of 2026-12-13), so they are
removed from the template set.

- `third_party/ckm/templates/` holds `international_patient_summary.opt`
  alone; `strata templates upload` uploads only it. Nothing in the command
  changed.
- The builder registry (`ehr_strata.data.builders.BUILDERS`) has one entry,
  "International Patient Summary". Its refusal of the two SECTION templates
  (`NotCommittableTemplateError`) is removed; their IDs are no longer project
  templates, and `builder_for` raises `KeyError` for them.
- Their attribution is removed from `third_party/ckm/ATTRIBUTION.md` and
  `NOTICE`, as they are no longer distributed. The CKM mirror manifest is
  unchanged: every archetype it details is still named by the IPS draft or by
  `docs/templates/TEMPLATE_SPEC.md`.
- The integration tests that pinned what EHRbase 2.40.0 did with them (no
  example composition, FLAT commit 500, canonical commit 422, an empty
  composition naming the SECTION root stored) are removed with them. The
  findings stay recorded in ADR-0005's amendment of 2026-12-13.
- The section of "The rule this bends" that relied on them no longer applies:
  the template set is now only the IPS draft, whose 11 archetypes outside the
  mirror at `1801d13` are checked against the mirror's history.
- The two templates remain available from CKM. `docs/templates/TEMPLATE_SPEC.md`
  still cites the Problem List template's constraints as a design source;
  they are read from CKM, not from this repository.
