# X3: openehr_usage.md

- **GitHub issue:** #57
- **Epic:** 10. Presentation pack
- **Size:** S
- **Type:** implementation
- **Depends on:** #42 (A2)
- **Parallel group:** 10

## Goal
Every openEHR feature used (REST endpoints, AQL constructs, RM classes, archetypes, templates) with where in the code.

## Acceptance criteria
- [ ] The file is generated from markers in the code and from the template set; a test fails if an endpoint used by the client is missing from it.
- [ ] Each entry links to the file and line.

## Files owned
- `docs/presentation/openehr_usage.md`
- `scripts/gen_openehr_usage.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
