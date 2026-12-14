# E2: Evaluation protocol and rating sheet

- **GitHub issue:** #46
- **Epic:** 8. Evaluation
- **Size:** S
- **Type:** implementation
- **Depends on:** #45 (E1)
- **Parallel group:** 7

## Goal
The protocol, committed before any evaluation run, and the material for the three clinician raters.

## Acceptance criteria
- [ ] The protocol fixes questions, ground-truth derivation, metrics, baselines, ablations, statistics and what counts as tiered retrieval not beating a baseline.
- [ ] It states that tuning uses only the development set and how the split is enforced.
- [ ] The commit containing the protocol predates every commit containing results (checked by the report generator).
- [ ] The rating sheet is blinded to mode.
- [ ] Its threat notes list the accepted residual of #105: entry paths of Tier 0/1 records can reveal that a same-archetype sibling, a Tier 2 one included, exists in the composition, and an ordinal how many such hidden entries precede it (ADR-0021 amendment of 2026-12-14).

## Files owned
- `docs/eval/PROTOCOL.md`
- `docs/eval/rating_sheet_template.csv`
- `docs/eval/RATER_INSTRUCTIONS.md`

## Note
STOP: goes to the supervisor for sign-off and to the raters.

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
