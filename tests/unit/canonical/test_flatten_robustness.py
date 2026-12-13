"""The flattener never raises on JSON-shaped input, and every record it emits is valid.

Hypothesis builds malformed trees two ways: from nothing, out of RM-looking
keys and values, and by replacing a random part of a fixture composition with
random JSON. Everything generated is synthetic.
"""

from __future__ import annotations

import copy
import json
import typing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ehr_strata.canonical import Diagnostic, FlattenResult, Problem, flatten
from ehr_strata.contracts import CanonicalRecord

pytestmark = pytest.mark.property

FIXTURES = Path(__file__).parent / "fixtures"
EHR_ID = UUID("11111111-1111-4111-8111-111111111111")
COMMITTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
PROBLEMS = set(typing.get_args(Problem))
ENTRY_TYPES = {"OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"}

KEYS = [
    "_type", "archetype_node_id", "name", "value", "items", "content", "data", "events",
    "time", "origin", "uid", "subject", "relationship", "links", "target", "meaning", "type",
    "category", "defining_code", "terminology_id", "code_string", "archetype_details",
    "archetype_id", "template_id", "context", "start_time", "magnitude", "units", "numerator",
    "denominator", "symbol", "lower", "upper", "mappings", "state", "protocol", "activities",
    "description", "ism_transition", "id",
]  # fmt: skip
TYPES = [
    "COMPOSITION", "SECTION", "OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION",
    "ADMIN_ENTRY", "GENERIC_ENTRY", "HISTORY", "POINT_EVENT", "ITEM_TREE", "CLUSTER",
    "ELEMENT", "ACTIVITY", "ISM_TRANSITION", "DV_TEXT", "DV_CODED_TEXT", "DV_QUANTITY",
    "DV_COUNT", "DV_PROPORTION", "DV_ORDINAL", "DV_SCALE", "DV_DATE_TIME", "DV_BOOLEAN",
    "DV_INTERVAL", "DV_INTERVAL<DV_QUANTITY>", "DV_PARAGRAPH", "DV_STATE", "DV_IDENTIFIER",
    "DV_MULTIMEDIA", "CODE_PHRASE", "PARTY_SELF", "PARTY_RELATED", "SYNTHETIC_UNKNOWN",
]  # fmt: skip
NODE_IDS = [
    "at0000", "at0001", "at0002", "at0003", "at0004", "at0004.1", "id5",
    "openEHR-EHR-CLUSTER.genomic_variant_result.v1", "openEHR-EHR-SECTION.adhoc.v1",
    "openEHR-EHR-OBSERVATION.blood_pressure.v2", "", "a]b", "x'y", " ",
]  # fmt: skip
SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**70), max_value=2**70),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=12),
    st.sampled_from(TYPES),
    st.sampled_from(NODE_IDS),
    st.sampled_from(["2026-11-30T08:00:00Z", "2019-06", "local", "openehr", "433", "431"]),
)


def _tree(children: st.SearchStrategy[Any]) -> st.SearchStrategy[Any]:
    keys = st.one_of(st.sampled_from(KEYS), st.text(max_size=6))
    return st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(keys, children, max_size=6),
    )


JSON = st.recursive(SCALARS, _tree, max_leaves=60)


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


FIXTURE_DOCS = [
    load(name) for name in ("encounter.json", "unknown_archetype.json", "data_values.json")
]


