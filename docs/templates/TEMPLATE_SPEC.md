# Template specification v0

Status: draft for building in Archetype Designer, 2026-12-13 (issue #5).

This document specifies the operational templates (OPT 1.4) that ehr-strata
still needs: an encounter, a problem list, a medication list, a family
history, a genomic result and a patient summary composition. Each section
gives the root archetype, every included archetype with its ID and revision,
the paths constrained, the occurrences in the template, and the tier each
entry is expected to land in under `rules/tier_model.yaml` (version 0.2).

**Everything here was read from the openEHR CKM mirror at commit `1801d13`
(2026-12-10)**, through `third_party/ckm/mirror_manifest.json`.
`tests/unit/data/test_template_spec.py` checks that every archetype in a table
below is in the mirror with the stated revision and that every path in a path
table is a node path of its archetype; nothing here is invented. Template IDs
(`ehr_strata.*.v0`) are names this project chooses, not openEHR codes.

## Templates already in the repository

`third_party/ckm/templates/` holds the two CKM IPS section templates (IPS
Problem List, IPS Allergies and Intolerances; CC BY-SA 4.0, sources in
`third_party/ckm/ATTRIBUTION.md`). `strata templates upload` puts every OPT
there on EHRbase, idempotently; its behaviour, and what EHRbase does with
SECTION-rooted templates (they upload, but no composition with clinical
content can be committed against them), are described in `templates/README.md`.

## How to read the tables

- **Archetype tables** list the archetypes of a template: ID, revision and
  lifecycle state at `1801d13`, and where the archetype is placed. "content"
  means the composition's `content` attribute; a slot is named by the path of
  the slot node in the parent archetype.
- **Path tables**, one per archetype under a `#### ` heading, list the nodes
  the template keeps. Paths are relative to the archetype root, exactly as in
  the ADL (`/data[at0001]/items[at0002]`). A node not listed is removed
  (occurrences `0..0`) unless the row "everything else" says otherwise.
  "Archetype" is the occurrences in the ADL, "Template" the occurrences to
  set. The value constraints are those of the archetype unless the row says
  more; at-codes are the archetype's own.
- **Tier** names the rules of `rules/tier_model.yaml` that are expected to
  fire for an entry of that archetype in that template, with the conditions.
  The rules decide, not this table: it exists so that the generator and the
  golden files can be checked against an expectation.

## Findings that affect every template

1. **Every CKM COMPOSITION archetype these templates can use fixes the
   category to `event` (`openehr::433`)**, including
   `openEHR-EHR-COMPOSITION.problem_list.v2` and
   `openEHR-EHR-COMPOSITION.medication_list.v1`. At `1801d13` only three
   draft COMPOSITION archetypes allow `persistent` (`openehr::431`):
   `openEHR-EHR-COMPOSITION.care_plan.v0`,
   `openEHR-EHR-COMPOSITION.advance_care.v0` and
   `openEHR-EHR-COMPOSITION.therapeutic_precautions.v0`. A template can only
   narrow an archetype's constraint, so a problem list or medication list built
   on the CKM archetypes is an `event` composition. The rules `T1-PERSISTENT`
   and `T1-LONG-TERM-MEDICATION` test `composition_category: persistent` and so
   **never fire** for these templates, and `T0-EVENT-IN-EPISODE` and
   `T0-PAST-EVENT` fire instead. SPEC section 6 ("Tier 1: entries in
   `persistent` compositions (problem list, medication list …)") cannot be met
   this way. The tier columns below state what the rules do as they stand.
   How to resolve this (rules keyed on the composition archetype, a local
   specialisation with category 431, or a change request to CKM) is a decision
   for the owner and is recorded in ADR-0005; this document does not take it.
2. **The laboratory result's "Test result" slot does not admit the genomic
   variant cluster.** `openEHR-EHR-OBSERVATION.laboratory_test_result.v1`
   (1.2.8) allows at `/data[at0001]/events[at0002]/data[at0003]/items[at0097]`
   only `CLUSTER.laboratory_test_analyte.v1` and
   `CLUSTER.laboratory_test_panel.v0`/`.v1`. The CKM example template
   "Genomics example template" (in the mirror under `local/templates/`) still
   places `CLUSTER.genomic_variant_result.v0` there (not in the mirror), which
   the current slot no longer allows. Section 5 therefore places the variant
   in the analyte's open slot "Analyte result detail" (`/items[at0014]`,
   include `.*`).
3. **The CKM IPS Problem List template removes "Course label" (`at0077`) and
   "Episodicity" (`at0001`) from `CLUSTER.problem_qualifier.v2`.** The Tier 1
   rule for chronic problems reads exactly these two elements. Where this
   document reuses that template's constraints it adds them back.
4. `openEHR-EHR-EVALUATION.absence.v2` and
   `openEHR-EHR-EVALUATION.exclusion_global.v1`, which both IPS section
   templates contain, are not in `known_archetypes` of the rule file. Their
   entries are handled by `UNKNOWN-ARCHETYPE-RECENT` (Tier 0, current) or
   `UNKNOWN-ARCHETYPE-OLD` (unassigned, reported).

## 1. Encounter

| Field | Value |
|---|---|
| Template ID | `ehr_strata.encounter.v0` |
| Root | `openEHR-EHR-COMPOSITION.encounter.v1`, category `event` (433) |
| Purpose | one clinical contact: vital signs, problems addressed, results, orders |

| Archetype | Revision | Lifecycle | Placed at | Template occurrences |
|---|---|---|---|---|
| `openEHR-EHR-COMPOSITION.encounter.v1` | 1.0.12 | published | root | 1..1 |
| `openEHR-EHR-OBSERVATION.blood_pressure.v2` | 2.0.17 | published | content | 0..1 |
| `openEHR-EHR-OBSERVATION.pulse.v2` | 2.0.9 | published | content | 0..1 |
| `openEHR-EHR-OBSERVATION.body_temperature.v2` | 2.1.11 | published | content | 0..1 |
| `openEHR-EHR-OBSERVATION.pulse_oximetry.v1` | 1.1.6 | published | content | 0..1 |
| `openEHR-EHR-OBSERVATION.respiration.v2` | 2.0.12 | published | content | 0..1 |
| `openEHR-EHR-OBSERVATION.body_weight.v2` | 2.1.12 | published | content | 0..1 |
| `openEHR-EHR-OBSERVATION.height.v2` | 2.1.1 | published | content | 0..1 |
| `openEHR-EHR-EVALUATION.problem_diagnosis.v1` | 1.7.4 | published | content | 0..* |
| `openEHR-EHR-CLUSTER.problem_qualifier.v2` | 2.1.1 | published | problem_diagnosis `/data[at0001]/items[at0046]` | 0..1 |
| `openEHR-EHR-OBSERVATION.laboratory_test_result.v1` | 1.2.8 | published | content | 0..* |
| `openEHR-EHR-CLUSTER.laboratory_test_analyte.v1` | 1.2.3 | published | laboratory_test_result `/data[at0001]/events[at0002]/data[at0003]/items[at0097]` | 0..* |
| `openEHR-EHR-INSTRUCTION.medication_order.v3` | 3.2.1 | published | content | 0..* |
| `openEHR-EHR-INSTRUCTION.service_request.v1` | 1.1.3-alpha | in_development | content | 0..* |

#### `openEHR-EHR-COMPOSITION.encounter.v1` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/` | COMPOSITION | 1..1 | 1..1 | category fixed by the archetype to `openehr::433` (event); `context/start_time` required (RM) |
| `/context/other_context[at0001]` | ITEM_TREE | 1..1 | 1..1 | |
| `/context/other_context[at0001]/items[at0002]` | CLUSTER | 0..* | 0..0 | Extension slot, not used |

#### `openEHR-EHR-OBSERVATION.blood_pressure.v2` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/events[at0006]` | EVENT | 0..* | 1..1 | Any event; its `time` is the entry time |
| `/data[at0001]/events[at0006]/data[at0003]/items[at0004]` | ELEMENT | 0..1 | 1..1 | Systolic, DV_QUANTITY as in the archetype |
| `/data[at0001]/events[at0006]/data[at0003]/items[at0005]` | ELEMENT | 0..1 | 1..1 | Diastolic, DV_QUANTITY as in the archetype |
| `/data[at0001]/events[at1042]` | INTERVAL_EVENT | 0..1 | 0..0 | 24 hour average, not used |

Everything else of the archetype: kept as in the archetype, not populated by
the generator.

#### `openEHR-EHR-OBSERVATION.pulse.v2` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0002]/events[at0003]` | EVENT | 0..* | 1..1 | Any event |
| `/data[at0002]/events[at0003]/data[at0001]/items[at0004]` | ELEMENT | 0..1 | 1..1 | Rate, DV_QUANTITY as in the archetype |
| `/data[at0002]/events[at1036]` | INTERVAL_EVENT | 0..1 | 0..0 | Maximum, not used |

#### `openEHR-EHR-OBSERVATION.body_temperature.v2` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0002]/events[at0003]` | EVENT | 0..* | 1..1 | Any event |
| `/data[at0002]/events[at0003]/data[at0001]/items[at0004]` | ELEMENT | 1..1 | 1..1 | Temperature, DV_QUANTITY as in the archetype |

#### `openEHR-EHR-OBSERVATION.pulse_oximetry.v1` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/events[at0002]` | EVENT | 0..* | 1..1 | Any event |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0006]` | ELEMENT | 0..1 | 1..1 | SpO₂, DV_PROPORTION as in the archetype |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0054]` | CLUSTER | 0..* | 0..0 | Waveform slot, not used |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0060]` | CLUSTER | 0..* | 0..0 | Multimedia image slot, not used |

#### `openEHR-EHR-OBSERVATION.respiration.v2` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/events[at0002]` | EVENT | 0..* | 1..1 | Any event |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0004]` | ELEMENT | 0..1 | 1..1 | Rate, DV_QUANTITY as in the archetype |

#### `openEHR-EHR-OBSERVATION.body_weight.v2` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0002]/events[at0003]` | EVENT | 0..* | 1..1 | Any event |
| `/data[at0002]/events[at0003]/data[at0001]/items[at0004]` | ELEMENT | 1..1 | 1..1 | Weight, DV_QUANTITY as in the archetype |
| `/data[at0002]/events[at0026]` | POINT_EVENT | 0..1 | 0..0 | Birth, not used |

#### `openEHR-EHR-OBSERVATION.height.v2` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/events[at0002]` | EVENT | 0..* | 1..1 | Any event |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0004]` | ELEMENT | 1..1 | 1..1 | Height/Length, DV_QUANTITY as in the archetype |
| `/data[at0001]/events[at0021]` | POINT_EVENT | 0..1 | 0..0 | Birth, not used |

#### `openEHR-EHR-EVALUATION.problem_diagnosis.v1` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/items[at0002]` | ELEMENT | 1..1 | 1..1 | Problem/Diagnosis name, DV_TEXT or DV_CODED_TEXT (terminology bound when the template is built) |
| `/data[at0001]/items[at0077]` | ELEMENT | 0..1 | 0..1 | Date/time of onset |
| `/data[at0001]/items[at0003]` | ELEMENT | 0..1 | 0..1 | Date/time clinically recognised |
| `/data[at0001]/items[at0005]` | ELEMENT | 0..1 | 0..1 | Severity: `at0047` Mild, `at0048` Moderate, `at0049` Severe |
| `/data[at0001]/items[at0030]` | ELEMENT | 0..1 | 0..1 | Date/time of resolution (the rules' `resolved` predicate) |
| `/data[at0001]/items[at0046]` | CLUSTER | 0..* | 0..1 | Status slot, filled with `CLUSTER.problem_qualifier.v2` |
| `/data[at0001]/items[at0073]` | ELEMENT | 0..1 | 0..1 | Diagnostic certainty: `at0074`, `at0075`, `at0076` |
| `/data[at0001]/items[at0069]` | ELEMENT | 0..1 | 0..1 | Comment |
| `/protocol[at0032]/items[at0070]` | ELEMENT | 0..1 | 0..1 | Last updated |

#### `openEHR-EHR-CLUSTER.problem_qualifier.v2` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0003]` | ELEMENT | 0..1 | 0..1 | Active/Inactive?: `at0026` Active, `at0027` Inactive |
| `/items[at0001]` | ELEMENT | 0..1 | 0..1 | Episodicity: `at0034` New, `at0035` Ongoing, `at0070` Indeterminate |
| `/items[at0077]` | ELEMENT | 0..1 | 0..1 | Course label: `at0081` Acute, `at0094` Acute-on-chronic, `at0079` Chronic |
| `/items[at0060]` | ELEMENT | 0..1 | 0..1 | Current/Past?: `at0062` Current, `at0061` Past |
| `/items[at0004]` | ELEMENT | 0..1 | 0..1 | Diagnostic status |

#### `openEHR-EHR-OBSERVATION.laboratory_test_result.v1` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/events[at0002]` | EVENT | 0..* | 1..1 | Any event |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0005]` | ELEMENT | 1..1 | 1..1 | Test name (LOINC bound when the template is built) |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0073]` | ELEMENT | 0..* | 0..1 | Overall test status |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0097]` | CLUSTER | 0..* | 1..* | Test result slot, filled with `CLUSTER.laboratory_test_analyte.v1` |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0057]` | ELEMENT | 0..1 | 0..1 | Conclusion |

#### `openEHR-EHR-CLUSTER.laboratory_test_analyte.v1` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0024]` | ELEMENT | 0..1 | 1..1 | Analyte name |
| `/items[at0001]` | ELEMENT | 0..* | 1..1 | Analyte result: the archetype leaves the value open; the template constrains it to DV_QUANTITY (numbers stay numbers, rule 5) |
| `/items[at0004]` | ELEMENT | 0..1 | 0..1 | Reference range guidance |
| `/items[at0005]` | ELEMENT | 0..* | 0..1 | Result status |

#### `openEHR-EHR-INSTRUCTION.medication_order.v3` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/activities[at0001]` | ACTIVITY | 0..* | 1..1 | Order |
| `/activities[at0001]/description[at0002]/items[at0070]` | ELEMENT | 1..1 | 1..1 | Medication item |
| `/activities[at0001]/description[at0002]/items[at0091]` | ELEMENT | 0..* | 0..1 | Route |
| `/activities[at0001]/description[at0002]/items[at0009]` | ELEMENT | 0..1 | 0..1 | Overall directions description |
| `/activities[at0001]/description[at0002]/items[at0018]` | ELEMENT | 0..* | 0..* | Clinical indication |
| `/activities[at0001]/description[at0002]/items[at0113]/items[at0012]` | ELEMENT | 0..1 | 0..1 | Order start date/time |
| `/activities[at0001]/description[at0002]/items[at0113]/items[at0013]` | ELEMENT | 0..1 | 0..1 | Order stop date/time |

#### `openEHR-EHR-INSTRUCTION.service_request.v1` (encounter)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/activities[at0001]` | ACTIVITY | 1..* | 1..1 | Current Activity |
| `/activities[at0001]/description[at0009]/items[at0121]` | ELEMENT | 1..1 | 1..1 | Service name |
| `/activities[at0001]/description[at0009]/items[at0062]` | ELEMENT | 0..* | 0..* | Reason for request |
| `/activities[at0001]/description[at0009]/items[at0068]` | ELEMENT | 0..1 | 0..1 | Urgency |

`INSTRUCTION.service_request.v1` is in development (1.1.3-alpha); its
revision is pinned here and may change on CKM.

**Tiers (encounter).** The composition is `event`.

| Entry | Expected rules |
|---|---|
| any observation, instruction or problem with entry time or composition start in the episode window (14 days), not resolved, not Inactive | `T0-EVENT-IN-EPISODE` (Tier 0, current) |
| the same, outside the window or resolved or Inactive | `T0-PAST-EVENT` (Tier 0, past) |
| observation or instruction with entry time within 30 days | also `T0-RECENT-OBSERVATION-OR-INSTRUCTION` (Tier 0, current) |
| problem with Active `at0026`, not resolved | also `T0-ACTIVE-PROBLEM` (Tier 0, current) |
| problem with Course label Chronic `at0079` or Acute-on-chronic `at0094`, or Episodicity Ongoing `at0035` | also `T1-CHRONIC-OR-ONGOING-PROBLEM` (Tier 1) |
| problem with Acute-on-chronic `at0094`, not resolved, not Inactive | also `T0-T1-ACUTE-ON-CHRONIC` (Tiers 0 and 1, current) |

## 2. Problem list

| Field | Value |
|---|---|
| Template ID | `ehr_strata.problem_list.v0` |
| Root | `openEHR-EHR-COMPOSITION.problem_list.v2`, category `event` (433) as fixed by the archetype (finding 1) |
| Purpose | the persistent list of problems and diagnoses |
| Reuses | the constraints of the CKM IPS Problem List template (`third_party/ckm/templates/ips_problem_list.opt`), with Course label and Episodicity added back (finding 3) |

| Archetype | Revision | Lifecycle | Placed at | Template occurrences |
|---|---|---|---|---|
| `openEHR-EHR-COMPOSITION.problem_list.v2` | 2.0.2 | published | root | 1..1 |
| `openEHR-EHR-EVALUATION.problem_diagnosis.v1` | 1.7.4 | published | content | 0..* |
| `openEHR-EHR-CLUSTER.problem_qualifier.v2` | 2.1.1 | published | problem_diagnosis `/data[at0001]/items[at0046]` | 0..1 |
| `openEHR-EHR-CLUSTER.clinical_evidence.v1` | 1.3.1 | published | problem_diagnosis `/data[at0001]/items[at0043]` | 0..* |
| `openEHR-EHR-EVALUATION.absence.v2` | 2.0.2 | published | content | 0..1 |
| `openEHR-EHR-EVALUATION.exclusion_global.v1` | 1.1.4 | published | content | 0..1 |

#### `openEHR-EHR-COMPOSITION.problem_list.v2` (problem list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/` | COMPOSITION | 1..1 | 1..1 | category fixed by the archetype to `openehr::433` (event) |
| `/context/other_context[at0006]` | ITEM_TREE | 1..1 | 1..1 | |
| `/context/other_context[at0006]/items[at0008]` | CLUSTER | 0..* | 0..0 | Extension slot, not used |

#### `openEHR-EHR-EVALUATION.problem_diagnosis.v1` (problem list)

As in the IPS Problem List template:

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/items[at0002]` | ELEMENT | 1..1 | 1..1 | Problem/Diagnosis name |
| `/data[at0001]/items[at0012]` | ELEMENT | 0..* | 0..* | Body site |
| `/data[at0001]/items[at0077]` | ELEMENT | 0..1 | 0..1 | Date/time of onset |
| `/data[at0001]/items[at0005]` | ELEMENT | 0..1 | 0..1 | Severity: `at0047`, `at0048`, `at0049` |
| `/data[at0001]/items[at0030]` | ELEMENT | 0..1 | 0..1 | Date/time of resolution |
| `/data[at0001]/items[at0046]` | CLUSTER | 0..* | 0..1 | Status slot: `CLUSTER.problem_qualifier.v2` |
| `/data[at0001]/items[at0073]` | ELEMENT | 0..1 | 0..1 | Diagnostic certainty: `at0074`, `at0075`, `at0076` |
| `/data[at0001]/items[at0069]` | ELEMENT | 0..1 | 0..1 | Comment |

The IPS template fills the open slot "Specific details"
(`/data[at0001]/items[at0043]`) with `CLUSTER.clinical_evidence.v1`; this
template does the same, keeping only "Evidence" and "Result":

#### `openEHR-EHR-CLUSTER.clinical_evidence.v1` (problem list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0003]` | ELEMENT | 0..1 | 0..1 | Evidence |
| `/items[at0005]` | ELEMENT | 0..* | 0..* | Result |

#### `openEHR-EHR-CLUSTER.problem_qualifier.v2` (problem list)

The IPS template keeps Active/Inactive, Resolution phase, Remission status and
Occurrence. This template keeps those and adds back Course label and
Episodicity:

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0003]` | ELEMENT | 0..1 | 0..1 | Active/Inactive?: `at0026` Active, `at0027` Inactive |
| `/items[at0083]` | ELEMENT | 0..1 | 0..1 | Resolution phase (IPS narrows it to `at0084`, `at0097`) |
| `/items[at0089]` | ELEMENT | 0..1 | 0..1 | Remission status (IPS narrows it to `at0090`) |
| `/items[at0071]` | ELEMENT | 0..1 | 0..1 | Occurrence (IPS narrows it to `at0096`) |
| `/items[at0077]` | ELEMENT | 0..1 | 0..1 | Course label: `at0081`, `at0094`, `at0079` (not in the IPS template) |
| `/items[at0001]` | ELEMENT | 0..1 | 0..1 | Episodicity: `at0034`, `at0035`, `at0070` (not in the IPS template) |

#### `openEHR-EHR-EVALUATION.absence.v2` (problem list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/items[at0002]` | ELEMENT | 1..1 | 1..1 | Absence statement ("no known problems") |
| `/data[at0001]/items[at0005]` | ELEMENT | 0..* | 0..1 | Reason for absence |

#### `openEHR-EHR-EVALUATION.exclusion_global.v1` (problem list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/items[at0002]` | ELEMENT | 1..1 | 1..1 | Global exclusion statement (the IPS template narrows it to `at0003`) |

**Tiers (problem list).** As built from the CKM archetype the composition is
`event` (finding 1), so `T1-PERSISTENT` does not fire.

| Entry | Expected rules |
|---|---|
| problem/diagnosis | as in the encounter: `T0-EVENT-IN-EPISODE` or `T0-PAST-EVENT`; `T0-ACTIVE-PROBLEM` when Active (the rule's `not persistent` holds); `T1-CHRONIC-OR-ONGOING-PROBLEM` when Chronic, Acute-on-chronic or Ongoing; `T0-T1-ACUTE-ON-CHRONIC` when Acute-on-chronic |
| absence, global exclusion | unknown archetype: `UNKNOWN-ARCHETYPE-RECENT` or `UNKNOWN-ARCHETYPE-OLD` |

With a persistent composition (if the owner decides so), the same problem
entries would get `T1-PERSISTENT` and not the `event` rules.

## 3. Medication list

| Field | Value |
|---|---|
| Template ID | `ehr_strata.medication_list.v0` |
| Root | `openEHR-EHR-COMPOSITION.medication_list.v1`, category `event` (433) as fixed by the archetype (finding 1) |
| Purpose | the current medications: long-term orders and medication summaries |

| Archetype | Revision | Lifecycle | Placed at | Template occurrences |
|---|---|---|---|---|
| `openEHR-EHR-COMPOSITION.medication_list.v1` | 1.0.4 | published | root | 1..1 |
| `openEHR-EHR-INSTRUCTION.medication_order.v3` | 3.2.1 | published | content | 0..* |
| `openEHR-EHR-CLUSTER.therapeutic_direction.v1` | 1.4.2 | published | medication_order `/activities[at0001]/description[at0002]/items[at0177]` | 0..* |
| `openEHR-EHR-CLUSTER.dosage.v2` | 2.0.3 | published | therapeutic_direction `/items[at0176]` | 0..* |
| `openEHR-EHR-EVALUATION.medication_summary.v1` | 1.0.1 | published | content | 0..* |

#### `openEHR-EHR-COMPOSITION.medication_list.v1` (medication list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/` | COMPOSITION | 1..1 | 1..1 | category fixed by the archetype to `openehr::433` (event) |
| `/context/other_context[at0005]/items[at0006]` | CLUSTER | 0..* | 0..0 | Extension slot, not used |

#### `openEHR-EHR-INSTRUCTION.medication_order.v3` (medication list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/activities[at0001]` | ACTIVITY | 0..* | 1..1 | Order |
| `/activities[at0001]/description[at0002]/items[at0070]` | ELEMENT | 1..1 | 1..1 | Medication item (terminology bound when the template is built) |
| `/activities[at0001]/description[at0002]/items[at0091]` | ELEMENT | 0..* | 0..1 | Route |
| `/activities[at0001]/description[at0002]/items[at0009]` | ELEMENT | 0..1 | 0..1 | Overall directions description |
| `/activities[at0001]/description[at0002]/items[at0177]` | CLUSTER | 0..* | 0..* | Structured dose and timing directions: `CLUSTER.therapeutic_direction.v1` |
| `/activities[at0001]/description[at0002]/items[at0018]` | ELEMENT | 0..* | 0..* | Clinical indication |
| `/activities[at0001]/description[at0002]/items[at0148]` | ELEMENT | 0..* | 0..* | Therapeutic intent |
| `/activities[at0001]/description[at0002]/items[at0113]/items[at0012]` | ELEMENT | 0..1 | 0..1 | Order start date/time |
| `/activities[at0001]/description[at0002]/items[at0113]/items[at0013]` | ELEMENT | 0..1 | 0..1 | Order stop date/time |
| `/activities[at0001]/description[at0002]/items[at0062]` | CLUSTER | 0..1 | 0..0 | Medication safety, not used |
| `/activities[at0001]/description[at0002]/items[at0129]` | CLUSTER | 0..1 | 0..0 | Dispense directions, not used |
| `/protocol[at0005]/items[at0004]` | ELEMENT | 0..* | 0..1 | Order identifier |

`INSTRUCTION.medication_order.v3` has no coded element that marks an order as
long-term (as the rule file says), so "long-term" can only come from the
composition.

#### `openEHR-EHR-CLUSTER.therapeutic_direction.v1` (medication list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0176]` | CLUSTER | 0..* | 0..* | Dosage slot: `CLUSTER.dosage.v2` |
| `/items[at0066]` | ELEMENT | 0..1 | 0..1 | Direction duration |

#### `openEHR-EHR-CLUSTER.dosage.v2` (medication list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0144]` | ELEMENT | 0..1 | 0..1 | Dose |
| `/items[at0178]` | ELEMENT | 0..1 | 0..1 | Dose description |
| `/items[at0037]` | CLUSTER | 0..* | 0..0 | Daily timing slot, not used in v0 |

#### `openEHR-EHR-EVALUATION.medication_summary.v1` (medication list)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/items[at0002]` | ELEMENT | 1..1 | 1..1 | Medication name |
| `/data[at0001]/items[at0028]` | ELEMENT | 0..* | 0..* | Clinical indication |
| `/data[at0001]/items[at0009]` | ELEMENT | 0..1 | 0..1 | Onset of use |
| `/data[at0001]/items[at0010]` | ELEMENT | 0..1 | 0..1 | Cessation of use |
| `/data[at0001]/items[at0008]` | CLUSTER | 0..* | 0..0 | Episode, not used in v0 |
| `/protocol[at0005]/items[at0006]` | ELEMENT | 0..1 | 0..1 | Last updated |

**Tiers (medication list).** As built from the CKM archetype the composition
is `event` (finding 1): `T1-PERSISTENT` and `T1-LONG-TERM-MEDICATION` do not
fire.

| Entry | Expected rules |
|---|---|
| medication order | `T0-EVENT-IN-EPISODE` or `T0-PAST-EVENT`; `T0-RECENT-OBSERVATION-OR-INSTRUCTION` when its entry time is within 30 days. No Tier 1 rule fires. |
| medication summary | `T0-EVENT-IN-EPISODE` or `T0-PAST-EVENT`. No Tier 1 rule fires. |

With a persistent composition both entries would get `T1-PERSISTENT`, and the
order also `T1-LONG-TERM-MEDICATION`.

## 4. Family history

| Field | Value |
|---|---|
| Template ID | `ehr_strata.family_history.v0` |
| Root | `openEHR-EHR-COMPOSITION.family_history.v0`, category `event` (433) |
| Purpose | the proband's record of one relative's history (ADR-0012: one entry per relative) |

| Archetype | Revision | Lifecycle | Placed at | Template occurrences |
|---|---|---|---|---|
| `openEHR-EHR-COMPOSITION.family_history.v0` | 0.0.1-alpha | in_development | root | 1..1 |
| `openEHR-EHR-EVALUATION.family_history.v2` | 2.0.5-alpha | in_development | content | 1..* |
| `openEHR-EHR-CLUSTER.family_prevalence.v1` | 1.1.0 | published | family_history `/data[at0001]/items[at0028]/items[at0059]` | 0..* |

Both the composition and the entry archetype are in development; their
revisions are pinned here (ADR-0005: Tier 2 rests on a draft archetype).

#### `openEHR-EHR-COMPOSITION.family_history.v0` (family history)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/` | COMPOSITION | 1..1 | 1..1 | category fixed by the archetype to `openehr::433` (event) |
| `/context/other_context[at0003]/items[at0005]` | CLUSTER | 0..* | 0..0 | Extension slot, not used |

#### `openEHR-EHR-EVALUATION.family_history.v2` (family history)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/` | EVALUATION | 1..1 | 1..* | `subject`: the archetype does not constrain it; the data builder sets `PARTY_RELATED` with the relationship (ADR-0012) |
| `/data[at0001]/items[at0002]` | ELEMENT | 0..1 | 0..1 | Summary |
| `/data[at0001]/items[at0028]` | CLUSTER | 0..* | 0..* | Per problem |
| `/data[at0001]/items[at0028]/items[at0029]` | ELEMENT | 0..1 | 1..1 | Problem/diagnosis name |
| `/data[at0001]/items[at0028]/items[at0059]` | CLUSTER | 0..* | 0..* | Problem details slot: `CLUSTER.family_prevalence.v1` |
| `/data[at0001]/items[at0003]` | CLUSTER | 0..* | 1..1 | Per family member: the one relative of this entry |
| `/data[at0001]/items[at0003]/items[at0016]` | ELEMENT | 0..1 | 1..1 | Relationship, DV_TEXT in the archetype; a terminology may be bound when the template is built (none is chosen here) |
| `/data[at0001]/items[at0003]/items[at0064]` | ELEMENT | 0..1 | 0..1 | Relationship degree: `at0065` First, `at0066` Second, `at0067` Third degree relative |
| `/data[at0001]/items[at0003]/items[at0068]` | ELEMENT | 0..1 | 0..1 | Family line: `at0069` Maternal, `at0070` Paternal |
| `/data[at0001]/items[at0003]/items[at0060]` | ELEMENT | 0..1 | 0..1 | Biological sex |
| `/data[at0001]/items[at0003]/items[at0023]` | ELEMENT | 0..1 | 0..1 | Deceased? |
| `/data[at0001]/items[at0003]/items[at0008]` | CLUSTER | 0..* | 0..* | Clinical history |
| `/data[at0001]/items[at0003]/items[at0008]/items[at0009]` | ELEMENT | 0..1 | 1..1 | Problem/diagnosis name |
| `/data[at0001]/items[at0003]/items[at0008]/items[at0010]` | ELEMENT | 0..1 | 0..1 | Age at onset |
| `/data[at0001]/items[at0003]/items[at0048]` | CLUSTER | 0..* | 0..0 | Family member details slot, not used (no names, ever) |
| `/data[at0001]/items[at0003]/items[at0004]` | ELEMENT | 0..1 | 0..0 | Family member name, not used (no names, ever) |
| `/data[at0001]/items[at0053]` | CLUSTER | 0..* | 0..0 | Multimedia, not used |
| `/protocol[at0025]/items[at0026]` | ELEMENT | 0..1 | 0..1 | Last Updated |

#### `openEHR-EHR-CLUSTER.family_prevalence.v1` (family history)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0055]` | ELEMENT | 0..1 | 0..1 | Genetic predisposition? |
| `/items[at0056]` | ELEMENT | 0..1 | 0..1 | Inheritance type |
| `/items[at0031]` | CLUSTER | 0..* | 0..* | Affected family |
| `/items[at0031]/items[at0032]` | ELEMENT | 0..1 | 0..1 | Relationship degree |
| `/items[at0031]/items[at0034]` | ELEMENT | 0..1 | 0..1 | Number affected |

No archetype links a relative's own EHR or variant result to this entry
(ADR-0005); the edge lives only in the Tier 2 index (ADR-0012).

**Tiers (family history).**

| Entry | Expected rules |
|---|---|
| family history | `T2-FAMILY-HISTORY` (Tier 2), and `T2-RELATIVE-SUBJECT` with subject `PARTY_RELATED`; no Tier 0 or 1 rule (they all exclude hereditary entries) |

## 5. Genomic result

| Field | Value |
|---|---|
| Template ID | `ehr_strata.genomic_result.v0` |
| Root | `openEHR-EHR-COMPOSITION.report-result.v1`, category `event` (433) |
| Purpose | one person's variant result (ADR-0012: parents' results are in their own EHRs) |

There is no genetic-test OBSERVATION archetype (ADR-0005): the variant is
carried by `CLUSTER.genomic_variant_result.v1` inside
`OBSERVATION.laboratory_test_result.v1`, in the analyte's open slot (finding 2).

| Archetype | Revision | Lifecycle | Placed at | Template occurrences |
|---|---|---|---|---|
| `openEHR-EHR-COMPOSITION.report-result.v1` | 1.1.0 | published | root | 1..1 |
| `openEHR-EHR-OBSERVATION.laboratory_test_result.v1` | 1.2.8 | published | content | 1..1 |
| `openEHR-EHR-CLUSTER.laboratory_test_analyte.v1` | 1.2.3 | published | laboratory_test_result `/data[at0001]/events[at0002]/data[at0003]/items[at0097]` | 1..* |
| `openEHR-EHR-CLUSTER.genomic_variant_result.v1` | 1.1.1 | published | laboratory_test_analyte `/items[at0014]` | 1..* |
| `openEHR-EHR-CLUSTER.genomic_substitution_variant.v1` | 1.0.4 | published | genomic_variant_result `/items[at0045]` | 0..1 |

Other structured variant clusters the slot `/items[at0045]` admits, all
version 1 in the mirror (deletion, insertion, deletion-insertion,
duplication, inversion, conversion, copy number, repeated sequence), can be
added when the variant catalogue needs them; v0 uses the HGVS string
(`/items[at0101]`) and, for single-nucleotide variants, the substitution
cluster.

#### `openEHR-EHR-COMPOSITION.report-result.v1` (genomic result)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/` | COMPOSITION | 1..1 | 1..1 | category fixed by the archetype to `openehr::433` (event) |
| `/context/other_context[at0001]/items[at0002]` | ELEMENT | 0..1 | 0..1 | Report ID |
| `/context/other_context[at0001]/items[at0005]` | ELEMENT | 0..1 | 0..1 | Status |
| `/context/other_context[at0001]/items[at0006]` | CLUSTER | 0..* | 0..0 | Extension slot, not used |

#### `openEHR-EHR-OBSERVATION.laboratory_test_result.v1` (genomic result)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/events[at0002]` | EVENT | 0..* | 1..1 | Any event |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0005]` | ELEMENT | 1..1 | 1..1 | Test name |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0097]` | CLUSTER | 0..* | 1..* | Test result slot: `CLUSTER.laboratory_test_analyte.v1` |
| `/data[at0001]/events[at0002]/data[at0003]/items[at0057]` | ELEMENT | 0..1 | 0..1 | Conclusion |
| `/protocol[at0004]/items[at0121]` | ELEMENT | 0..1 | 0..1 | Test method |

#### `openEHR-EHR-CLUSTER.laboratory_test_analyte.v1` (genomic result)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0024]` | ELEMENT | 0..1 | 1..1 | Analyte name: the gene or test target |
| `/items[at0014]` | CLUSTER | 0..* | 1..* | Analyte result detail slot (include `.*`): `CLUSTER.genomic_variant_result.v1` |
| `/items[at0001]` | ELEMENT | 0..* | 0..0 | Analyte result, not used: the result is the variant cluster |

#### `openEHR-EHR-CLUSTER.genomic_variant_result.v1` (genomic result)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0101]` | ELEMENT | 0..1 | 1..1 | Variant, DV_PARSABLE: the catalogue row's `name` copied verbatim (ClinVar's label, not asserted to be strict HGVS; never written by hand). The `condition_to_variant` link source matches this value exactly (ADR-0012, amendment of 2026-12-13) |
| `/items[at0045]` | CLUSTER | 0..* | 0..1 | Structured variant slot: `CLUSTER.genomic_substitution_variant.v1` |
| `/items[at0102]` | CLUSTER | 0..* | 0..* | Variant identification slot (ClinVar accession through `CLUSTER.knowledge_base_reference.v1`, to be added with the catalogue issue) |
| `/items[at0008]` | CLUSTER | 0..* | 0..1 | Transcript |
| `/items[at0008]/items[at0011]` | ELEMENT | 0..1 | 0..1 | DNA change |
| `/items[at0008]/items[at0012]` | ELEMENT | 0..1 | 0..1 | Amino acid change |
| `/items[at0008]/items[at0019]` | CLUSTER | 0..1 | 1..1 | Gene |
| `/items[at0008]/items[at0019]/items[at0020]` | ELEMENT | 1..1 | 1..1 | Gene symbol |
| `/items[at0008]/items[at0058]` | ELEMENT | 0..1 | 0..1 | ACMG classification: `at0071` Pathogenic, `at0072` Likely pathogenic, `at0073` Uncertain significance, `at0074` Likely benign, `at0075` Benign |
| `/items[at0039]` | ELEMENT | 0..1 | 0..1 | Genotype |
| `/items[at0040]` | ELEMENT | 0..1 | 1..1 | Allelic state: `at0078` Homozygous, `at0079` Heterozygous, `at0080` Hemizygous (also `at0076`, `at0077`) |

#### `openEHR-EHR-CLUSTER.genomic_substitution_variant.v1` (genomic result)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0001]` | ELEMENT | 1..1 | 1..1 | Position substituted |
| `/items[at0003]` | ELEMENT | 1..1 | 1..1 | Reference nucleotide |
| `/items[at0005]` | ELEMENT | 1..1 | 1..1 | New nucleotide |

**Tiers (genomic result).**

| Entry | Expected rules |
|---|---|
| laboratory result containing the variant cluster | `T2-GENOMIC-VARIANT` (Tier 2; the flattener marks the entry with the contained archetype, ADR-0016); no Tier 0 or 1 rule |

## 6. Patient summary

| Field | Value |
|---|---|
| Template ID | `ehr_strata.patient_summary.v0` |
| Root | `openEHR-EHR-COMPOSITION.health_summary.v1`, category `event` (433) |
| Purpose | an IPS-style summary built only on archetype versions present at `1801d13` (option (c) of the ADR-0005 amendment; buildable whatever the owner decides about the CKM IPS composition template) |
| Reuses | the two CKM IPS section templates in `third_party/ckm/templates/` as sections, with the problem qualifier changes of section 2 |

| Archetype | Revision | Lifecycle | Placed at | Template occurrences |
|---|---|---|---|---|
| `openEHR-EHR-COMPOSITION.health_summary.v1` | 1.0.4 | published | root | 1..1 |
| `openEHR-EHR-SECTION.adhoc.v1` | 1.0.12 | published | content, three times: "Problem list", "Allergies and intolerances", "Medication summary" | 1..1 each |
| `openEHR-EHR-EVALUATION.problem_diagnosis.v1` | 1.7.4 | published | "Problem list" section `items` | 0..* |
| `openEHR-EHR-CLUSTER.problem_qualifier.v2` | 2.1.1 | published | problem_diagnosis `/data[at0001]/items[at0046]` | 0..1 |
| `openEHR-EHR-EVALUATION.adverse_reaction_risk.v2` | 2.0.2 | published | "Allergies and intolerances" section `items` | 0..* |
| `openEHR-EHR-CLUSTER.adverse_reaction_event.v1` | 1.0.2 | published | adverse_reaction_risk `/data[at0001]/items[at0129]` | 0..* |
| `openEHR-EHR-EVALUATION.medication_summary.v1` | 1.0.1 | published | "Medication summary" section `items` | 0..* |
| `openEHR-EHR-EVALUATION.absence.v2` | 2.0.2 | published | each section `items` | 0..1 |
| `openEHR-EHR-EVALUATION.exclusion_global.v1` | 1.1.4 | published | each section `items` | 0..1 |

The two IPS section templates can be embedded as they are in Archetype
Designer for the first two sections; the "Problem list" section then needs
the two qualifier elements of section 2 added back (finding 3). The
"Medication summary" section uses the medication summary constraints of
section 3.

#### `openEHR-EHR-COMPOSITION.health_summary.v1` (patient summary)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/` | COMPOSITION | 1..1 | 1..1 | category fixed by the archetype to `openehr::433` (event) |
| `/context/other_context[at0001]/items[at0002]` | CLUSTER | 0..* | 0..0 | Extension slot, not used |

#### `openEHR-EHR-SECTION.adhoc.v1` (patient summary)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/` | SECTION | 1..1 | 1..1 | used three times, each renamed in the template ("Problem list", "Allergies and intolerances", "Medication summary") |

#### `openEHR-EHR-EVALUATION.adverse_reaction_risk.v2` (patient summary)

As in the IPS Allergies and Intolerances template:

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/data[at0001]/items[at0002]` | ELEMENT | 1..1 | 1..1 | Substance |
| `/data[at0001]/items[at0130]` | ELEMENT | 0..1 | 0..1 | Active/inactive status: `at0131`, `at0132` |
| `/data[at0001]/items[at0063]` | ELEMENT | 0..1 | 0..1 | Verification status: `at0064`, `at0065`, `at0066` |
| `/data[at0001]/items[at0101]` | ELEMENT | 0..1 | 0..1 | Criticality: `at0102`, `at0103`, `at0124` |
| `/data[at0001]/items[at0120]` | ELEMENT | 0..1 | 0..1 | Category |
| `/data[at0001]/items[at0117]` | ELEMENT | 0..1 | 0..1 | Onset of last reaction |
| `/data[at0001]/items[at0133]` | ELEMENT | 0..1 | 0..1 | Onset of first reaction |
| `/data[at0001]/items[at0058]` | ELEMENT | 0..1 | 0..1 | Reaction mechanism |
| `/data[at0001]/items[at0129]` | CLUSTER | 0..* | 0..* | Reaction event summary: `CLUSTER.adverse_reaction_event.v1` |
| `/data[at0001]/items[at0006]` | ELEMENT | 0..1 | 0..1 | Comment |
| `/protocol[at0042]/items[at0062]` | ELEMENT | 0..1 | 0..0 | Last updated, removed by the IPS template |
| `/protocol[at0042]/items[at0047]` | ELEMENT | 0..* | 0..0 | Supporting clinical record information, removed by the IPS template |

#### `openEHR-EHR-CLUSTER.adverse_reaction_event.v1` (patient summary)

| Path | RM type | Archetype | Template | Constraint |
|---|---|---|---|---|
| `/items[at0001]` | ELEMENT | 0..1 | 0..1 | Specific substance |
| `/items[at0006]` | ELEMENT | 0..* | 1..* | Manifestation (the IPS template makes it required) |
| `/items[at0007]` | ELEMENT | 0..1 | 0..1 | Reaction description |
| `/items[at0008]` | ELEMENT | 0..1 | 0..1 | Onset of reaction |
| `/items[at0010]` | ELEMENT | 0..1 | 0..1 | Severity of reaction: `at0011`, `at0012`, `at0013` |
| `/items[at0017]` | ELEMENT | 0..1 | 0..1 | Route of exposure |
| `/items[at0024]` | ELEMENT | 0..1 | 0..1 | Comment |
| `/items[at0002]` | ELEMENT | 0..1 | 0..0 | Certainty, removed by the IPS template |

The problem/diagnosis, problem qualifier, medication summary, absence and
global exclusion constraints are those of sections 2 and 3.

**Tiers (patient summary).** The composition is `event`.

| Entry | Expected rules |
|---|---|
| problem/diagnosis | as in the problem list (section 2) |
| adverse reaction risk | `T0-EVENT-IN-EPISODE` or `T0-PAST-EVENT` (Tier 0); with a persistent composition it would be `T1-PERSISTENT` |
| medication summary | as in the medication list (section 3) |
| absence, global exclusion | `UNKNOWN-ARCHETYPE-RECENT` or `UNKNOWN-ARCHETYPE-OLD` |

## Not used, and why

- The CKM IPS composition template (`1013.26.376`) is not reused: 11 of its
  archetype IDs are not in the mirror at `1801d13` (ADR-0005 amendment). For
  example it uses
  `openEHR-EHR-CLUSTER.problem_qualifier.v1` (not in the mirror) and
  `openEHR-EHR-EVALUATION.adverse_reaction_risk.v1` (not in the mirror),
  where this document uses version 2 of both.
- The CKM section archetypes `openEHR-EHR-SECTION.problem_list.v0`,
  `openEHR-EHR-SECTION.medication_list.v0` and
  `openEHR-EHR-SECTION.adverse_reaction_list.v0` are in development; the
  summary uses `SECTION.adhoc.v1` (published), as the CKM IPS section
  templates do.

## Next step: building the templates

Each template above is to be built in **Archetype Designer**
(https://tools.openehr.org/designer/) from the archetypes of the mirror at
`1801d13`, exported as **OPT 1.4** (EHRbase 2.40.0 accepts nothing else),
committed to `third_party/ckm/templates/` with an entry in
`third_party/ckm/ATTRIBUTION.md`, and uploaded with `strata templates
upload`. Archetype Designer needs a user **account**; no automation of it
(Playwright or otherwise) was attempted in issue #5, and ADR-0005's plan to try
browser automation first stands for the issue that builds the templates. After
each export: regenerate the manifest
(`uv run python scripts/build_ckm_manifest.py --mirror DIR`), and the tests of
`tests/unit/data/test_ckm_templates.py` check the new OPT against the mirror
like the two IPS section templates. Finding 1 needs the owner's decision first,
since it decides the root archetype of the problem list and medication list.
