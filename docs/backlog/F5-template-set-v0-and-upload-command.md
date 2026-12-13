# F5: Template set v0 and upload command

- **Epic:** 1. Foundations
- **Size:** M
- **Type:** implementation
- **Depends on:** F4
- **Parallel group:** 4

## Goal
The operational templates the three tiers need are in the repository under their own licence and can be uploaded with one command.

## Acceptance criteria
- [ ] `strata templates upload` uploads every OPT in `third_party/ckm/templates/` and is idempotent.
- [ ] `third_party/ckm/` has its own LICENSE (CC BY-SA 4.0) and an attribution file listing each archetype with the CKM-mirror commit it came from.
- [ ] A test parses each OPT and asserts that every archetype ID it uses exists in the pinned CKM mirror with the recorded revision.
- [ ] `docs/templates/TEMPLATE_SPEC.md` specifies the templates still to be exported from Archetype Designer (encounter, problem list, medication list, family history, genomic result) precisely enough to build them.

## Files owned
- `third_party/ckm/`
- `templates/README.md`
- `docs/templates/TEMPLATE_SPEC.md`
- `src/ehr_strata/data/templates.py`
- `tests/integration/test_templates.py`

## Note
Partly blocked on the fellow exporting OPT 1.4 files from Archetype Designer (ADR-0005). Starts with the published IPS templates.

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
