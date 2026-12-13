# X2: tier_model.md with a worked patient

- **GitHub issue:** #56
- **Epic:** 10. Presentation pack
- **Size:** M
- **Type:** implementation
- **Depends on:** #19 (T5), #31 (L5)
- **Parallel group:** 8

## Goal
The rules, the archetypes and paths each rule reads, and one fixture patient worked through.

## Acceptance criteria
- [ ] The rules table is generated from `rules/tier_model.yaml`.
- [ ] The worked patient's tiers and edges are produced by running the system, not written by hand.

## Files owned
- `docs/presentation/tier_model.md`
- `scripts/gen_tier_model_doc.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
