# ADR-0026: A project composition template generated from the CKM mirror

## Status
Proposed (issue #134). Implements option (c) of ADR-0005's amendment of
2026-12-13, which ADR-0024 left open, by the owner's decision of 2026-12-14
on #134 ("generate a project composition template in code from the pinned CKM
mirror").

## Problem
The only composition template EHRbase 2.40.0 commits clinical content
against is the 2020 IPS draft (ADR-0024). It is built on superseded
archetypes: its problem qualifier (`CLUSTER.problem_qualifier.v1`) has no
course label and no episodicity, it has no therapeutic direction and no
family history or genomic entries. With it no record reaches Tier 1 as a
chronic problem or a long-term medication, and Tier 2 only through a
relative subject. The tier rules (0.4) read archetypes the cohort cannot
write.

A template editor (Archetype Designer) is not available to the build, and an
exported OPT is not reproducible from the repository.

## Decision
`scripts/build_project_template.py` generates
`third_party/ckm/templates/ehr_strata_project_summary.opt`, template ID
`ehr_strata.project_summary.v0`, from the ADL 1.4 files of the CKM mirror at
the pinned commit `1801d1317c2bdedfae19e039417d82dba1f86d2d` (ADR-0005).

- It reads each archetype with `git cat-file` at the commit and checks its
  git blob against `third_party/ckm/mirror_manifest.json`; the OPT records
  each archetype's revision and git blob in its `description`.
- It parses the definition (cADL) and the English term definitions with a
  small reader written for this (standard library only), and writes OPT 1.4
  XML in the layout the Ocean OPT generator uses for the CKM IPS template.
- It constrains only what the template needs: the entry archetypes are the
  children of the root's `content` (occurrences `0..*`, cardinality `0..*`
  unordered), and four slots are filled, each after checking the filler's ID
  against the slot's include pattern; the slot's occurrences are kept. No
  element is removed, renamed or narrowed.
- The output is the same bytes on every run: no time stamp, and the UID is
  `uuid5(NAMESPACE_URL, "urn:ehr-strata:template:ehr_strata.project_summary.v0")`.
  `--verify` regenerates and compares with the committed file.

### The archetypes
All in the mirror at `1801d13`; IDs, revisions, paths and slot patterns read
from the ADL files there.

| Archetype | Revision | Lifecycle | Placed at |
|---|---|---|---|
| `openEHR-EHR-COMPOSITION.health_summary.v1` | 1.0.4 | published | root (category `event`, 433, fixed by the archetype) |
| `openEHR-EHR-EVALUATION.problem_diagnosis.v1` | 1.7.4 | published | content |
| `openEHR-EHR-CLUSTER.problem_qualifier.v2` | 2.1.1 | published | problem_diagnosis "Status" slot `/data[at0001]/items[at0046]` |
| `openEHR-EHR-EVALUATION.adverse_reaction_risk.v2` | 2.0.2 | published | content |
| `openEHR-EHR-EVALUATION.medication_summary.v1` | 1.0.1 | published | content |
| `openEHR-EHR-INSTRUCTION.medication_order.v3` | 3.2.1 | published | content |
| `openEHR-EHR-CLUSTER.therapeutic_direction.v1` | 1.4.2 | published | medication_order "Structured dose and timing directions" slot `/activities[at0001]/description[at0002]/items[at0177]` |
| `openEHR-EHR-OBSERVATION.body_weight.v2` | 2.1.12 | published | content |
| `openEHR-EHR-EVALUATION.family_history.v2` | 2.0.5-alpha | in_development | content |
| `openEHR-EHR-OBSERVATION.laboratory_test_result.v1` | 1.2.8 | published | content |
| `openEHR-EHR-CLUSTER.laboratory_test_analyte.v1` | 1.2.3 | published | laboratory_test_result "Test result" slot `/data[at0001]/events[at0002]/data[at0003]/items[at0097]` |
| `openEHR-EHR-CLUSTER.genomic_variant_result.v1` | 1.1.1 | published | analyte "Analyte result detail" slot `/items[at0014]` (include `.*`) |

Two facts of the mirror shape the list:

- `EVALUATION.family_history` has no published version at `1801d13`; v2 is in
  development (ADR-0005 records it). It is used as it is.
