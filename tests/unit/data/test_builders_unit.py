"""Unit tests for ``ehr_strata.data.builders`` (issue 8).

No server here. The web template below is the one EHRbase 2.40.0 returns for
the EHRbase test template ``minimal_observation.en.v1``
(``third_party/ehrbase/test-templates/minimal_observation.opt``), cut down to
the keys the builders read. ``_with_quantity`` turns a copy of it into a test
double whose one element is a mandatory ``DV_QUANTITY`` in kg, to test unit
and mandatory checks without a CKM-derived template in the test tree. The
builders against the real IPS template and the real EHRbase are tested in
``tests/integration/test_builders.py``.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from ehr_strata.data import builders
from ehr_strata.data.builders import (
    BUILDERS,
    Coded,
    CompositionDraft,
    DateTime,
    NotSyntheticError,
    Quantity,
    Relative,
    TemplateViolation,
    Text,
    WebTemplate,
    builder_for,
)

START = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)

_SUBJECT_INPUTS = [{"suffix": "id", "type": "TEXT"}, {"suffix": "name", "type": "TEXT"}]

MINIMAL_WEB_TEMPLATE: dict[str, Any] = {
    "templateId": "minimal_observation.en.v1",
    "defaultLanguage": "en",
    "languages": ["en"],
    "tree": {
        "id": "minimal",
        "name": "Minimal",
        "rmType": "COMPOSITION",
        "nodeId": "openEHR-EHR-COMPOSITION.minimal.v1",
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
            {
                "id": "minimal",
                "name": "Minimal",
                "rmType": "OBSERVATION",
                "nodeId": "openEHR-EHR-OBSERVATION.minimal.v1",
                "min": 0,
                "max": -1,
                "aqlPath": "/content[openEHR-EHR-OBSERVATION.minimal.v1]",
                "children": [
                    {
                        "id": "text",
                        "name": "text",
                        "rmType": "DV_TEXT",
                        "nodeId": "at0004",
                        "min": 0,
                        "max": 1,
                        "aqlPath": "/content[openEHR-EHR-OBSERVATION.minimal.v1]/data[at0001]"
                        "/events[at0002]/data[at0003]/items[at0004]/value",
                        "inputs": [{"type": "TEXT"}],
                    },
                    {
                        "id": "time",
                        "name": "time",
                        "rmType": "DV_DATE_TIME",
                        "min": 1,
                        "max": 1,
                        "aqlPath": "/content[openEHR-EHR-OBSERVATION.minimal.v1]/data[at0001]"
                        "/events[at0002]/time",
                        "inputs": [{"type": "DATETIME"}],
                        "inContext": True,
                    },
                    {
                        "id": "subject",
                        "name": "subject",
                        "rmType": "PARTY_PROXY",
                        "min": 1,
                        "max": 1,
                        "aqlPath": "/content[openEHR-EHR-OBSERVATION.minimal.v1]/subject",
                        "inputs": _SUBJECT_INPUTS,
                        "inContext": True,
                    },
                ],
            },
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

TEXT = ("minimal", "text")
TIME = ("minimal", "time")


def _with_quantity() -> dict[str, Any]:
    """A test double: the minimal template with its element a mandatory DV_QUANTITY in kg."""
    document = copy.deepcopy(MINIMAL_WEB_TEMPLATE)
    element = document["tree"]["children"][1]["children"][0]
    element.update(
        {
            "rmType": "DV_QUANTITY",
            "min": 1,
            "inputs": [
                {"suffix": "magnitude", "type": "DECIMAL"},
                {
                    "suffix": "unit",
                    "type": "CODED_TEXT",
                    "list": [
                        {
                            "value": "kg",
                            "label": "kg",
                            "validation": {
                                "range": {"min": 0.0, "minOp": ">=", "max": 1000.0, "maxOp": "<="}
                            },
                        }
                    ],
                },
            ],
        }
    )
    return document


def _draft(document: dict[str, Any] | None = None) -> CompositionDraft:
    return CompositionDraft(
        WebTemplate.from_json(document or MINIMAL_WEB_TEMPLATE),
        start_time=START,
        setting="other care",
        composer="SYNTHETIC composer",
        territory="GB",
    )


def _nodes(node: Any, path: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    """Every LOCATABLE in a canonical composition with its path, predicates by node id only."""
    if isinstance(node, dict):
        for key, value in node.items():
            children = value if isinstance(value, list) else [value]
            for child in children:
                if isinstance(child, dict) and "archetype_node_id" in child:
                    child_path = f"{path}/{key}[{child['archetype_node_id']}]"
                    yield child_path, child
                    yield from _nodes(child, child_path)
                elif isinstance(child, dict):
                    yield from _nodes(child, f"{path}/{key}")


def _strip_names(aql_path: str) -> str:
    return re.sub(r" and name/value='[^']*'", "", aql_path)


# --- the composition ---------------------------------------------------------


def test_builds_category_context_start_time_and_setting_from_the_web_template() -> None:
    draft = _draft()
    draft.set(TEXT, Text("SYNTHETIC note"))
    draft.set(TIME, DateTime(START))
    composition = draft.build()

    assert composition["_type"] == "COMPOSITION"
    assert composition["archetype_node_id"] == "openEHR-EHR-COMPOSITION.minimal.v1"
    assert composition["archetype_details"]["template_id"]["value"] == "minimal_observation.en.v1"
    assert composition["category"]["defining_code"] == {
        "_type": "CODE_PHRASE",
        "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "openehr"},
        "code_string": "433",
    }
    assert composition["category"]["value"] == "event"
    assert composition["context"]["start_time"]["value"] == "2026-12-01T09:30:00+00:00"
    assert composition["context"]["setting"]["defining_code"]["code_string"] == "238"
    assert composition["context"]["setting"]["value"] == "other care"
    assert composition["territory"]["code_string"] == "GB"
    assert composition["composer"] == {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC composer"}


def test_writes_the_element_and_the_rm_structure_the_web_template_path_names() -> None:
    draft = _draft()
    draft.set(TEXT, Text("SYNTHETIC note"))
    draft.set(TIME, DateTime(START))
    (observation,) = draft.build()["content"]

    assert observation["_type"] == "OBSERVATION"
    assert observation["subject"] == {"_type": "PARTY_SELF"}
    history = observation["data"]
    assert (history["_type"], history["archetype_node_id"]) == ("HISTORY", "at0001")
    assert history["origin"]["value"] == "2026-12-01T09:30:00+00:00"
    (event,) = history["events"]
    assert (event["_type"], event["archetype_node_id"]) == ("POINT_EVENT", "at0002")
    assert event["time"]["value"] == "2026-12-01T09:30:00+00:00"
    (element,) = event["data"]["items"]
    assert element["archetype_node_id"] == "at0004"
    assert element["name"]["value"] == "text"
    assert element["value"] == {"_type": "DV_TEXT", "value": "SYNTHETIC note"}


def test_every_archetype_path_written_is_one_the_web_template_gives() -> None:
    draft = _draft()
    draft.set(TEXT, Text("SYNTHETIC note"))
    draft.set(TIME, DateTime(START))
    composition = draft.build()
    template = WebTemplate.from_json(MINIMAL_WEB_TEMPLATE)
    known = {_strip_names(path) for path in template.locatable_paths()}

    written = [path for path, _ in _nodes(composition)]
    assert written
    assert set(written) <= known


def test_the_builder_sources_type_no_archetype_id_or_at_code() -> None:
    """Paths, archetype IDs and at-codes come from the web template, never from the code."""
    from importlib import resources

    import ehr_strata.data.builders as package

    sources = [
        entry.read_text(encoding="utf-8")
        for entry in resources.files(package).iterdir()
        if entry.name.endswith(".py")
    ]
    assert sources
    for source in sources:
        assert re.search(r"openEHR-EHR-", source) is None
        assert re.search(r"\bat[0-9]{4}\b", source) is None
        assert re.search(r"\[at[0-9]", source) is None


def test_a_relative_subject_is_party_related_with_a_coded_relationship() -> None:
    draft = _draft()
    draft.set(TEXT, Text("SYNTHETIC note"))
    draft.set(TIME, DateTime(START))
    draft.set_subject(("minimal",), Relative("mother"))
    (observation,) = draft.build()["content"]

    assert observation["subject"] == {
        "_type": "PARTY_RELATED",
        "name": "SYNTHETIC relative",
        "relationship": {
            "_type": "DV_CODED_TEXT",
            "value": "mother",
            "defining_code": {
                "_type": "CODE_PHRASE",
                "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "openehr"},
                "code_string": "10",
            },
        },
    }


def test_an_unknown_relationship_is_refused() -> None:
    with pytest.raises(ValueError, match="relationship"):
        Relative("third cousin twice removed")


def test_an_unknown_setting_is_refused() -> None:
    with pytest.raises(ValueError, match="setting"):
        CompositionDraft(
            WebTemplate.from_json(MINIMAL_WEB_TEMPLATE),
            start_time=START,
            setting="spaceship",
            composer="SYNTHETIC composer",
            territory="GB",
        )


def test_a_naive_start_time_is_refused() -> None:
    with pytest.raises(TemplateViolation, match="time zone"):
        CompositionDraft(
            WebTemplate.from_json(MINIMAL_WEB_TEMPLATE),
            start_time=datetime(2026, 12, 1, 9, 30),
            setting="other care",
            composer="SYNTHETIC composer",
            territory="GB",
        )


# --- values that break the template raise before anything is sent -----------


def test_wrong_units_raise() -> None:
    draft = _draft(_with_quantity())
    with pytest.raises(TemplateViolation, match="unit"):
        draft.set(TEXT, Quantity(70.0, "[lb_av]"))


def test_a_magnitude_out_of_range_raises() -> None:
    draft = _draft(_with_quantity())
    with pytest.raises(TemplateViolation, match="range"):
        draft.set(TEXT, Quantity(1000.5, "kg"))


def test_a_quantity_in_range_with_allowed_units_is_written_as_a_number() -> None:
    draft = _draft(_with_quantity())
    draft.set(TEXT, Quantity(72.5, "kg"))
    draft.set(TIME, DateTime(START))
    (observation,) = draft.build()["content"]
    (element,) = observation["data"]["events"][0]["data"]["items"]
    assert element["value"] == {"_type": "DV_QUANTITY", "magnitude": 72.5, "units": "kg"}


def test_a_missing_mandatory_element_raises_on_build() -> None:
    draft = _draft(_with_quantity())
    draft.set(TIME, DateTime(START))
    with pytest.raises(TemplateViolation, match="mandatory"):
        # The observation exists (its time is set) but its element is not.
        draft.build()


def test_a_value_of_the_wrong_type_raises() -> None:
    draft = _draft()
    with pytest.raises(TemplateViolation, match="DV_TEXT"):
        draft.set(TEXT, Quantity(1.0, "kg"))


def test_a_path_the_web_template_does_not_have_raises() -> None:
    draft = _draft()
    with pytest.raises(TemplateViolation, match="no node"):
        draft.set(("minimal", "no_such_element"), Text("SYNTHETIC note"))


def test_setting_the_same_element_twice_raises() -> None:
    draft = _draft()
    draft.set(TEXT, Text("SYNTHETIC one"))
    with pytest.raises(TemplateViolation, match="already"):
        draft.set(TEXT, Text("SYNTHETIC two"))


def test_free_text_must_be_marked_synthetic() -> None:
    draft = _draft()
    with pytest.raises(NotSyntheticError):
        draft.set(TEXT, Text("Hypertension"))


def test_a_coded_value_outside_the_list_raises() -> None:
    document = copy.deepcopy(MINIMAL_WEB_TEMPLATE)
    element = document["tree"]["children"][1]["children"][0]
    element["rmType"] = "DV_CODED_TEXT"
    element["inputs"] = [
        {
            "suffix": "code",
            "type": "CODED_TEXT",
            "list": [{"value": "at0005", "label": "Present"}],
            "terminology": "local",
        }
    ]
    draft = _draft(document)
    with pytest.raises(TemplateViolation, match="not one of"):
        draft.set(TEXT, Coded("Absent"))
    draft.set(TEXT, Coded("Present"))
    draft.set(TIME, DateTime(START))
    (observation,) = draft.build()["content"]
    (element_out,) = observation["data"]["events"][0]["data"]["items"]
    assert element_out["value"]["defining_code"]["code_string"] == "at0005"
    assert element_out["value"]["value"] == "Present"


# --- one builder per template -------------------------------------------------


def test_every_project_template_has_a_builder_entry() -> None:
    # The two SECTION-rooted IPS templates were dropped from the template set
    # (#121, ADR-0024): EHRbase 2.40.0 commits no clinical composition
    # against them. The generated project template has its builder (#134).
    assert set(BUILDERS) == {"International Patient Summary", "ehr_strata.project_summary.v0"}
    assert all(builder is not None for builder in BUILDERS.values())
    assert builder_for("International Patient Summary") is BUILDERS["International Patient Summary"]
    assert builder_for("ehr_strata.project_summary.v0") is builders.build_project_summary


@pytest.mark.parametrize("template_id", ["IPS Problem List", "IPS Allergies and Intolerances"])
def test_the_dropped_section_templates_are_not_project_templates(template_id: str) -> None:
    with pytest.raises(KeyError):
        builder_for(template_id)


def test_the_section_template_refusal_is_gone() -> None:
    assert not hasattr(builders, "NotCommittableTemplateError")
    assert "NotCommittableTemplateError" not in builders.__all__


# --- review of PR 119: guards that had no test --------------------------------


def test_a_composer_not_marked_synthetic_is_refused() -> None:
    with pytest.raises(NotSyntheticError, match="composer"):
        CompositionDraft(
            WebTemplate.from_json(MINIMAL_WEB_TEMPLATE),
            start_time=START,
            setting="other care",
            composer="Dr Jane Doe",
            territory="GB",
        )


def test_a_relative_name_not_marked_synthetic_is_refused() -> None:
    with pytest.raises(NotSyntheticError, match="relative"):
        Relative("mother", name="Jane")


def _with_closed_text() -> dict[str, Any]:
    document = copy.deepcopy(MINIMAL_WEB_TEMPLATE)
    element = document["tree"]["children"][1]["children"][0]
    element["inputs"] = [
        {"type": "TEXT", "list": [{"value": "Fixed", "label": "Fixed"}], "listOpen": False}
    ]
    return document


def test_a_text_outside_a_closed_list_is_refused() -> None:
    draft = _draft(_with_closed_text())
    with pytest.raises(TemplateViolation, match="not one of the texts"):
        draft.set(TEXT, Text("SYNTHETIC other"))
    # The fixed text itself needs no synthetic marker.
    draft.set(TEXT, Text("Fixed"))


@pytest.mark.parametrize("magnitude", [float("nan"), float("inf"), float("-inf")])
def test_a_non_finite_magnitude_is_refused(magnitude: float) -> None:
    draft = _draft(_with_quantity())
    with pytest.raises(TemplateViolation, match="finite"):
        draft.set(TEXT, Quantity(magnitude, "kg"))


def test_an_exclusive_minimum_refuses_the_boundary_and_accepts_above_it() -> None:
    document = _with_quantity()
    unit = document["tree"]["children"][1]["children"][0]["inputs"][1]["list"][0]
    unit["validation"]["range"]["minOp"] = ">"
    with pytest.raises(TemplateViolation, match="range"):
        _draft(document).set(TEXT, Quantity(0.0, "kg"))
    _draft(document).set(TEXT, Quantity(0.1, "kg"))
    # The inclusive minimum of the unchanged double accepts the boundary.
    _draft(_with_quantity()).set(TEXT, Quantity(0.0, "kg"))


@pytest.mark.parametrize("codes", [[], [{"value": "433", "label": "event"}] * 2])
def test_a_category_not_fixed_to_exactly_one_code_is_refused(codes: list[Any]) -> None:
    document = copy.deepcopy(MINIMAL_WEB_TEMPLATE)
    document["tree"]["children"][0]["inputs"][0]["list"] = codes
    draft = _draft(document)
    draft.set(TEXT, Text("SYNTHETIC note"))
    draft.set(TIME, DateTime(START))
    with pytest.raises(TemplateViolation, match="category"):
        draft.build()


def test_the_ips_builder_refuses_another_template() -> None:
    from ehr_strata.data.builders import build_international_patient_summary

    with pytest.raises(TemplateViolation, match="International Patient Summary"):
        build_international_patient_summary(
            WebTemplate.from_json(MINIMAL_WEB_TEMPLATE),
            start_time=START,
            problems=[],
            allergies=[],
            territory="GB",
        )


# --- #134: instructions, activities and elements with a choice of types -------

_ORDER = "/content[openEHR-EHR-INSTRUCTION.minimal.v1]"
_ACTIVITY = f"{_ORDER}/activities[at0001]"
_CHOICE = f"{_ACTIVITY}/description[at0002]/items[at0003]"


def _with_instruction() -> dict[str, Any]:
    """A test double: an INSTRUCTION whose activity has an element of two types."""
    document = copy.deepcopy(MINIMAL_WEB_TEMPLATE)
    choice = {
        "id": "duration",
        "name": "Duration",
        "rmType": "ELEMENT",
        "nodeId": "at0003",
        "min": 0,
        "max": 1,
        "aqlPath": _CHOICE,
        "children": [
            {
                "id": "coded_text_value",
                "name": "Duration",
                "rmType": "DV_CODED_TEXT",
                "nodeId": "at0003",
                "min": 1,
                "max": 1,
                "aqlPath": f"{_CHOICE}/value",
                "inputs": [
                    {
                        "suffix": "code",
                        "type": "CODED_TEXT",
                        "list": [{"value": "at0004", "label": "Open"}],
                        "terminology": "local",
                    }
                ],
            },
            {
                "id": "text_value",
                "name": "Duration",
                "rmType": "DV_TEXT",
                "nodeId": "at0003",
                "min": 1,
                "max": 1,
                "aqlPath": f"{_CHOICE}/value",
                "inputs": [{"type": "TEXT"}],
            },
        ],
    }
    document["tree"]["children"].insert(
        2,
        {
            "id": "order",
            "name": "Order",
            "rmType": "INSTRUCTION",
            "nodeId": "openEHR-EHR-INSTRUCTION.minimal.v1",
            "min": 0,
            "max": -1,
            "aqlPath": _ORDER,
            "children": [
                {
                    "id": "activity",
                    "name": "Activity",
                    "rmType": "ACTIVITY",
                    "nodeId": "at0001",
                    "min": 0,
                    "max": -1,
                    "aqlPath": _ACTIVITY,
                    "children": [choice],
                },
            ],
        },
    )
    return document


CHOICE = ("order", "activity", "duration")


def test_an_element_of_several_types_is_written_with_the_one_value_set() -> None:
    draft = _draft(_with_instruction())
    draft.set((*CHOICE, "coded_text_value"), Coded("Open"))
    composition = draft.build()
    (instruction,) = composition["content"]
    (activity,) = instruction["activities"]
    (element,) = activity["description"]["items"]
    assert element["archetype_node_id"] == "at0003"
    assert element["name"]["value"] == "Duration"
    assert element["value"]["defining_code"]["code_string"] == "at0004"
    known = {_strip_names(p) for p in WebTemplate.from_json(_with_instruction()).locatable_paths()}
    assert {path for path, _ in _nodes(composition)} <= known


def test_an_element_of_several_types_takes_one_value_only() -> None:
    draft = _draft(_with_instruction())
    draft.set((*CHOICE, "coded_text_value"), Coded("Open"))
    draft.set((*CHOICE, "text_value"), Text("SYNTHETIC open"))
    with pytest.raises(TemplateViolation, match="one value of one type"):
        draft.build()


def test_an_instruction_gets_a_synthetic_narrative_and_its_activity_an_action_pattern() -> None:
    draft = _draft(_with_instruction())
    draft.set((*CHOICE, "text_value"), Text("SYNTHETIC open"))
    (instruction,) = draft.build()["content"]
    assert instruction["narrative"] == {"_type": "DV_TEXT", "value": "SYNTHETIC Order"}
    assert instruction["activities"][0]["action_archetype_id"] == "/.*/"