def _places(node: Any, prefix: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    found = [prefix]
    if isinstance(node, dict):
        for key, value in node.items():
            found.extend(_places(value, (*prefix, key)))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(_places(value, (*prefix, index)))
    return found


def _replace(document: Any, place: tuple[Any, ...], value: Any) -> Any:
    if not place:
        return value
    copied = copy.deepcopy(document)
    parent = copied
    for key in place[:-1]:
        parent = parent[key]
    parent[place[-1]] = value
    return copied


@st.composite
def mutated(draw: st.DrawFn) -> Any:
    document = draw(st.sampled_from(FIXTURE_DOCS))
    for _ in range(draw(st.integers(min_value=1, max_value=3))):
        place = draw(st.sampled_from(_places(document)))
        document = _replace(document, place, draw(JSON))
    return document


@st.composite
def composition_shaped(draw: st.DrawFn) -> Any:
    """A COMPOSITION whose content is random, sometimes with valid composition facts."""
    document: dict[str, Any] = {"_type": "COMPOSITION", "content": draw(st.lists(JSON, max_size=4))}
    if draw(st.booleans()):
        base = draw(st.sampled_from(FIXTURE_DOCS))
        for key in ("uid", "archetype_details", "category", "context"):
            if key in base:
                document[key] = copy.deepcopy(base[key])
    for key in draw(st.lists(st.sampled_from(KEYS), max_size=3)):
        document[key] = draw(JSON)
    return document


def check(document: Any) -> FlattenResult:
    result = flatten(document, ehr_id=EHR_ID, time_committed=COMMITTED)
    assert isinstance(result.records, tuple)
    for record in result.records:
        assert isinstance(record, CanonicalRecord)
        assert CanonicalRecord.model_validate(record.model_dump()) == record
        assert CanonicalRecord.model_validate_json(record.model_dump_json()) == record
        assert record.provenance.entry_path.startswith("/content[")
    paths = [r.provenance.entry_path for r in result.records]
    assert len(set(paths)) == len(paths)
    assert len({r.record_id for r in result.records}) == len(paths)
    for diagnostic in result.diagnostics:
        assert isinstance(diagnostic, Diagnostic)
        assert diagnostic.problem in PROBLEMS
        assert diagnostic.path.startswith("/")
    return result


def count_entries(node: Any) -> int:
    if isinstance(node, list):
        return sum(count_entries(item) for item in node)
    if not isinstance(node, dict):
        return 0
    rm_type = node.get("_type")
    own = 1 if isinstance(rm_type, str) and rm_type in ENTRY_TYPES else 0
    return own + sum(count_entries(value) for value in node.values())


SETTINGS = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@SETTINGS
@given(JSON)
def test_any_json_value_is_accepted_without_raising(document: Any) -> None:
    check(document)


@SETTINGS
@given(composition_shaped())
def test_a_composition_with_random_content_never_raises(document: Any) -> None:
    check(document)


@SETTINGS
@given(mutated())
def test_a_damaged_fixture_never_raises_and_no_entry_is_counted_twice(document: Any) -> None:
    result = check(document)
    skipped = sum(1 for d in result.diagnostics if d.problem == "entry_skipped")
    assert len(result.records) + skipped <= count_entries(document)


@pytest.mark.parametrize("value", [None, [], "COMPOSITION", 1, {"_type": "SECTION"}, {}])
def test_what_is_not_a_composition_gives_one_diagnostic(value: Any) -> None:
    result = check(value)
    assert result.records == ()
    assert result.diagnostics == (Diagnostic(path="/", problem="not_a_composition"),)


@pytest.mark.parametrize(
    ("key", "problem"),
    [
        ("uid", "no_composition_uid"),
        ("archetype_details", "no_template_id"),
        ("category", "unknown_composition_category"),
    ],
)
def test_without_composition_facts_every_entry_is_reported(key: str, problem: str) -> None:
    composition = load("encounter.json")
    del composition[key]
    result = check(composition)
    assert result.records == ()
    skipped = [d.path for d in result.diagnostics if d.problem == "entry_skipped"]
    assert len(skipped) == 9
    assert problem in {d.problem for d in result.diagnostics}


def test_a_version_uid_given_by_the_caller_is_used_when_the_json_has_none() -> None:
    composition = load("encounter.json")
    uid = composition.pop("uid")["value"]
    result = flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED, composition_uid=uid)
    assert len(result.records) == 9
    assert {r.provenance.composition_uid for r in result.records} == {uid}


def test_an_unknown_category_code_is_not_guessed_from_its_text() -> None:
    composition = load("encounter.json")
    composition["category"]["defining_code"]["code_string"] = "999"
    assert check(composition).records == ()


