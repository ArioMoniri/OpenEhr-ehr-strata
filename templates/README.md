# Templates

The operational templates (OPT 1.4) that ehr-strata uploads to EHRbase are
not in this directory. CKM-derived files may live only in `third_party/ckm/`
(CC BY-SA 4.0), so the templates are in **`third_party/ckm/templates/`**, with
their licence in `third_party/ckm/LICENSE` and their sources, checksums and
archetype revisions in `third_party/ckm/ATTRIBUTION.md`.

| File | Template ID | Root | Source |
|---|---|---|---|
| `ips_problem_list.opt` | `IPS Problem List` | `SECTION` (`openEHR-EHR-SECTION.adhoc.v1`) | CKM `1013.26.1363` |
| `ips_allergies_and_intolerances.opt` | `IPS Allergies and Intolerances` | `SECTION` (`openEHR-EHR-SECTION.adhoc.v1`) | CKM `1013.26.1365` |
| `international_patient_summary.opt` | `International Patient Summary` | `COMPOSITION` (`openEHR-EHR-COMPOSITION.health_summary.v1`) | CKM `1013.26.376` (2020 draft) |

`international_patient_summary.opt` is the 2020 IPS draft, chosen by the owner
on 2026-12-14 although 11 of its 40 archetypes are superseded or withdrawn in
the CKM mirror (ADR-0024; the list is in `third_party/ckm/ATTRIBUTION.md`). It
is the composition template until one on current archetypes replaces it.

The further composition templates the three tiers need (encounter, problem list,
medication list, family history, genomic result, patient summary) are
specified in `docs/templates/TEMPLATE_SPEC.md` and are still to be built in
Archetype Designer and exported as OPT 1.4 (ADR-0005).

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
uploaded: IPS Allergies and Intolerances (ips_allergies_and_intolerances.opt)
already present: IPS Problem List (ips_problem_list.opt)
2 templates: 1 uploaded, 1 already present, 0 conflicts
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

## What EHRbase 2.40.0 does with the two SECTION templates

Checked against the running server on 2026-12-13 and pinned by
`tests/integration/test_templates.py`:

- Upload: 201, the template ID in `ETag`; listed with `archetype_id`
  `openEHR-EHR-SECTION.adhoc.v1`; the web template has `rmType` `SECTION`.
- `GET …/definition/template/adl1.4/IPS%20Problem%20List/example`: **500**.
  A FLAT commit with `templateId=IPS Problem List` (tried with the `ctx/`
  language, territory and composer only): **500**.
- **No composition with clinical content can be committed against them.** A
  canonical COMPOSITION naming the template, with a problem/diagnosis entry
  in `content`, directly or inside the SECTION, is refused with 422
  ("… not in template").
- One oddity: an *empty* COMPOSITION whose `archetype_node_id` is the SECTION
  archetype is stored (201). That is not valid openEHR (a COMPOSITION's
  archetype must be a COMPOSITION archetype), holds nothing, and is no way to
  use the templates.

So these two templates are verified CKM content to build on, not templates
the data builders can write against.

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
