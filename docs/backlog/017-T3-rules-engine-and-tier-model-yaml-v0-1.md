# T3: Rules engine and tier_model.yaml v0.1

- **GitHub issue:** #17
- **Epic:** 3. Tier model
- **Size:** M
- **Type:** implementation
- **Depends on:** #7 (T1)
- **Parallel group:** 3

## Goal
A pure rules engine and the first rule file.

## Acceptance criteria
- [ ] Each rule in `rules/tier_model.yaml` has at least one test in which it fires and one in which it does not.
- [ ] Membership is a set: an entry with course label Acute-on-chronic is in tiers {0, 1}.
- [ ] An unknown archetype is Tier 0 if within the recent window, otherwise unassigned, and never dropped.
- [ ] `assign` reads no clock and no global state (property test: same inputs, same output; changing only `as_of` can change only recency-dependent rules).
- [ ] Changing a rule needs no code change (a test loads an alternative rule file).

## Files owned
- `src/ehr_strata/tiers/engine.py`
- `rules/tier_model.yaml`
- `tests/unit/tiers/test_rules.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
