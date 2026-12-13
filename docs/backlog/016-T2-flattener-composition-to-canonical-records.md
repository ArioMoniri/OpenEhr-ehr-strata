# T2: Flattener: composition to canonical records

- **GitHub issue:** #16
- **Epic:** 3. Tier model
- **Size:** L
- **Type:** implementation
- **Depends on:** #7 (T1), #4 (F4)
- **Parallel group:** 4

## Goal
Walk a canonical JSON composition generically and emit one canonical record per ENTRY.

## Acceptance criteria
- [ ] Every ENTRY of every fixture composition becomes exactly one record; SECTION nesting does not change the count.
- [ ] DV_QUANTITY becomes a `Quantity` with magnitude and units; DV_CODED_TEXT becomes a `Coded` with terminology and code; DV_TEXT becomes a text item; each keeps its path.
- [ ] `entry_path` resolves: an AQL query using the composition UID and the path returns the same entry (integration test).
- [ ] An entry of an archetype the code has never seen is still flattened.
- [ ] `record_id` is stable across versions of the same composition.

## Files owned
- `src/ehr_strata/canonical/`
- `tests/unit/canonical/`
- `tests/integration/test_flatten_roundtrip.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
