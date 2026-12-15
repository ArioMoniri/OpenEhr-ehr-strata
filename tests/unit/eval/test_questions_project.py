"""The question generator on project-template facts (issue 138), no services.

Criteria:

1. Facts of the project template (ADR-0026) are read from the plan: the
   chronic and genomic compositions, medication summaries and orders, variant
   results, the course label, the order's duration, the resolution and the
   MONDO code of a problem or a family history entry.
2. New question types cover chronic problems, current medications (the
   medication summary), long-term medications (indefinite orders), family
   history of a condition, genetic variant results and resolved problems, and
   their relevant sets are exactly the generator's facts.
3. The new types are appended after the version 1 types, so a cohort on the
   IPS draft template (ci50) gets the same question set as before.

The facts are hand-written in the shape the cohort plan of
``ehr_strata.data.cohort.plan_project_cohort`` gives; the real ci50-v2 plan
is checked in ``tests/integration/test_questions_ci50_v2.py``. All content is
synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

import ehr_strata.eval.questions as questions_module
from ehr_strata.contracts.eval import CohortRef, ManifestEntry
from ehr_strata.data.loader import CohortPlan, LoadManifest, PlannedComposition, PlannedPatient
from ehr_strata.eval.questions import (
    Fact,
    PatientFacts,
    facts_from_plan,
    generate,
    load_templates,
)

COHORT = CohortRef(recipe="unit-v2", seed=138, size=60)
AS_OF = datetime(2026, 12, 1, 12, tzinfo=UTC)
PROBLEM = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
ALLERGY = "openEHR-EHR-EVALUATION.adverse_reaction_risk.v2"
SUMMARY = "openEHR-EHR-EVALUATION.medication_summary.v1"
ORDER = "openEHR-EHR-INSTRUCTION.medication_order.v3"
WEIGHT = "openEHR-EHR-OBSERVATION.body_weight.v2"
LAB = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
HISTORY = "openEHR-EHR-EVALUATION.family_history.v2"
CONDITION = "MONDO:0000001"
CONDITION_LABEL = "SYNTHETIC unit condition"

NEW_TYPES = (
    "chronic_problems",
    "resolved_problems",
    "current_medications",
    "long_term_medications",
    "family_history_condition",
    "variant_results",
)
V1_TYPES = (
    "current_problems",
    "problem_list",
    "past_history",
    "allergies",
    "latest_weight",
    "weight_history",
    "weight_above",
    "recent_summary",
    "family_history",
    "relative_history",
)


def _p(archetype: str) -> str:
    return f"/content[{archetype}]"


def _patient(n: int, unit: str, *, carrier: bool, proband: bool) -> PatientFacts:
    pid = f"{unit}-p{n}" if unit.startswith("family") else unit
    chronic, past, recent = f"{pid}-chronic", f"{pid}-past", f"{pid}-recent"
    t_chronic = AS_OF - timedelta(days=100 + n)
    t_past = AS_OF - timedelta(days=500 + n)
    t_recent = AS_OF - timedelta(days=3)
    facts = [
        Fact(
            chronic,
            _p(PROBLEM),
            PROBLEM,
            "problem",
            "chronic",
            t_chronic,
            text="SYNTHETIC asthma",
            course="Chronic",
        ),
        Fact(
            chronic,
            _p(SUMMARY),
            SUMMARY,
            "medication_summary",
            "chronic",
            t_chronic,
            text="SYNTHETIC salbutamol inhaler",
        ),
        Fact(
            chronic,
            _p(ORDER),
            ORDER,
            "medication_order",
            "chronic",
            t_chronic,
            text="SYNTHETIC salbutamol inhaler",
            duration="Indefinite",
        ),
        Fact(
            chronic,
            _p(WEIGHT),
            WEIGHT,
            "weight",
            "chronic",
            t_chronic,
            magnitude=70.0 + n,
            units="kg",
        ),
        Fact(
            past,
            _p(PROBLEM),
            PROBLEM,
            "problem",
            "past",
            t_past,
            text="SYNTHETIC kidney stone",
            course="Acute",
            resolved=True,
        ),
        Fact(
            recent,
            _p(PROBLEM),
            PROBLEM,
            "problem",
            "recent",
            t_recent,
            text="SYNTHETIC cellulitis of leg",
            course="Acute",
        ),
        Fact(
            recent, _p(WEIGHT), WEIGHT, "weight", "recent", t_recent, magnitude=68.0 + n, units="kg"
        ),
    ]
    if n % 2 == 0:
        facts.append(
            Fact(
                chronic,
                _p(ALLERGY),
                ALLERGY,
                "allergy",
                "chronic",
                t_chronic,
                text="SYNTHETIC peanut",
            )
        )
    if carrier:
        genomic = f"{pid}-genomic"
        facts.append(
            Fact(
                genomic,
                _p(LAB),
                LAB,
                "variant_result",
                "genomic",
                t_chronic,
                text="SYNTHETIC GENE1 sequencing",
            )
        )
        facts.append(
            Fact(
                genomic,
                _p(PROBLEM),
                PROBLEM,
                "problem",
                "genomic",
                t_chronic,
                course="Chronic",
                code=CONDITION,
                condition=CONDITION_LABEL,
            )
        )
    if proband:
        for k, relationship in enumerate(("biological mother", "brother"), start=1):
            facts.append(
                Fact(
                    f"{pid}-family-history-{k}",
                    _p(HISTORY),
                    HISTORY,
                    "family_history",
                    "family_history",
                    AS_OF - timedelta(days=60),
                    relationship=relationship,
                    code=CONDITION,
                    condition=f"SYNTHETIC family history: {CONDITION_LABEL} ({CONDITION})",
                )
            )
    return PatientFacts(patient_id=pid, unit=unit, facts=tuple(facts))


def _cohort() -> tuple[PatientFacts, ...]:
    patients: list[PatientFacts] = []
    for f in range(8):
        unit = f"family-{f}"
        patients.append(_patient(0, unit, carrier=True, proband=True))
        patients.extend(_patient(n, unit, carrier=n == 1, proband=False) for n in (1, 2))
    patients.extend(
        _patient(n, f"patient-{n:04d}", carrier=False, proband=False) for n in range(36)
    )
    return tuple(patients)


def _all_drawn():  # type: ignore[no-untyped-def]
    base = load_templates()
    return base.model_copy(
        update={
            "selection": base.selection.model_copy(
                update={"evaluation_per_type": 1000, "development_per_type": 1000}
            )
        }
    )


def _judged(files, question_id: str) -> dict[tuple[str, str], int]:  # type: ignore[no-untyped-def]
    return {
        (j.generator_id, j.entry_path): j.grade
        for j in files.truth.judgements
        if j.question_id == question_id
    }


# 3. Template order -------------------------------------------------------------


def test_the_new_types_follow_the_version_1_types() -> None:
    templates = load_templates()
    ids = tuple(t.id for t in templates.types)
    assert ids[: len(V1_TYPES)] == V1_TYPES
    assert set(NEW_TYPES) <= set(ids[len(V1_TYPES) :])
    assert templates.version == "2"


# 2. Relevant sets ---------------------------------------------------------------


@pytest.fixture(scope="module")
def found():  # type: ignore[no-untyped-def]
    generated = generate(COHORT, AS_OF, _cohort(), _all_drawn())
    out: dict[str, tuple[object, dict[tuple[str, str], int]]] = {}
    for files in (generated.development, generated.evaluation):
        for q in files.questions.questions:
            out[q.question_id] = (q, _judged(files, q.question_id))
    return out


def test_every_new_type_has_questions(found) -> None:  # type: ignore[no-untyped-def]
    types = {q.question_type for q, _ in found.values()}
    assert set(NEW_TYPES) <= types


def test_project_relevant_sets_are_the_hand_written_ones(found) -> None:  # type: ignore[no-untyped-def]
    pid = "family-3-p0"
    c, g = f"{pid}-chronic", f"{pid}-genomic"
    expected = {
        f"chronic_problems.{pid}": {(c, _p(PROBLEM)): 3, (g, _p(PROBLEM)): 3},
        f"resolved_problems.{pid}": {(f"{pid}-past", _p(PROBLEM)): 3},
        f"current_medications.{pid}": {(c, _p(SUMMARY)): 3, (c, _p(ORDER)): 2},
        f"long_term_medications.{pid}": {(c, _p(ORDER)): 3},
        f"variant_results.{pid}": {(g, _p(LAB)): 3},
        f"family_history_condition.{pid}.c1": {
            (f"{pid}-family-history-1", _p(HISTORY)): 3,
            (f"{pid}-family-history-2", _p(HISTORY)): 3,
        },
    }
    for question_id, judged in expected.items():
        assert question_id in found, question_id
        assert found[question_id][1] == judged, question_id
    question = found[f"family_history_condition.{pid}.c1"][0]
    assert CONDITION_LABEL in question.text  # type: ignore[attr-defined]
    assert "SYNTHETIC family history" not in question.text  # type: ignore[attr-defined]


def test_a_patient_without_variant_or_family_history_gets_no_such_question(found) -> None:  # type: ignore[no-untyped-def]
    pid = "patient-0003"
    assert f"chronic_problems.{pid}" in found
    assert f"variant_results.{pid}" not in found
    assert not any(k.startswith(f"family_history_condition.{pid}") for k in found)


def test_the_roles_read_the_condition_back_from_the_question(found) -> None:  # type: ignore[no-untyped-def]
    from ehr_strata.eval.questions import roles_of

    patient = next(p for p in _cohort() if p.patient_id == "family-3-p0")
    question = found["family_history_condition.family-3-p0.c1"][0]
    roles = roles_of(patient, question)  # type: ignore[arg-type]
    assert len(roles["family_history.condition"]) == 2


# 1. Facts from the plan ------------------------------------------------------------


def _coded(terminology: str, code: str, display: str):  # type: ignore[no-untyped-def]
    return SimpleNamespace(terminology=terminology, code=code, display=display)


def _record(uid: str, archetype: str, **kw):  # type: ignore[no-untyped-def]
    base = {
        "provenance": SimpleNamespace(
            entry_path=_p(archetype), archetype_node_id=archetype, composition_uid=uid
        ),
        "text_items": (),
        "entry_time": AS_OF - timedelta(days=5),
        "composition_start": AS_OF - timedelta(days=5),
        "subject_is_relative": False,
        "relationship": None,
        "quantities": (),
        "codes": (),
        "qualifiers": {},
        "contained_archetypes": (),
    }
    base.update(kw)
    return SimpleNamespace(**base)


def test_facts_from_plan_reads_project_template_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    pid = "family-9-child-1"
    cohort = CohortRef(recipe="unit-v2", seed=138, size=1)
    ids = [f"{pid}-chronic", f"{pid}-genomic", f"{pid}-family-history-1"]
    compositions, planned, records = {}, [], {}
    for n, gid in enumerate(ids):
        uid = f"{UUID(int=200 + n)}::unit::1"
        compositions[gid] = ManifestEntry(ehr_id=UUID(int=1), composition_uid=uid)
        planned.append(PlannedComposition(gid, {"marker": gid}, "episode-1"))
    u = {gid: compositions[gid].composition_uid for gid in ids}
    records[ids[0]] = [
        _record(
            u[ids[0]],
            PROBLEM,
            text_items=(("Problem/Diagnosis name", "SYNTHETIC asthma"),),
            codes=(_coded("local", "at0079", "Chronic"),),
            qualifiers={"course_label": "at0079"},
        ),
        _record(u[ids[0]], SUMMARY, text_items=(("Medication name", "SYNTHETIC metformin"),)),
        _record(
            u[ids[0]],
            ORDER,
            text_items=(("Medication item", "SYNTHETIC metformin"),),
            codes=(_coded("local", "at0067", "Indefinite"),),
            qualifiers={"direction_duration": "at0067"},
        ),
    ]
    records[ids[1]] = [
        _record(
            u[ids[1]],
            LAB,
            text_items=(("Variant", "SYNTHETIC variant"),),
            contained_archetypes=(
                "openEHR-EHR-CLUSTER.genomic_variant_result.v1",
                "openEHR-EHR-CLUSTER.laboratory_test_analyte.v1",
            ),
        ),
        _record(
            u[ids[1]],
            PROBLEM,
            codes=(
                _coded("MONDO", CONDITION, CONDITION_LABEL),
                _coded("local", "at0079", "Chronic"),
                _coded("local", "at0027", "Inactive"),
            ),
            qualifiers={"course_label": "at0079", "resolution_date": "2026-01-01"},
        ),
    ]
    records[ids[2]] = [
        _record(
            u[ids[2]],
            HISTORY,
            subject_is_relative=True,
            relationship=SimpleNamespace(display="biological father"),
            codes=(_coded("MONDO", CONDITION, f"SYNTHETIC family history: {CONDITION_LABEL}"),),
        )
    ]
    plan = CohortPlan(cohort=cohort, patients=(PlannedPatient(pid, tuple(planned)),))
    load = LoadManifest(cohort=cohort, patients={pid: UUID(int=1)}, compositions=compositions)

    def fake_flatten(body, **_):  # type: ignore[no-untyped-def]
        return SimpleNamespace(records=records[body["marker"]])

    monkeypatch.setattr(questions_module, "flatten", fake_flatten)
    (patient,) = facts_from_plan(plan, load, {pid: "family-9"}, AS_OF)
    by = {(f.composition_id, f.archetype_id): f for f in patient.facts}
    assert patient.unit == "family-9"
    chronic = by[(ids[0], PROBLEM)]
    assert (chronic.kind, chronic.composition_role, chronic.course) == (
        "problem",
        "chronic",
        "Chronic",
    )
    assert chronic.resolved is False
    assert by[(ids[0], SUMMARY)].kind == "medication_summary"
    order = by[(ids[0], ORDER)]
    assert (order.kind, order.duration, order.text) == (
        "medication_order",
        "Indefinite",
        "SYNTHETIC metformin",
    )
    variant = by[(ids[1], LAB)]
    assert (variant.kind, variant.composition_role) == ("variant_result", "genomic")
    condition = by[(ids[1], PROBLEM)]
    assert (condition.code, condition.condition, condition.resolved) == (
        CONDITION,
        CONDITION_LABEL,
        True,
    )
    history = by[(ids[2], HISTORY)]
    assert (history.kind, history.relationship, history.code) == (
        "family_history",
        "biological father",
        CONDITION,
    )


def test_a_laboratory_result_without_a_variant_has_no_known_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = "patient-0001"
    cohort = CohortRef(recipe="unit-v2", seed=138, size=1)
    gid = f"{pid}-chronic"
    uid = f"{UUID(int=300)}::unit::1"
    plan = CohortPlan(
        cohort=cohort,
        patients=(PlannedPatient(pid, (PlannedComposition(gid, {"marker": gid}, "e"),)),),
    )
    load = LoadManifest(
        cohort=cohort,
        patients={pid: UUID(int=1)},
        compositions={gid: ManifestEntry(ehr_id=UUID(int=1), composition_uid=uid)},
    )
    monkeypatch.setattr(
        questions_module,
        "flatten",
        lambda body, **_: SimpleNamespace(records=[_record(uid, LAB)]),
    )
    with pytest.raises(ValueError, match="no known kind"):
        facts_from_plan(plan, load, {}, AS_OF)


def test_a_condition_question_judges_only_its_own_condition() -> None:
    other, other_label = "MONDO:0000002", "SYNTHETIC other condition"
    base = _patient(0, "family-7", carrier=False, proband=True)
    extra = Fact(
        "family-7-p0-family-history-3",
        _p(HISTORY),
        HISTORY,
        "family_history",
        "family_history",
        AS_OF - timedelta(days=60),
        relationship="biological father",
        code=other,
        condition=f"SYNTHETIC family history: {other_label} ({other})",
    )
    patient = PatientFacts(base.patient_id, base.unit, (*base.facts, extra))
    templates = _all_drawn()
    templates = templates.model_copy(
        update={"selection": templates.selection.model_copy(update={"rating_subset": 0})}
    )
    generated = generate(COHORT, AS_OF, (patient,), templates)
    found: dict[str, tuple[str, dict[tuple[str, str], int]]] = {}
    for files in (generated.development, generated.evaluation):
        for q in files.questions.questions:
            if q.question_type == "family_history_condition":
                found[q.question_id] = (q.text, _judged(files, q.question_id))
    assert len(found) == 2
    by_text = {text: judged for text, judged in found.values()}
    (mine,) = [j for t, j in by_text.items() if CONDITION_LABEL in t]
    (theirs,) = [j for t, j in by_text.items() if other_label in t]
    assert set(mine) == {
        ("family-7-p0-family-history-1", _p(HISTORY)),
        ("family-7-p0-family-history-2", _p(HISTORY)),
    }
    assert set(theirs) == {("family-7-p0-family-history-3", _p(HISTORY))}
