# E3: Question generator

- **GitHub issue:** #47
- **Epic:** 8. Evaluation
- **Size:** M
- **Type:** implementation
- **Depends on:** #45 (E1), #14 (D7)
- **Parallel group:** 8

## Goal
Generate ward-style questions whose relevant items are known from how the patient was generated.

## Acceptance criteria
- [ ] At least 100 evaluation questions across at least eight question types, plus a 30-question subset for clinician rating, plus a disjoint development set.
- [ ] Each question's relevant set is derived from the generator's ground truth, never from a retrieval run.
- [ ] No patient appears in both the development and the evaluation set (tested).
- [ ] Question templates were written before, and are not edited after, the first evaluation run (enforced by commit order).

## Files owned
- `src/ehr_strata/eval/questions.py`
- `eval/question_templates.yaml`
- `tests/unit/eval/test_questions.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
