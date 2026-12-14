"""The question generator (issue 47), no services.

Criteria:

1. At least 100 evaluation questions across at least eight question types,
   a 30-question subset for clinician rating, and a disjoint development set.
2. Each question's relevant set is derived from the generator's ground truth
   (the facts the cohort plan put in the record), never from a retrieval run;
   filler entries are never relevant.
3. No patient appears in both the development and the evaluation set.
4. The question templates were written before, and are not edited after, the
   first evaluation run (checked against the commit order).

The cohort here is a hand-written set of generator facts shaped like the
plan of ``ehr_strata.data.cohort``; the real ci50 plan is checked in
``tests/integration/test_questions_ci50.py``. All content is synthetic.
"""

from __future__ import annotations

import ast
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ehr_strata.contracts.eval import CohortRef, check_disjoint_splits
from ehr_strata.eval.questions import (
    DEFAULT_TEMPLATES,
    ROLES,
    Fact,
    PatientFacts,
    assign_splits,
    generate,
    load_templates,
    roles_of,
)

COHORT = CohortRef(recipe="unit", seed=47, size=60)
AS_OF = datetime(2026, 12, 1, 12, tzinfo=UTC)
WEIGHT = "openEHR-EHR-OBSERVATION.body_weight.v2"
PROBLEM = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
ALLERGY = "openEHR-EHR-EVALUATION.adverse_reaction_risk.v1"
ABSENCE = "openEHR-EHR-EVALUATION.absence.v2"


def _path(section: str, archetype: str) -> str:
    return f"/content[openEHR-EHR-SECTION.adhoc.v1,'{section}']/items[{archetype}]"


def _patient(n: int, unit: str, *, allergy: bool, relatives: tuple[str, ...] = ()) -> PatientFacts:
    pid = f"{unit}-p{n}" if unit.startswith("family") else unit
    past, recent = f"{pid}-past", f"{pid}-recent"
    t_past, t_recent = AS_OF - timedelta(days=200 + n), AS_OF - timedelta(days=3)
    facts = [
        Fact(past, _path("Medication Summary", ABSENCE), ABSENCE, "filler", "past", t_past),
        Fact(
            past,
            _path("Allergies & Intolerances", ALLERGY),
            ALLERGY,
            "allergy" if allergy else "filler",
            "past",
            t_past,
            text="SYNTHETIC peanut" if allergy else "SYNTHETIC no allergy recorded",
        ),
        Fact(
            past,
            _path("Problem List", PROBLEM),
            PROBLEM,
            "problem",
            "past",
            t_past,
            text="SYNTHETIC asthma",
        ),
        Fact(
            past,
            _path("Past History of Illnesses", PROBLEM),
            PROBLEM,
            "problem",
            "past",
            t_past,
            text="SYNTHETIC tonsillitis",
        ),
        Fact(
            past,
            _path("Vital Signs", WEIGHT),
            WEIGHT,
            "weight",
            "past",
            t_past,
            magnitude=70.0 + n,
            units="kg",
        ),
        Fact(recent, _path("Medication Summary", ABSENCE), ABSENCE, "filler", "recent", t_recent),
        Fact(
            recent,
            _path("Allergies & Intolerances", ALLERGY),
            ALLERGY,
            "filler",
            "recent",
            t_recent,
            text="SYNTHETIC no allergy recorded",
        ),
        Fact(
            recent,
            _path("Problem List", PROBLEM),
            PROBLEM,
            "problem",
            "recent",
            t_recent,
            text="SYNTHETIC cellulitis of leg",
        ),
        Fact(
            recent,
            _path("Vital Signs", WEIGHT),
            WEIGHT,
            "weight",
            "recent",
            t_recent,
            magnitude=68.5 + n,
            units="kg",
        ),
    ]
    sections = ("Problem List", "Past History of Illnesses")
    for section, relationship in zip(sections, relatives, strict=False):
        facts.append(
            Fact(
                f"{pid}-family-history-1",
                _path(section, PROBLEM),
                PROBLEM,
                "family_history",
                "family_history",
                AS_OF - timedelta(days=60),
                text="SYNTHETIC family history: a condition",
                relationship=relationship,
            )
        )
    return PatientFacts(patient_id=pid, unit=unit, facts=tuple(facts))


