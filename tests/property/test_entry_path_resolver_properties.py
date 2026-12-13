"""Property tests: every entry path the flattener writes resolves to its own entry (issue 95).

Compositions are generated with repeated siblings of the same node id and
the same name, siblings with names that need quoting, unnamed siblings and
nested SECTIONs, and every entry carries a synthetic marker in an ELEMENT.
For every record the flattener emits, :func:`resolve_entry` on its
``entry_path`` must return the entry whose marker the record holds: exactly
that entry, never a neighbour. Archetype IDs are those ADR-0021 verified
against the CKM mirror.
"""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import count
from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ehr_strata.canonical import (
    AmbiguousEntryPathError,
    EntryNotFoundError,
    EntryPathError,
    entry_nodes,
    flatten,
    parse_entry_path,
    resolve_entry,
    split_entry_path,
)

pytestmark = pytest.mark.property

EHR_ID = UUID("11111111-1111-4111-8111-111111111111")
COMMITTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SECTION = "openEHR-EHR-SECTION.adhoc.v1"
ENTRIES = (
    ("OBSERVATION", "openEHR-EHR-OBSERVATION.blood_pressure.v2"),
    ("OBSERVATION", "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"),
    ("EVALUATION", "openEHR-EHR-EVALUATION.problem_diagnosis.v1"),
    ("INSTRUCTION", "openEHR-EHR-INSTRUCTION.medication_order.v3"),
    ("ACTION", "openEHR-EHR-ACTION.medication.v1"),
)
# Few names, so that siblings share them; some need quoting; None is no name.
NAMES = st.sampled_from(
    [None, "SYNTHETIC a", "SYNTHETIC b", "SYNTHETIC it's", "SYNTHETIC a\\b", "SYNTHETIC ']#1"]
)
MARKER = "SYNTHETIC marker"
SETTINGS = settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def _named(node: dict[str, Any], name: str | None) -> dict[str, Any]:
    if name is not None:
        node["name"] = {"_type": "DV_TEXT", "value": name}
    return node


@st.composite
def entry(draw: st.DrawFn, serial: Any) -> dict[str, Any]:
    rm_type, archetype_id = draw(st.sampled_from(ENTRIES))
    marker = f"{MARKER} {next(serial)}"
    node = {
        "_type": rm_type,
        "archetype_node_id": archetype_id,
        "archetype_details": {"archetype_id": {"value": archetype_id}},
        "subject": {"_type": "PARTY_SELF"},
        "data": {
            "_type": "ITEM_TREE",
            "archetype_node_id": "at0001",
            "name": {"_type": "DV_TEXT", "value": "Tree"},
            "items": [
                {
                    "_type": "ELEMENT",
                    "archetype_node_id": "at0002",
                    "name": {"_type": "DV_TEXT", "value": "Marker"},
                    "value": {"_type": "DV_TEXT", "value": marker},
                }
            ],
        },
    }
    return _named(node, draw(NAMES))


@st.composite
def content_item(draw: st.DrawFn, serial: Any, depth: int) -> dict[str, Any]:
    if depth < 3 and draw(st.integers(min_value=0, max_value=3)) == 0:
        items = draw(st.lists(content_item(serial, depth + 1), max_size=5))
        section = {"_type": "SECTION", "archetype_node_id": SECTION, "items": items}
        return _named(section, draw(NAMES))
    return draw(entry(serial))


@st.composite
def compositions(draw: st.DrawFn) -> dict[str, Any]:
    serial = count()
    return {
        "_type": "COMPOSITION",
        "archetype_node_id": "openEHR-EHR-COMPOSITION.encounter.v1",
        "name": {"_type": "DV_TEXT", "value": "SYNTHETIC composition"},
        "uid": {"value": "c0000000-0000-4000-8000-000000000095::local.ehrbase.org::1"},
        "archetype_details": {
            "archetype_id": {"value": "openEHR-EHR-COMPOSITION.encounter.v1"},
            "template_id": {"value": "synthetic.fixture.encounter.v0"},
        },
        "category": {
            "_type": "DV_CODED_TEXT",
            "value": "event",
            "defining_code": {"terminology_id": {"value": "openehr"}, "code_string": "433"},
        },
        "content": draw(st.lists(content_item(serial, 0), max_size=8)),
    }


def _marker_of(record: Any) -> str:
    (marker,) = [text for _, text in record.text_items if text.startswith(MARKER)]
    return str(marker)


def _marker_in(node: Any) -> str:
    return str(node["data"]["items"][0]["value"]["value"])


@SETTINGS
@given(compositions())
def test_every_emitted_entry_path_resolves_to_exactly_its_entry(composition: Any) -> None:
    result = flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED)
    seen = set()
    for record in result.records:
        node = resolve_entry(composition, record.provenance.entry_path)
        assert _marker_in(node) == _marker_of(record)
        assert node["archetype_node_id"] == record.provenance.archetype_node_id
        seen.add(id(node))
    assert len(seen) == len(result.records)


@SETTINGS
@given(compositions())
def test_entry_nodes_and_the_records_agree(composition: Any) -> None:
    result = flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED)
    listed = entry_nodes(composition)
    assert [path for path, _ in listed] == [r.provenance.entry_path for r in result.records]
    assert [_marker_in(node) for _, node in listed] == [_marker_of(r) for r in result.records]


@SETTINGS
@given(compositions())
def test_a_path_is_its_own_parse(composition: Any) -> None:
    for record in flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED).records:
        path = record.provenance.entry_path
        parsed = parse_entry_path(path)
        assert str(parsed) == path
        assert (parsed.aql_path, parsed.ordinal) == split_entry_path(path)


@SETTINGS
@given(compositions())
def test_a_shared_path_without_its_ordinal_or_past_the_last_selects_nothing(
    composition: Any,
) -> None:
    paths = [
        r.provenance.entry_path
        for r in flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED).records
    ]
    shared: dict[str, int] = {}
    for path in paths:
        aql_path, ordinal = split_entry_path(path)
        if ordinal is not None:
            shared[aql_path] = max(shared.get(aql_path, 0), ordinal)
    for aql_path, last in shared.items():
        with pytest.raises(AmbiguousEntryPathError):
            resolve_entry(composition, aql_path)
        with pytest.raises(EntryNotFoundError):
            resolve_entry(composition, f"{aql_path}#{last + 1}")


@SETTINGS
@given(compositions(), st.text(max_size=80))
def test_any_string_resolves_or_raises_an_entry_path_error(composition: Any, path: str) -> None:
    try:
        node = resolve_entry(composition, path)
    except EntryPathError:
        return
    assert path in {p for p, _ in entry_nodes(composition)}
    assert isinstance(node, dict)
