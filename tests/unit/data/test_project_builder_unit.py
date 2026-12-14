"""The project builder's issue 125 additions, against a fictional web template; no services.

The web template here is made up for the test, like ``MINIMAL_WEB_TEMPLATE``
in ``test_builders_unit.py``: its archetype IDs (``*.fictional_*.v0``) and
at-codes are not CKM content. It carries only the template ID and the web
template ``id`` names the builder addresses. What EHRbase accepts on the
real template is checked in ``tests/integration``.

Criteria:

1. ``Term`` and ``Parsable`` are refused on a node of another type, and a
   ``Term`` display text must be marked synthetic.
2. ``build_project_summary`` writes the variant as a DV_PARSABLE element with
   the given value and formalism, a coded problem name, and a family history
   whose subject is ``PARTY_RELATED``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ehr_strata.data.builders import (
    PROJECT_TEMPLATE_ID,
    VARIANT_FORMALISM,
    CompositionDraft,
    FamilyHistory,
    NotSyntheticError,
    Parsable,
    QualifiedProblem,
    Relative,
    TemplateViolation,
    Term,
    VariantResult,
    WebTemplate,
    build_project_summary,
)
from ehr_strata.data.builders.terminology import RELATIONSHIPS

START = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
_SUBJECT = [{"suffix": "id", "type": "TEXT"}, {"suffix": "name", "type": "TEXT"}]
_PROBLEM = "openEHR-EHR-EVALUATION.fictional_problem.v0"
_HISTORY = "openEHR-EHR-EVALUATION.fictional_history.v0"
_LAB = "openEHR-EHR-OBSERVATION.fictional_lab.v0"
_ANALYTE = "openEHR-EHR-CLUSTER.fictional_analyte.v0"
_VARIANT = "openEHR-EHR-CLUSTER.fictional_variant.v0"


def _leaf(
    node_id: str, rm_type: str, at: str | None, path: str, inputs: list[Any]
) -> dict[str, Any]:
    node: dict[str, Any] = {
        "id": node_id,
        "name": node_id,
        "rmType": rm_type,
        "min": 0,
        "max": 1,
        "aqlPath": path,
        "inputs": inputs,
    }
    if at is not None:
        node["nodeId"] = at
    return node


def _box(node_id: str, rm_type: str, at: str, path: str, children: list[Any]) -> dict[str, Any]:
    return {
        "id": node_id,
        "name": node_id,
        "rmType": rm_type,
        "nodeId": at,
        "min": 0,
        "max": -1,
        "aqlPath": path,
        "children": children,
    }


def _subject(path: str) -> dict[str, Any]:
    node = _leaf("subject", "PARTY_PROXY", None, f"{path}/subject", _SUBJECT)
    node["min"] = 1
    node["inContext"] = True
    return node


_COURSE = {
    "suffix": "code",
    "type": "CODED_TEXT",
    "terminology": "local",
    "list": [{"value": "at9001", "label": "Acute"}, {"value": "at9002", "label": "Chronic"}],
}
_STATE = {
    "suffix": "code",
    "type": "CODED_TEXT",
    "terminology": "local",
    "list": [{"value": "at9010", "label": "Heterozygous"}],
}


def _template() -> dict[str, Any]:
    problem = f"/content[{_PROBLEM}]"
    history = f"/content[{_HISTORY}]"
    lab = f"/content[{_LAB}]"
    event = f"{lab}/data[at0001]/events[at0002]"
    analyte = f"{event}/data[at0003]/items[{_ANALYTE}]"
    variant = f"{analyte}/items[{_VARIANT}]"
    text = [{"type": "TEXT"}]
    when = [{"type": "DATETIME"}]
    return {
        "templateId": PROJECT_TEMPLATE_ID,
        "defaultLanguage": "en",
        "languages": ["en"],
        "tree": {
            "id": "summary",
            "name": "Summary",
            "rmType": "COMPOSITION",
            "nodeId": "openEHR-EHR-COMPOSITION.fictional_summary.v0",
            "min": 1,
            "max": 1,
            "children": [
                {
                    "id": "category",
                    "name": "category",
                    "rmType": "DV_CODED_TEXT",
                    "min": 1,
                    "max": 1,
                    "aqlPath": "/category",
                    "inputs": [
                        {
                            "suffix": "code",
                            "type": "CODED_TEXT",
                            "list": [{"value": "433", "label": "event"}],
                            "terminology": "openehr",
                        }
                    ],
                    "inContext": True,
                },
                _box(
                    "problem_diagnosis",
                    "EVALUATION",
                    _PROBLEM,
                    problem,
                    [
                        _leaf(
                            "problem_diagnosis_name",
                            "DV_TEXT",
                            "at0002",
                            f"{problem}/data[at0001]/items[at0002]/value",
                            text,
                        ),
                        _leaf(
                            "date_time_of_onset",
                            "DV_DATE_TIME",
                            "at0077",
                            f"{problem}/data[at0001]/items[at0077]/value",
                            when,
                        ),
                        _box(
                            "problem_diagnosis_qualifier",
                            "CLUSTER",
                            "at0046",
                            f"{problem}/data[at0001]/items[at0046]",
                            [
                                _leaf(
                                    "course_label",
                                    "DV_CODED_TEXT",
                                    "at0077",
                                    f"{problem}/data[at0001]/items[at0046]/items[at0077]/value",
                                    [_COURSE],
                                )
                            ],
                        ),
                        _subject(problem),
                    ],
                ),
                _box(
                    "family_history_summary",
                    "EVALUATION",
                    _HISTORY,
                    history,
                    [
                        _box(
                            "per_problem",
                            "CLUSTER",
                            "at0028",
                            f"{history}/data[at0001]/items[at0028]",
                            [
                                _leaf(
                                    "problem_diagnosis_name",
                                    "DV_TEXT",
                                    "at0029",
                                    f"{history}/data[at0001]/items[at0028]/items[at0029]/value",
                                    text,
                                )
                            ],
                        ),
                        _subject(history),
                    ],
                ),
                _box(
                    "laboratory_test_result",
                    "OBSERVATION",
                    _LAB,
                    lab,
                    [
                        _box(
                            "any_event",
                            "EVENT",
                            "at0002",
                            event,
                            [
                                _leaf(
                                    "test_name",
                                    "DV_TEXT",
                                    "at0005",
                                    f"{event}/data[at0003]/items[at0005]/value",
                                    text,
                                ),
                                _box(
                                    "laboratory_analyte_result",
                                    "CLUSTER",
                                    _ANALYTE,
                                    analyte,
                                    [
                                        _leaf(
                                            "analyte_name",
                                            "DV_TEXT",
                                            "at0024",
                                            f"{analyte}/items[at0024]/value",
                                            text,
                                        ),
                                        _box(
                                            "genomic_variant_result",
                                            "CLUSTER",
                                            _VARIANT,
                                            variant,
                                            [
                                                _leaf(
                                                    "variant",
                                                    "DV_PARSABLE",
                                                    "at0101",
                                                    f"{variant}/items[at0101]/value",
                                                    [{"suffix": "value", "type": "TEXT"}],
                                                ),
                                                _leaf(
                                                    "allelic_state",
                                                    "DV_CODED_TEXT",
                                                    "at0035",
                                                    f"{variant}/items[at0035]/value",
                                                    [_STATE],
                                                ),
                                            ],
                                        ),
                                    ],
                                ),
                                _leaf("time", "DV_DATE_TIME", None, f"{event}/time", when),
                            ],
                        ),
                        _subject(lab),
                    ],
                ),
                {
                    "id": "context",
                    "name": "context",
                    "rmType": "EVENT_CONTEXT",
                    "min": 1,
                    "max": 1,
                    "aqlPath": "/context",
                    "children": [
                        {
                            "id": "start_time",
                            "name": "start_time",
                            "rmType": "DV_DATE_TIME",
                            "min": 1,
                            "max": 1,
                            "aqlPath": "/context/start_time",
                            "inContext": True,
                        },
                        {
                            "id": "setting",
                            "name": "setting",
                            "rmType": "DV_CODED_TEXT",
                            "min": 1,
                            "max": 1,
                            "aqlPath": "/context/setting",
                            "inContext": True,
                        },
                    ],
                },
            ],
        },
    }


TEMPLATE = WebTemplate.from_json(_template())


def _draft() -> CompositionDraft:
    return CompositionDraft(
        TEMPLATE, start_time=START, setting="other care", composer="SYNTHETIC c", territory="GB"
    )


def _walk(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found += _walk(value)
    elif isinstance(node, list):
        for value in node:
            found += _walk(value)
    return found


def _content(composition: dict[str, Any], archetype: str) -> dict[str, Any]:
    return next(c for c in composition["content"] if c["archetype_node_id"] == archetype)


# --- 1. Term and Parsable validation -------------------------------------------


def test_a_term_is_refused_on_a_node_that_is_not_free_text() -> None:
    with pytest.raises(TemplateViolation):
        _draft().set(
            ("problem_diagnosis", "problem_diagnosis_qualifier", "course_label"),
            Term("SYNTHETIC x", "MONDO", "MONDO:0000001"),
        )
    with pytest.raises(TemplateViolation):
        _draft().set(
            ("laboratory_test_result", "any_event", "laboratory_analyte_result",
             "genomic_variant_result", "variant"),
            Term("SYNTHETIC x", "MONDO", "MONDO:0000001"),
        )  # fmt: skip


def test_a_term_text_must_be_marked_synthetic() -> None:
    with pytest.raises(NotSyntheticError):
        _draft().set(
            ("problem_diagnosis", "problem_diagnosis_name"),
            Term("asthma", "MONDO", "MONDO:0000001"),
        )


def test_a_term_needs_a_terminology_and_a_code() -> None:
    for terminology, code in (("", "MONDO:0000001"), ("MONDO", " ")):
        with pytest.raises(TemplateViolation):
            _draft().set(
                ("problem_diagnosis", "problem_diagnosis_name"),
                Term("SYNTHETIC x", terminology, code),
            )


def test_a_parsable_is_refused_on_a_node_of_another_type() -> None:
    with pytest.raises(TemplateViolation):
        _draft().set(
            ("problem_diagnosis", "problem_diagnosis_name"), Parsable("x", VARIANT_FORMALISM)
        )


def test_a_parsable_needs_a_value_and_a_formalism() -> None:
    path = (
        "laboratory_test_result",
        "any_event",
        "laboratory_analyte_result",
        "genomic_variant_result",
        "variant",
    )
    for value, formalism in (("", "text/plain"), ("x", " ")):
        with pytest.raises(TemplateViolation):
            _draft().set(path, Parsable(value, formalism))


# --- 2. What build_project_summary writes ------------------------------------------


def test_the_variant_is_written_verbatim_as_a_parsable_element() -> None:
    name = "NM_000000.0(FICTIONAL):c.1A>G (p.Met1Val)"
    composition = build_project_summary(
        TEMPLATE,
        start_time=START,
        territory="GB",
        variant_result=VariantResult(
            "SYNTHETIC test", "SYNTHETIC analyte", "Heterozygous", START, variant=name
        ),
    )
    lab = _content(composition, _LAB)
    parsables = [n for n in _walk(lab) if n.get("_type") == "DV_PARSABLE"]
    assert parsables == [{"_type": "DV_PARSABLE", "value": name, "formalism": VARIANT_FORMALISM}]
    element = next(n for n in _walk(lab) if n.get("archetype_node_id") == "at0101")
    assert element["_type"] == "ELEMENT"
    assert element["value"]["value"] == name


def test_no_variant_element_without_a_variant() -> None:
    composition = build_project_summary(
        TEMPLATE,
        start_time=START,
        territory="GB",
        variant_result=VariantResult("SYNTHETIC test", "SYNTHETIC analyte", "Heterozygous", START),
    )
    assert not [n for n in _walk(composition) if n.get("_type") == "DV_PARSABLE"]


def test_a_coded_problem_name_is_a_coded_text_with_the_given_code() -> None:
    composition = build_project_summary(
        TEMPLATE,
        start_time=START,
        territory="GB",
        problem=QualifiedProblem(
            "SYNTHETIC condition", code=("MONDO", "MONDO:0000001"), course_label="Chronic"
        ),
    )
    entry = _content(composition, _PROBLEM)
    name = next(n for n in _walk(entry) if n.get("archetype_node_id") == "at0002")
    assert name["value"] == {
        "_type": "DV_CODED_TEXT",
        "value": "SYNTHETIC condition",
        "defining_code": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "MONDO"},
            "code_string": "MONDO:0000001",
        },
    }
    assert entry["subject"] == {"_type": "PARTY_SELF"}


def test_a_family_history_about_a_relative_has_a_party_related_subject() -> None:
    composition = build_project_summary(
        TEMPLATE,
        start_time=START,
        territory="GB",
        family_history=FamilyHistory(
            "SYNTHETIC history",
            code=("MONDO", "MONDO:0000001"),
            about=Relative("biological mother", name="SYNTHETIC mother"),
        ),
    )
    entry = _content(composition, _HISTORY)
    subject = entry["subject"]
    assert subject["_type"] == "PARTY_RELATED"
    assert (
        subject["relationship"]["defining_code"]["code_string"]
        == (RELATIONSHIPS["biological mother"])
    )
    codes = [n for n in _walk(entry) if n.get("_type") == "DV_CODED_TEXT"]
    assert any(c["defining_code"]["code_string"] == "MONDO:0000001" for c in codes)


def test_a_family_history_without_a_relative_is_about_the_patient() -> None:
    composition = build_project_summary(
        TEMPLATE, start_time=START, territory="GB", family_history=FamilyHistory("SYNTHETIC h")
    )
    assert _content(composition, _HISTORY)["subject"] == {"_type": "PARTY_SELF"}