- `CLUSTER.genomic_variant_result.v1` says it "has been designed to be
  nested in the 'Test result' SLOT within the OBSERVATION.laboratory_test_result
  archetype", but that slot of `laboratory_test_result.v1` at `1801d13` admits
  only `laboratory_test_analyte.v1` and `laboratory_test_panel.v0`/`.v1`. The
  variant is therefore placed in the analyte's open slot, as
  `docs/templates/TEMPLATE_SPEC.md` (finding 2) already decided.

### What EHRbase 2.40.0 does with it (checked 2026-12-14)
- Upload: 201. The stored OPT means the same as the file (C14N comparison,
  `tests/integration/test_templates.py`).
- The web template has the seven entry archetypes under the root, each
  `0..-1`, and the filled slots at their archetype paths.
- A composition holding one entry of any one type commits with the default
  validation, and so does one holding all of them
  (`tests/integration/test_project_template.py`).

### The tier rules on it (0.4, unchanged)
With one entry per composition and no other content:

| Entry | Rule that fires | Tier |
|---|---|---|
| problem, Active, no course label | `T0-ACTIVE-PROBLEM` | 0 (current) |
| problem, Chronic (`at0079`), Ongoing (`at0035`) | `T1-CHRONIC-OR-ONGOING-PROBLEM` | 1 |
| adverse reaction risk, medication summary | `T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY` | 1 |
| medication order, direction duration Indefinite (`at0067`) | `T1-LONG-TERM-MEDICATION` | 1 |
| body weight | `T0-RECENT-OBSERVATION-OR-INSTRUCTION` | 0 |
| family history | `T2-FAMILY-HISTORY` | 2 only |
| laboratory test result holding a genomic variant result | `T2-GENOMIC-VARIANT` | 2 only |

Because `health_summary.v1` fixes the category to `event`, every known entry
outside Tier 2 is also in Tier 0 by `T0-EVENT-IN-EPISODE` or `T0-PAST-EVENT`;
that is the rule set's design (ADR-0013, ADR-0016), not filler.

### The builder
`ehr_strata.data.builders.build_project_summary` writes at most one entry of
each type per composition through `CompositionDraft`, taking every path and
code from the web template. `CompositionDraft` gained three things the
template needs: an ELEMENT whose value may be one of several types (the
direction duration) is written with the one value set; an INSTRUCTION gets
the RM `narrative` (`"SYNTHETIC <name>"`); an ACTIVITY gets
`action_archetype_id` `/.*/`, which the archetype does not constrain.

## Limits
- The reader supports the cADL the twelve archetypes use: complex objects,
  `occurrences`, `existence`, `cardinality`, slots with `include` patterns,
  `use_node` (expanded into a copy, as the Ocean generator does), local and
  `openehr` code lists, `C_DV_QUANTITY`, and primitive strings, patterns,
  booleans, integer, real and duration ranges and duration patterns. Anything
  else (ac-codes, ordinals, `exclude`, invariants, date-time patterns) stops
  the build with an error naming the archetype and line; nothing is guessed.
- RM attribute existences not stated in the ADL come from a fixed table of
  the attributes these archetypes constrain (the values the Ocean generator
  writes in the CKM IPS template); an attribute outside it stops the build.
- A multiple attribute without a stated cardinality gets `0..*` unordered.
- Only English term definitions; no term bindings, annotations or other
  languages. Slots that are not filled stay as `ARCHETYPE_SLOT`.
- A use_node copy keeps the slots of the node it copies unfilled.
- Adding an archetype or a slot is a change to `CONTENT` in the script and a
  regeneration, under review.

## Consequences
- `strata templates upload` uploads it with the IPS draft; nothing in the
  command changed. The builder registry has an entry for it.
- Cohort recipes and the variant results (#125) can move to this template;
  that is follow-up work. The IPS draft stays in the set until the owner
  decides to drop it (ADR-0024).
- The template is an adaptation of archetypes that state CC BY-SA 4.0 and is
  distributed in `third_party/ckm/` under CC BY-SA 4.0
  (`third_party/ckm/ATTRIBUTION.md`, `NOTICE`).

## Rejected
- Archetype Designer export: not reproducible from the repository and not
  available to the build.
- Archie (Java, Apache-2.0) to flatten the archetypes: a JVM build step for
  one file; the reader needed here is small.
- Removing unused elements to make the template smaller: the issue asks for
  no constraint beyond slots, names and occurrences.
