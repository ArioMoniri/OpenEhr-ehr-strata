# Templates

The operational templates (OPT 1.4) that ehr-strata uploads to EHRbase are
not in this directory. CKM-derived files may live only in `third_party/ckm/`
(CC BY-SA 4.0), so the templates are in **`third_party/ckm/templates/`**, with
their licence in `third_party/ckm/LICENSE` and their sources, checksums and
archetype revisions in `third_party/ckm/ATTRIBUTION.md`.

| File | Template ID | Root | Source |
|---|---|---|---|
| `international_patient_summary.opt` | `International Patient Summary` | `COMPOSITION` (`openEHR-EHR-COMPOSITION.health_summary.v1`) | CKM `1013.26.376` (2020 draft) |
| `ehr_strata_project_summary.opt` | `ehr_strata.project_summary.v0` | `COMPOSITION` (`openEHR-EHR-COMPOSITION.health_summary.v1`) | generated from the CKM mirror at `1801d13` by `scripts/build_project_template.py` |

`international_patient_summary.opt` is the 2020 IPS draft, chosen by the owner
on 2026-12-14 although 11 of its 40 archetypes are superseded or withdrawn in
the CKM mirror (ADR-0024; the list is in `third_party/ckm/ATTRIBUTION.md`).

`ehr_strata_project_summary.opt` is generated in code from twelve current
archetypes of the mirror (ADR-0026): problem/diagnosis with the problem
qualifier v2, adverse reaction risk v2, medication summary, medication order
v3 with the therapeutic direction, body weight, family history v2, and a
laboratory test result whose analyte holds a genomic variant result. The
entries are directly in `content`, each `0..*`. To regenerate or check it,
with a clone of the mirror that has the pinned commit:

```bash
uv run python scripts/build_project_template.py --mirror DIR            # write
uv run python scripts/build_project_template.py --mirror DIR --verify   # compare
```

The two SECTION-rooted CKM IPS templates (Problem List; Allergies and
Intolerances) were dropped from the set on 2026-12-14 by owner decision
(#121, ADR-0024): EHRbase 2.40.0 commits no composition with clinical content
against them, while the IPS draft holds the same entries inside its SECTIONs.

The further composition templates of `docs/templates/TEMPLATE_SPEC.md`
(encounter, problem list, medication list, family history, genomic result,
patient summary) are not built; the generated project template holds an entry
of each kind the tier rules read (ADR-0026).

## Uploading

From the repository root, with the stack running (`make up`):

```bash
uv run strata templates upload                    # third_party/ckm/templates, EHRbase on :8080
uv run strata templates upload --ehrbase-url http://127.0.0.1:28205/ehrbase
uv run strata templates upload --directory path/to/opts
```

The URL can also be set with `STRATA_EHRBASE_URL`. One line is printed per
file, then a summary:

```
uploaded: ehr_strata.project_summary.v0 (ehr_strata_project_summary.opt)
uploaded: International Patient Summary (international_patient_summary.opt)
2 templates: 2 uploaded, 0 already present, 0 conflicts
```

The command is idempotent. EHRbase 2.40.0 answers a second upload of the same
template ID with 409 and has no way in the openEHR API to replace or remove a
template. On 409 the command fetches the stored OPT and compares it with the
file after XML canonicalisation (C14N 2.0, whitespace-only text dropped):
EHRbase stores the document re-serialised, without its XML declaration and
comments, so the bytes differ although the template is the same.

- Same template: `already present`, exit status 0.
- A different template under the same ID: `conflict`, nothing is overwritten,
  the other files are still processed, exit status 1.
- No `.opt` file, a file that is not an OPT (nothing is sent then), or a
  server that refuses or cannot be reached: one error line on standard error,
  exit status 1.

## What EHRbase 2.40.0 does with the IPS draft composition template

Checked against the running server on 2026-12-14 and pinned by
`tests/integration/test_templates.py`:

- Upload: 201. The web template is a `COMPOSITION` with 14
  `openEHR-EHR-SECTION.adhoc.v1` children. Three have `min` 1: "Medication
  Summary", "Allergies & Intolerances", "Problem List"; leaving one out is 422
  (`/content[openEHR-EHR-SECTION.adhoc.v1 and name/value='Medication
  Summary']: Attribute has 0 occurrences, but must be 1..1`).
- **Entries inside SECTIONs commit.** The smallest accepted composition holds
  one EVALUATION in each mandatory SECTION (category `event`, 433, fixed by
  the archetype). `GET` returns the entries inside their SECTIONs in the order
  written.
- "Problem List" takes at most one `EVALUATION.problem_diagnosis.v1` (a
  second is 422, `Attribute has 2 occurrences, but must be 0..1`), so this
  template cannot hold repeated same-name entries in one SECTION.
- The Medication Summary's absence statement is fixed to "No information about
  medications"; any other text is 422 (`The value "…" must be "No information
  about medications"`).
- The value paths the web template reports (`aqlPath`), each read back with
  `SELECT c<path>/value`:

  | Section | Path of the ELEMENT value |
  |---|---|
  | Medication Summary | `/content[openEHR-EHR-SECTION.adhoc.v1 and name/value='Medication Summary']/items[openEHR-EHR-EVALUATION.absence.v2]/data[at0001]/items[at0002]/value` |
  | Allergies & Intolerances | `/content[openEHR-EHR-SECTION.adhoc.v1 and name/value='Allergies & Intolerances']/items[openEHR-EHR-EVALUATION.adverse_reaction_risk.v1 and name/value='Allergy Intolerance']/data[at0001]/items[at0002]/value` |
  | Problem List | `/content[openEHR-EHR-SECTION.adhoc.v1 and name/value='Problem List']/items[openEHR-EHR-EVALUATION.problem_diagnosis.v1]/data[at0001]/items[at0002]/value` |

  Only the allergy entry's path has a name predicate; the template names that
  entry "Allergy Intolerance", where the archetype's own concept name is
  "Adverse reaction risk". A builder must take the paths from the web template.
- In the result set, EHRbase echoes such a column path in the short form:
  `c/content[openEHR-EHR-SECTION.adhoc.v1, 'Problem List']/items[…]/…`.
- `FROM EHR e CONTAINS COMPOSITION c CONTAINS SECTION s[openEHR-EHR-SECTION.adhoc.v1]
  CONTAINS ENTRY en WHERE en/archetype_node_id = $archetype` finds the entry
  inside its SECTION, with the archetype ID as a parameter and `s/name/value`
  naming the section.

## What EHRbase 2.40.0 does with the generated project template

Checked against the running server on 2026-12-14 and pinned by
`tests/integration/test_project_template.py`:

- Upload: 201. The web template has the seven entry archetypes under the
  root, each `min` 0, `max` -1; nothing is mandatory.
- A composition holding one entry of any type, or all of them, commits with
  the default validation (category `event`, 433, fixed by the archetype).
- Web template ids of the entries: `problem_diagnosis`,
  `adverse_reaction_risk`, `medication_summary`, `medication_order`,
  `body_weight`, `family_history_summary`, `laboratory_test_result`. The
  direction duration of the therapeutic direction is an ELEMENT of four
  types (`coded_text_value`, `duration_value`, `text_value`,
  `interval<dv_duration>_value`), all at the ELEMENT's `/value`.
- The filled slots are at their archetype paths, for example
  `/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]/data[at0001]/items[openEHR-EHR-CLUSTER.problem_qualifier.v2]`.
