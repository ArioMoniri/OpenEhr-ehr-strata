# T1b: Contract extension: contained_archetypes, contains_archetype predicate, top-level known_archetypes

- **GitHub issue:** #69
- **Epic:** 3. Tier model
- **Size:** M
- **Type:** contract
- **Depends on:** #17 (T3)
- **Parallel group:** follow-up to the review of #65; before #16 (T2)

## Goal
Replace the `contains:<archetype>` qualifier convention with a typed contract, before the flattener (#16) is written.

## Acceptance criteria
- [ ] `CanonicalRecord.contained_archetypes: tuple[str, ...]` (SPEC section 7, ADR-0015 amendment).
- [ ] Rule predicate `contains_archetype` in both schema copies; `T2-GENOMIC-VARIANT` and the hereditary exclusion use it.
- [ ] Top-level `known_archetypes` key in the rule file; `unknown_archetype` and the composition rules read the same list.
- [ ] A hereditary entry can never fall through to Tier 0 or Tier 1 (property test), including other versions of the family history archetype.

## Files owned
- `src/ehr_strata/contracts/records.py`
- `src/ehr_strata/contracts/tier_model.schema.json`, `rules/tier_model.schema.json`
- `src/ehr_strata/tiers/engine.py`
- `src/ehr_strata/tiers/tier_model.yaml`, `rules/tier_model.yaml`
- `tests/contract/`, `tests/unit/tiers/`
- `docs/SPEC.md` sections 6 and 7, `docs/adr/0015-record-and-rule-contracts.md`, `docs/adr/0016-rule-predicate-semantics.md` (dated amendments)

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
