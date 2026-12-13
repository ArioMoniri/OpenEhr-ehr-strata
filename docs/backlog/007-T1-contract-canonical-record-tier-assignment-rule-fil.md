# T1: Contract: canonical record, tier assignment, rule file schema

- **GitHub issue:** #7
- **Epic:** 3. Tier model
- **Size:** S
- **Type:** contract (merges before the implementation issues of its epic)
- **Depends on:** #1 (F1)
- **Parallel group:** 2

## Goal
The typed models of SPEC section 7 for records and tier assignment, and a JSON Schema for the rule file.

## Acceptance criteria
- [ ] Contract tests pin the field names and types of `Provenance`, `Coded`, `Quantity`, `CanonicalRecord`, `TierAssignment`.
- [ ] `Provenance` cannot be constructed without `composition_uid` and `entry_path`.
- [ ] A rule file with an unknown key or a rule without an `id` fails schema validation.
- [ ] Models round-trip through JSON without loss.

## Files owned
- `src/ehr_strata/contracts/records.py`
- `src/ehr_strata/contracts/tiers.py`
- `rules/tier_model.schema.json`
- `tests/contract/test_records_contract.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