def _cohort() -> tuple[PatientFacts, ...]:
    patients: list[PatientFacts] = []
    for f in range(8):
        unit = f"family-{f}"
        patients.append(_patient(0, unit, allergy=True, relatives=("mother", "brother")))
        patients.extend(_patient(n, unit, allergy=n % 2 == 0) for n in (1, 2))
    patients.extend(_patient(n, f"patient-{n:04d}", allergy=n % 3 > 0) for n in range(36))
    return tuple(patients)


@pytest.fixture(scope="module")
def generated():  # type: ignore[no-untyped-def]
    return generate(COHORT, AS_OF, _cohort(), load_templates())


# 1. Sizes ---------------------------------------------------------------------


def test_at_least_100_evaluation_questions_over_eight_types(generated) -> None:  # type: ignore[no-untyped-def]
    evaluation = generated.evaluation.questions
    assert generated.evaluation.split == "evaluation"
    assert len(evaluation.questions) >= 100
    assert len({q.question_type for q in evaluation.questions}) >= 8
    assert len(load_templates().types) >= 8


def test_a_30_question_rating_subset_of_the_evaluation_split(generated) -> None:  # type: ignore[no-untyped-def]
    rated = [q for q in generated.evaluation.questions.questions if q.for_rating]
    assert len(rated) == 30
    assert len({q.question_type for q in rated}) >= 8
    assert not any(q.for_rating for q in generated.development.questions.questions)


def test_a_development_set_exists(generated) -> None:  # type: ignore[no-untyped-def]
    development = generated.development.questions
    assert development.split == "development"
    assert len(development.questions) >= 8
    assert len({q.question_type for q in development.questions}) >= 8


def test_every_question_names_its_patient_and_as_of(generated) -> None:  # type: ignore[no-untyped-def]
    ids = {p.patient_id for p in _cohort()}
    for split in (generated.development, generated.evaluation):
        assert split.questions.cohort == COHORT
        assert split.truth.question_set_sha256 == split.questions.content_sha256
        for q in split.questions.questions:
            assert q.patient_generator_id in ids
            assert q.as_of == AS_OF


def test_generating_twice_gives_the_same_files(generated) -> None:  # type: ignore[no-untyped-def]
    again = generate(COHORT, AS_OF, _cohort(), load_templates())
    assert (
        again.evaluation.questions.content_sha256 == generated.evaluation.questions.content_sha256
    )
    assert again.evaluation.truth.content_sha256 == generated.evaluation.truth.content_sha256
    assert again.development.truth.content_sha256 == generated.development.truth.content_sha256


# 2. Relevance from the generator ----------------------------------------------


def test_every_judgement_is_a_generated_non_filler_entry_of_the_patient(generated) -> None:  # type: ignore[no-untyped-def]
    facts = {p.patient_id: p for p in _cohort()}
    for split in (generated.development, generated.evaluation):
        questions = {q.question_id: q for q in split.questions.questions}
        judged = {j.question_id for j in split.truth.judgements}
        assert judged == set(questions), "every question has a relevant entry"
        for j in split.truth.judgements:
            patient = facts[questions[j.question_id].patient_generator_id]
            matches = [
                f
                for f in patient.facts
                if f.composition_id == j.generator_id and f.entry_path == j.entry_path
            ]
            assert len(matches) == 1
            assert matches[0].kind != "filler"


def test_relevant_sets_follow_the_template_roles(generated) -> None:  # type: ignore[no-untyped-def]
    templates = {t.id: t for t in load_templates().types}
    facts = {p.patient_id: p for p in _cohort()}
    for split in (generated.development, generated.evaluation):
        for q in split.questions.questions:
            roles = roles_of(facts[q.patient_generator_id], q)
            expected = {
                (f.composition_id, f.entry_path): r.grade
                for r in templates[q.question_type].relevant
                for f in roles.get(r.role, ())
            }
            got = {
                (j.generator_id, j.entry_path): j.grade
                for j in split.truth.judgements
                if j.question_id == q.question_id
            }
            assert got == expected


