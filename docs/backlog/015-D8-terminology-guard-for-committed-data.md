# D8: Terminology guard for committed data

- **GitHub issue:** #15
- **Epic:** 2. Data
- **Size:** S
- **Type:** implementation
- **Depends on:** #1 (F1)
- **Parallel group:** 2

## Goal
CI fails if committed fixtures or docs contain codes outside the allowed sets of ADR-0011.

## Acceptance criteria
- [ ] A fixture containing a SNOMED CT code not on the allow-list fails the check.
- [ ] LOINC and SNOMED attribution notices are present in `NOTICE` when such codes are present.
- [ ] The check runs in CI.

## Files owned
- `scripts/check_terminology.py`
- `config/terminology_allowlist/`
- `tests/unit/test_terminology_guard.py`

## Note
ADR-0011 accepted 2026-12-13. Needs the IPS Terminology subset, which requires a registered download.

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
