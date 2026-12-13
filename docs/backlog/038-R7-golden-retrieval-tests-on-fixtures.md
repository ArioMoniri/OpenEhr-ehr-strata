# R7: Golden retrieval tests on fixtures

- **GitHub issue:** #38
- **Epic:** 6. Retrieval
- **Size:** M
- **Type:** implementation
- **Depends on:** #35 (R4), #36 (R5), #37 (R6)
- **Parallel group:** 9

## Goal
Development questions on the fixture patients with expected top results for each mode.

## Acceptance criteria
- [ ] Each fixture patient has at least two development questions with expected record IDs.
- [ ] The tiered mode returns the expected items in the expected tiers for each question.
- [ ] These questions are marked as development data and are excluded from the evaluation set by an automated check.

## Files owned
- `fixtures/dev_questions.yaml`
- `tests/golden/test_retrieval.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