def test_template_roles_are_known_and_no_question_asks_for_a_judgement() -> None:
    for t in load_templates().types:
        assert t.relevant
        for r in t.relevant:
            assert r.role in ROLES
        lowered = t.text.lower()
        for word in ("diagnos", "treat", "recommend", "should", "prescri", "likely"):
            assert word not in lowered, t.id


def test_the_weight_threshold_is_compared_as_a_number(generated) -> None:  # type: ignore[no-untyped-def]
    facts = {p.patient_id: p for p in _cohort()}
    seen = 0
    for split in (generated.development, generated.evaluation):
        for q in split.questions.questions:
            if q.question_type != "weight_above":
                continue
            seen += 1
            (flt,) = q.filters
            assert flt.quantity is not None and flt.quantity.operator == ">"
            threshold = flt.quantity.magnitude
            assert f"{threshold:g} kg" in q.text
            weights = [f for f in facts[q.patient_generator_id].facts if f.kind == "weight"]
            above = {
                (f.composition_id, f.entry_path)
                for f in weights
                if f.magnitude is not None and f.magnitude > threshold
            }
            judged = {
                (j.generator_id, j.entry_path)
                for j in split.truth.judgements
                if j.question_id == q.question_id
            }
            assert judged == above
            assert 0 < len(above) < len(weights)
    assert seen


def test_the_generator_reads_no_run_and_no_index() -> None:
    source = Path("src/ehr_strata/eval/questions.py").read_text(encoding="utf-8")
    imported = {
        node.module or ""
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    for forbidden in ("ehr_strata.retrieval", "ehr_strata.index", "ehr_strata.eval.metrics"):
        assert not any(m.startswith(forbidden) for m in imported), forbidden
    assert "RunFile" not in source and "RatingRow" not in source


# 3. Disjoint splits -------------------------------------------------------------


def test_no_patient_is_in_both_splits(generated) -> None:  # type: ignore[no-untyped-def]
    check_disjoint_splits(generated.development.questions, generated.evaluation.questions)
    dev = {q.patient_generator_id for q in generated.development.questions.questions}
    ev = {q.patient_generator_id for q in generated.evaluation.questions.questions}
    assert dev and ev and not dev & ev


def test_a_family_stays_in_one_split_and_the_split_ignores_content() -> None:
    patients = _cohort()
    splits = assign_splits(COHORT, [p.unit for p in patients], 0.3)
    assert set(splits.values()) == {"development", "evaluation"}
    for p in patients:
        assert splits[p.unit] in ("development", "evaluation")
    # Only the cohort and the unit IDs decide: the same IDs in another order
    # give the same split.
    again = assign_splits(COHORT, sorted({p.unit for p in patients}, reverse=True), 0.3)
    assert again == splits
    families = [u for u in splits if u.startswith("family")]
    assert {splits[u] for u in families} == {"development", "evaluation"}


# 4. Templates before the first evaluation run ---------------------------------


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def test_templates_are_not_edited_after_the_first_evaluation_run() -> None:
    template_path = DEFAULT_TEMPLATES.as_posix()
    assert Path(template_path).is_file()
    runs = _git("log", "--diff-filter=A", "--format=%H", "--", "eval/runs/final")
    if not runs:
        # No evaluation run is committed yet; the templates may still change.
        return
    assert _git("rev-parse", "--is-shallow-repository") == "false", (
        "checking the commit order needs the full history (fetch-depth: 0)"
    )
    first_run = runs.splitlines()[-1]
    edits = _git("log", "--format=%H", f"{first_run}..HEAD", "--", template_path)
    assert not edits, f"question templates edited after the first evaluation run: {edits}"
    # And they existed when that run was committed.
    _git("cat-file", "-e", f"{first_run}:{template_path}")