def test_unknown_structures_are_skipped_and_the_rest_is_read() -> None:
    composition = load("encounter.json")
    generic = {
        "_type": "GENERIC_ENTRY",
        "archetype_node_id": "at0000",
        "name": {"_type": "DV_TEXT", "value": "SYNTHETIC generic"},
    }
    composition["content"].insert(0, generic)
    bp = composition["content"][1]["items"][0]
    bp["data"]["events"][0]["data"]["items"].append(
        {"_type": "SYNTHETIC_UNKNOWN", "archetype_node_id": "at0099", "items": []}
    )
    bp["data"]["events"][0]["data"]["items"].append("SYNTHETIC not a node")
    result = check(composition)
    assert len(result.records) == 9
    problems = {(d.problem, d.path.rsplit("/", 1)[-1]) for d in result.diagnostics}
    assert ("unknown_structure", "content[at0000]") in problems
    assert ("unknown_structure", "items[at0099]") in problems
    assert ("malformed_structure", "items") in problems
    # The two pressures are still read.
    assert len(result.records[0].quantities) == 2


def test_an_entry_inside_an_entry_is_reported_not_flattened() -> None:
    composition = load("encounter.json")
    inner = copy.deepcopy(composition["content"][5])
    composition["content"][5]["data"]["items"].append(inner)
    result = check(composition)
    assert len(result.records) == 9
    assert "unknown_structure" in {d.problem for d in result.diagnostics}


def test_ehrbase_untyped_history_and_element_are_walked() -> None:
    composition = load("encounter.json")
    bp = composition["content"][0]["items"][0]
    del bp["data"]["_type"]
    del bp["data"]["events"][0]["data"]["items"][0]["_type"]
    record = check(composition).records[0]
    assert [q.name for q in record.quantities] == ["Systolic", "Diastolic"]


def test_an_archetype_root_is_found_by_its_node_id_or_its_details() -> None:
    composition = load("encounter.json")
    lab = composition["content"][0]["items"][2]["items"][0]
    analyte, variant = lab["data"]["events"][0]["data"]["items"][1:]
    del variant["archetype_details"]
    analyte["archetype_details"]["archetype_id"]["value"] = (
        "openEHR-EHR-CLUSTER.synthetic_details_only.v1"
    )
    analyte["archetype_node_id"] = "at0097"
    record = check(composition).records[2]
    assert record.contained_archetypes == (
        "openEHR-EHR-CLUSTER.genomic_variant_result.v1",
        "openEHR-EHR-CLUSTER.synthetic_details_only.v1",
    )


def test_a_missing_subject_is_reported_and_the_entry_skipped() -> None:
    composition = load("encounter.json")
    entry_path = check(copy.deepcopy(composition)).records[3].provenance.entry_path
    del composition["content"][1]["subject"]
    result = check(composition)
    assert len(result.records) == 8
    assert entry_path not in {r.provenance.entry_path for r in result.records}
    subject = Diagnostic(path=entry_path + "/subject", problem="unknown_subject")
    skipped = Diagnostic(path=entry_path, problem="entry_skipped")
    assert result.diagnostics.index(subject) < result.diagnostics.index(skipped)


def test_a_link_without_target_is_reported_and_skipped() -> None:
    composition = load("encounter.json")
    composition["links"].append({"meaning": {"_type": "DV_TEXT", "value": "SYNTHETIC"}})
    result = check(composition)
    assert all(len(r.links) >= 1 for r in result.records)
    assert Diagnostic(path="/links", problem="malformed_link") in result.diagnostics


def test_deep_nesting_is_cut_off_without_exhausting_the_stack() -> None:
    composition = load("encounter.json")
    siblings: list[Any] = composition["content"]
    for depth in range(5000):
        child = {
            "_type": "SECTION",
            "archetype_node_id": "openEHR-EHR-SECTION.adhoc.v1",
            "name": {"_type": "DV_TEXT", "value": f"SYNTHETIC {depth}"},
            "items": [],
        }
        siblings.append(child)
        siblings = child["items"]
    cluster: dict[str, Any] = composition["content"][1]["data"]
    for _ in range(5000):
        inner = {"_type": "CLUSTER", "archetype_node_id": "at0043", "items": []}
        cluster["items"].append(inner)
        cluster = inner
    result = check(composition)
    assert len(result.records) == 9
    assert "too_deep" in {d.problem for d in result.diagnostics}
