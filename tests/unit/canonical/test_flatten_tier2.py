"""The flattener fails closed for Tier 2 (CLAUDE.md rule 6, ADR-0021).

Damaged input must never turn a hereditary entry into a Tier 0 or Tier 1
record. Every record built here goes through the shipped tier rules with
``assign(record, load_rules(), now)``. The hereditary markers are the three
the rules know: a family history entry, a genomic variant cluster anywhere
inside an entry, and a PARTY_RELATED subject. Everything here is synthetic.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ehr_strata.canonical import MAX_ENTRY_NODES, Diagnostic, FlattenResult, flatten
from ehr_strata.contracts import CanonicalRecord
from ehr_strata.tiers import assign, load_rules

FIXTURES = Path(__file__).parent / "fixtures"
EHR_ID = UUID("11111111-1111-4111-8111-111111111111")
COMMITTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
NOW = COMMITTED
RULES = load_rules()

GV = "openEHR-EHR-CLUSTER.genomic_variant_result.v1"
FH = "openEHR-EHR-EVALUATION.family_history.v2"
PD = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
LAB = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
ENTRY_TYPES = {"OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"}


def load() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / "encounter.json").read_text(encoding="utf-8"))
    return data


def lab_entry() -> dict[str, Any]:
    entry: dict[str, Any] = load()["content"][0]["items"][2]["items"][0]
    assert entry["archetype_node_id"] == LAB
    return entry


def family_history_entry() -> dict[str, Any]:
    entry: dict[str, Any] = load()["content"][5]
    assert entry["archetype_node_id"] == FH
    return entry


def relative_entry() -> dict[str, Any]:
    entry: dict[str, Any] = load()["content"][6]
    assert entry["subject"]["_type"] == "PARTY_RELATED"
    return entry


def lab_items(entry: dict[str, Any]) -> list[Any]:
    items: list[Any] = entry["data"]["events"][0]["data"]["items"]
    return items


def take_variant(entry: dict[str, Any]) -> dict[str, Any]:
    """Remove the genomic variant cluster from a lab entry and return it."""
    items = lab_items(entry)
    variant: dict[str, Any] = items.pop(2)
    assert variant["archetype_node_id"] == GV
    return variant


def composition_of(*content: Any) -> dict[str, Any]:
    composition = load()
    composition["content"] = list(content)
    return composition


def run(composition: Any) -> FlattenResult:
    return flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED)


def tiers(record: CanonicalRecord) -> frozenset[int]:
    return frozenset(assign(record, RULES, NOW).tiers)


def problems(result: FlattenResult) -> list[str]:
    return [d.problem for d in result.diagnostics]


def name(text: str) -> dict[str, str]:
    return {"_type": "DV_TEXT", "value": text}


def nested(node: Any, depth: int) -> Any:
    for level in range(depth):
        node = {
            "_type": "CLUSTER",
            "archetype_node_id": "at0010",
            "name": name(f"SYNTHETIC level {level}"),
            "items": [node],
        }
    return node


# --- the controls: the rules see what the tests rely on ---------------------------------


def test_control_the_lab_without_its_variant_cluster_is_tier_0() -> None:
    entry = lab_entry()
    take_variant(entry)
    (record,) = run(composition_of(entry)).records
    assert 0 in tiers(record)


def test_control_the_three_hereditary_fixtures_are_tier_2_only() -> None:
    for entry in (lab_entry(), family_history_entry(), relative_entry()):
        (record,) = run(composition_of(entry)).records
        assert tiers(record) == {2}


# --- R1: a skipped subtree does not hide the archetypes in it ---------------------------


def _no_node_id(variant: dict[str, Any]) -> Any:
    del variant["archetype_node_id"]
    return variant


def _unknown_type(variant: dict[str, Any]) -> Any:
    variant["_type"] = "SYNTHETIC_UNKNOWN"
    return variant


def _non_string_type(variant: dict[str, Any]) -> Any:
    variant["_type"] = 5
    return variant


def _under_unknown_wrapper(variant: dict[str, Any]) -> Any:
    return {
        "_type": "SYNTHETIC_UNKNOWN",
        "archetype_node_id": "at0100",
        "name": name("SYNTHETIC wrapper"),
        "items": [variant],
    }


def _under_cluster_without_node_id(variant: dict[str, Any]) -> Any:
    return {"_type": "CLUSTER", "name": name("SYNTHETIC wrapper"), "items": [variant]}


def _trailing_space(variant: dict[str, Any]) -> Any:
    variant["archetype_node_id"] = GV + " "
    del variant["archetype_details"]
    return variant


def _too_deep(variant: dict[str, Any]) -> Any:
    return nested(variant, 70)


DAMAGE = {
    "no archetype_node_id, only archetype_details": _no_node_id,
    "_type unknown": _unknown_type,
    "_type not a string": _non_string_type,
    "under a wrapper of unknown RM type": _under_unknown_wrapper,
    "under a CLUSTER without node id": _under_cluster_without_node_id,
    "node id with a trailing space": _trailing_space,
    "nested 70 deep": _too_deep,
}


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE.keys())
def test_a_variant_cluster_in_a_skipped_subtree_still_makes_the_lab_tier_2(damage: Any) -> None:
    entry = lab_entry()
    lab_items(entry).append(damage(take_variant(entry)))
    result = run(composition_of(entry))
    (record,) = result.records
    assert GV in record.contained_archetypes
    assert tiers(record) == {2}


def test_a_padded_archetype_id_is_trimmed_and_reported() -> None:
    entry = lab_entry()
    lab_items(entry).append(_trailing_space(take_variant(entry)))
    result = run(composition_of(entry))
    assert "untrimmed_archetype_id" in problems(result)


def test_contained_archetypes_are_not_read_from_subject_or_links() -> None:
    entry = lab_entry()
    take_variant(entry)
    entry["subject"]["archetype_details"] = {"archetype_id": {"value": GV}}
    entry["links"] = [{"archetype_node_id": GV, "target": {"value": "ehr:/x"}}]
    (record,) = run(composition_of(entry)).records
    assert GV not in record.contained_archetypes


def test_an_entry_too_large_to_scan_is_skipped() -> None:
    entry = lab_entry()
    lab_items(entry).append(
        {"_type": "CLUSTER", "archetype_node_id": "at0099", "items": [0] * MAX_ENTRY_NODES}
    )
    result = run(composition_of(entry))
    assert result.records == ()
    assert problems(result)[-2:] == ["too_large", "entry_skipped"]


@pytest.mark.parametrize(
    ("node_id", "details_id"),
    [
        ("at0000", FH),
        (FH, PD),
        (FH, 5),
        ("at0000", None),
    ],
)
def test_an_entry_whose_archetype_is_unclear_is_skipped(node_id: str, details_id: Any) -> None:
    entry = family_history_entry()
    entry["archetype_node_id"] = node_id
    if details_id is None:
        entry.pop("archetype_details", None)
    else:
        entry["archetype_details"]["archetype_id"]["value"] = details_id
    result = run(composition_of(entry))
    assert result.records == ()
    assert problems(result)[-2:] == ["inconsistent_entry_archetype", "entry_skipped"]


# --- R2: a subject that cannot be read is not read as "not a relative" ------------------

SUBJECTS = {
    "PARTY_RELATED without _type": lambda s: {k: v for k, v in s.items() if k != "_type"},
    "_type in lower case": lambda s: {**s, "_type": "party_related"},
    "_type unknown": lambda s: {**s, "_type": "SYNTHETIC_PARTY"},
    "_type not a string": lambda s: {**s, "_type": ["PARTY_RELATED"]},
    "not an object": lambda s: "SYNTHETIC mother",
}


@pytest.mark.parametrize("damage", SUBJECTS.values(), ids=SUBJECTS.keys())
def test_an_unreadable_subject_skips_the_entry(damage: Any) -> None:
    entry = relative_entry()
    entry["subject"] = damage(entry["subject"])
    result = run(composition_of(entry))
    assert result.records == ()
    assert problems(result)[-2:] == ["unknown_subject", "entry_skipped"]
    assert result.diagnostics[-2].path.endswith("/subject")


def test_a_missing_subject_skips_the_entry() -> None:
    entry = relative_entry()
    del entry["subject"]
    result = run(composition_of(entry))
    assert result.records == ()
    assert problems(result)[-2:] == ["unknown_subject", "entry_skipped"]


@pytest.mark.parametrize("relationship", [None, "SYNTHETIC mother", {"_type": "DV_TEXT"}])
def test_party_related_without_a_readable_relationship_is_still_a_relative(
    relationship: Any,
) -> None:
    entry = relative_entry()
    if relationship is None:
        del entry["subject"]["relationship"]
    else:
        entry["subject"]["relationship"] = relationship
    (record,) = run(composition_of(entry)).records
    assert record.subject_is_relative is True
    assert tiers(record) == {2}


# --- R3: every ENTRY found gives a record or entry_skipped -----------------------------


def _unsafe_node_id(entry: dict[str, Any]) -> Any:
    entry["archetype_node_id"] = "SYNTHETIC bad id"
    return entry


def _padded_node_id(entry: dict[str, Any]) -> Any:
    entry["archetype_node_id"] = FH + " "
    return entry


def _wrapped(entry: dict[str, Any]) -> Any:
    return _under_unknown_wrapper(entry)


def _under_deep_sections(entry: dict[str, Any]) -> Any:
    node: Any = entry
    for level in range(70):
        node = {
            "_type": "SECTION",
            "archetype_node_id": "openEHR-EHR-SECTION.adhoc.v1",
            "name": name(f"SYNTHETIC section {level}"),
            "items": [node],
        }
    return node


def _section_with_malformed_items(entry: dict[str, Any]) -> Any:
    return {
        "_type": "SECTION",
        "archetype_node_id": "openEHR-EHR-SECTION.adhoc.v1",
        "name": name("SYNTHETIC section"),
        "items": {"SYNTHETIC": entry},
    }


LOST = {
    "unsafe node id": _unsafe_node_id,
    "node id with a trailing space": _padded_node_id,
    "under a wrapper of unknown RM type": _wrapped,
    "under 70 SECTIONs": _under_deep_sections,
    "in a SECTION whose items are not a list": _section_with_malformed_items,
}


@pytest.mark.parametrize("damage", LOST.values(), ids=LOST.keys())
def test_an_entry_refused_in_the_content_is_reported_as_skipped(damage: Any) -> None:
    result = run(composition_of(damage(family_history_entry())))
    assert result.records == ()
    assert problems(result).count("entry_skipped") == 1


def test_a_refused_section_reports_each_entry_in_it() -> None:
    sections = load()["content"][0]
    sections["archetype_node_id"] = "SYNTHETIC bad id"
    result = run(composition_of(sections))
    assert result.records == ()
    assert problems(result).count("entry_skipped") == 3


# --- unnamed siblings that share a node id ---------------------------------------------


@pytest.mark.parametrize("unnamed", [None, name("")])
def test_an_unnamed_entry_among_siblings_with_its_node_id_is_skipped(unnamed: Any) -> None:
    first, second = load()["content"][0]["items"][:2]
    if unnamed is None:
        del second["name"]
    else:
        second["name"] = unnamed
    result = run(composition_of(first, second))
    (record,) = result.records
    assert record.provenance.entry_path.endswith(",'Blood pressure']")
    assert problems(result).count("unnamed_repeated_node") == 1
    assert problems(result).count("entry_skipped") == 1


def test_an_unnamed_node_among_siblings_with_its_node_id_is_not_read() -> None:
    entry = lab_entry()
    reference = run(composition_of(copy.deepcopy(entry))).records[0]
    items = lab_items(entry)
    analyte = copy.deepcopy(items[1])
    del analyte["name"]
    items.append(analyte)
    result = run(composition_of(entry))
    (record,) = result.records
    assert "unnamed_repeated_node" in problems(result)

    # The named sibling now carries a name predicate; its values are the same.
    def values(r: CanonicalRecord) -> list[Any]:
        return [(q.name, q.magnitude, q.units) for q in r.quantities] + [
            (c.terminology, c.code) for c in r.codes
        ]

    assert values(record) == values(reference)
    assert tiers(record) == {2}


# --- the invariant, under random damage ------------------------------------------------

JUNK: list[Any] = ["SYNTHETIC_UNKNOWN", "cluster", "party_related", "", " ", 5, None, [], {}]
RENAMES = ["SYNTHETIC", "subject", "links", "items", "data", "_type", "archetype_node_id"]
SCAN_EXCLUDED = {"subject", "links", "feeder_audit"}


def _dict_places(node: Any, prefix: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    found = [prefix] if isinstance(node, dict) else []
    if isinstance(node, dict):
        for key, value in node.items():
            found.extend(_dict_places(value, (*prefix, key)))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(_dict_places(value, (*prefix, index)))
    return found


def _at(document: Any, place: tuple[Any, ...]) -> Any:
    for key in place:
        document = document[key]
    return document


def _put(document: Any, place: tuple[Any, ...], value: Any) -> None:
    _at(document, place[:-1])[place[-1]] = value


@st.composite
def hereditary_fixture(draw: st.DrawFn) -> dict[str, Any]:
    kind = draw(st.sampled_from(["family history", "genomic cluster", "relative subject"]))
    if kind == "family history":
        entry = family_history_entry()
    elif kind == "relative subject":
        entry = relative_entry()
    else:
        entry = lab_entry()
        variant = take_variant(entry)
        lab_items(entry).append(nested(variant, draw(st.integers(min_value=0, max_value=80))))
    return entry


@st.composite
def damaged_hereditary(draw: st.DrawFn) -> dict[str, Any]:
    composition = composition_of(draw(hereditary_fixture()))
    for _ in range(draw(st.integers(min_value=1, max_value=4))):
        place = draw(st.sampled_from(_dict_places(composition["content"][0], ("content", 0))))
        node = _at(composition, place)
        operation = draw(st.sampled_from(["delete", "rename", "retype", "pad", "wrap", "deepen"]))
        if operation in ("wrap", "deepen"):
            if operation == "wrap":
                wrapper = {"_type": draw(st.sampled_from(JUNK)), "items": [node]}
                if draw(st.booleans()):
                    wrapper["archetype_node_id"] = "at0100"
            else:
                wrapper = nested(node, draw(st.integers(min_value=60, max_value=80)))
            _put(composition, place, wrapper)
            continue
        if not node:
            continue
        key = draw(st.sampled_from(sorted(node)))
        if operation == "delete":
            del node[key]
        elif operation == "rename":
            node[draw(st.sampled_from(RENAMES))] = node.pop(key)
        elif operation == "retype":
            node[key] = draw(st.sampled_from(JUNK))
        elif isinstance(node[key], str):
            node[key] = draw(st.sampled_from([" ", "\t"])) + node[key] + " "
    return composition


def _carries(node: Any, archetype_id: str, root: bool = True) -> bool:
    """Whether the archetype ID is still written in an entry, outside subject and links."""
    if isinstance(node, list):
        return any(_carries(item, archetype_id, root=False) for item in node)
    if not isinstance(node, dict):
        return False
    if not root:
        details = node.get("archetype_details")
        details_id = details.get("archetype_id") if isinstance(details, dict) else None
        details_value = details_id.get("value") if isinstance(details_id, dict) else None
        for marker in (node.get("archetype_node_id"), details_value):
            if isinstance(marker, str) and marker.strip() == archetype_id:
                return True
    return any(
        _carries(value, archetype_id, root=False)
        for key, value in node.items()
        if key not in SCAN_EXCLUDED
    )


def _hereditary(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    subject = entry.get("subject")
    return (
        entry.get("archetype_node_id") == FH
        or (isinstance(subject, dict) and subject.get("_type") == "PARTY_RELATED")
        or _carries(entry, GV)
    )


def _count_entries(node: Any) -> int:
    if isinstance(node, list):
        return sum(_count_entries(item) for item in node)
    if not isinstance(node, dict):
        return 0
    rm_type = node.get("_type")
    own = 1 if isinstance(rm_type, str) and rm_type in ENTRY_TYPES else 0
    return own + sum(_count_entries(value) for value in node.values())


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(damaged_hereditary())
def test_a_damaged_hereditary_entry_is_tier_2_only_or_skipped(composition: Any) -> None:
    """Every record of a damaged hereditary entry is Tier 2 only, or there is none.

    The two cases outside the invariant are the ones where the damage removed
    what makes the entry hereditary (then nothing can tell), and where it
    removed the ENTRY ``_type`` (then there is no entry to skip).
    """
    result = run(composition)
    entry = composition["content"][0]
    for record in result.records:
        if _hereditary(entry):
            assert tiers(record) == {2}, (record.contained_archetypes, problems(result))
    if not result.records and _count_entries(composition["content"]) > 0:
        assert "entry_skipped" in problems(result)
    skipped = problems(result).count("entry_skipped")
    assert len(result.records) + skipped <= _count_entries(composition["content"])
    assert all(isinstance(d, Diagnostic) for d in result.diagnostics)


def test_the_scan_of_a_refused_part_of_the_content_is_bounded() -> None:
    wrapper = _wrapped(family_history_entry())
    wrapper["SYNTHETIC filler"] = [0] * MAX_ENTRY_NODES
    result = run(composition_of(wrapper))
    assert result.records == ()
    assert "too_large" in problems(result)
