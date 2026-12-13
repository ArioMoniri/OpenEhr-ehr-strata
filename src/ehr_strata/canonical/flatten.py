"""Composition to canonical records: one record per ENTRY (SPEC section 5, step 3).

:func:`flatten` walks a composition in openEHR canonical JSON, as EHRbase
returns it, and builds one :class:`~ehr_strata.contracts.CanonicalRecord` for
every OBSERVATION, EVALUATION, INSTRUCTION, ACTION and ADMIN_ENTRY in it,
however deep it sits in SECTIONs. It is pure: it does no I/O and reads nothing
but its arguments and the extraction map; fetching the composition is the
caller's job.

The walk is generic. It follows every attribute whose value is an archetyped
node (one with ``archetype_node_id``), whatever the archetype, and reads data
values by the ``_type`` written in the JSON, never by the template. What
depends on an archetype (qualifier keys, the entry time of an evaluation) is
data in ``extraction.yaml``. Whatever cannot be read is skipped and reported
in :attr:`FlattenResult.diagnostics`; the function does not raise on any
JSON-shaped input.

What decides Tier 2 fails closed (CLAUDE.md rule 6): the archetype IDs inside
an entry are collected by a scan of the whole entry that does not depend on
the structure the walk understands, and an entry whose own archetype or
subject cannot be read gives no record. Decisions are in ADR-0021.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from typing import Any, Final, Literal, cast
from uuid import UUID

from pydantic import ValidationError

from ehr_strata.canonical.diagnostics import Diagnostic
from ehr_strata.canonical.extraction import ExtractionMap, default_extraction_map
from ehr_strata.canonical.paths import (
    is_node_code,
    is_safe_node_id,
    record_id_for,
    step,
    versioned_object_id,
)
from ehr_strata.canonical.times import ParsedTime, parse_date_time
from ehr_strata.canonical.values import Collected, code_phrase, coded, collect_element_value
from ehr_strata.contracts import CanonicalRecord, Coded, Provenance, RmLink
from ehr_strata.contracts.records import ensure_aware

RmType = Literal["OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"]
Category = Literal["event", "persistent", "episodic"]

ENTRY_TYPES: Final = frozenset(
    {"OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"}
)

# openEHR terminology, group "composition category" (specifications-TERM,
# computable/XML/en/openehr_terminology.xml): 431 persistent, 433 event,
# 451 episodic.
_CATEGORIES: Final[Mapping[str, Category]] = {
    "431": "persistent",
    "433": "event",
    "451": "episodic",
}

# Archetyped RM classes below an ENTRY that the walk descends into.
_STRUCTURE_TYPES: Final = frozenset(
    {
        "HISTORY",
        "EVENT",
        "POINT_EVENT",
        "INTERVAL_EVENT",
        "ITEM_TREE",
        "ITEM_LIST",
        "ITEM_SINGLE",
        "ITEM_TABLE",
        "CLUSTER",
        "ELEMENT",
        "ACTIVITY",
        "ISM_TRANSITION",
        "INSTRUCTION_DETAILS",
    }
)
# RM classes without a node id that can hold archetyped nodes.
_UNARCHETYPED_CONTAINERS: Final = frozenset({"ISM_TRANSITION", "INSTRUCTION_DETAILS"})
# RM classes that are attribute values, not structure: never walked, never reported.
_SUPPORT_TYPES: Final = frozenset(
    {
        "CODE_PHRASE",
        "TERMINOLOGY_ID",
        "TERM_MAPPING",
        "OBJECT_REF",
        "PARTY_REF",
        "LOCATABLE_REF",
        "HIER_OBJECT_ID",
        "OBJECT_VERSION_ID",
        "GENERIC_ID",
        "ARCHETYPE_ID",
        "TEMPLATE_ID",
        "PARTY_SELF",
        "PARTY_IDENTIFIED",
        "PARTY_RELATED",
        "PARTICIPATION",
        "AUDIT_DETAILS",
        "FEEDER_AUDIT",
        "FEEDER_AUDIT_DETAILS",
        "ARCHETYPED",
        "LINK",
    }
)
# Attributes of a node that are not its children.
_NOT_CHILDREN: Final = frozenset(
    {
        "_type",
        "archetype_node_id",
        "name",
        "uid",
        "archetype_details",
        "links",
        "feeder_audit",
        "language",
        "encoding",
        "subject",
        "provider",
        "other_participations",
        "workflow_id",
        "guideline_id",
        "null_flavour",
        "null_reason",
    }
)
_PARTY_TYPES: Final = frozenset({"PARTY_SELF", "PARTY_IDENTIFIED", "PARTY_RELATED"})

MAX_DEPTH: Final = 64
"""How deep the walk goes (SECTIONs, then nodes inside an entry). Beyond it a
subtree is skipped and reported as ``too_deep``; real compositions are far
shallower, and the limit keeps a hostile document from exhausting the stack."""

MAX_ENTRY_NODES: Final = 100_000
"""How many JSON values the scans of one entry, or of one refused part of the
content, visit. The scans are iterative and have no depth limit; this bounds
their time. An entry beyond it is skipped (``too_large``)."""

# Attributes the archetype scan of an entry leaves out: the subject is a party,
# links point elsewhere, and the feeder audit describes where the data came
# from, not what the entry holds.
_SCAN_EXCLUDED: Final = frozenset({"subject", "links", "feeder_audit"})

# Step of a node that shares its node id with a sibling but has no name: no
# AQL predicate can tell it from them (ADR-0021). Steps always start with "/".
_UNNAMED: Final = ""


@dataclass(frozen=True, slots=True)
class FlattenResult:
    """The records of one composition and what could not be read in it."""

    records: tuple[CanonicalRecord, ...]
    """One per ENTRY that could be read, in document order."""
    diagnostics: tuple[Diagnostic, ...]
    """Those of the content first, then those of each entry in document order.
    Every ENTRY in the content without a record has an ``entry_skipped``."""


@dataclass(slots=True)
class _Found:
    """An ENTRY found in the content, before its path is final."""

    node: Mapping[str, Any]
    rm_type: RmType
    aql_path: str


@dataclass(slots=True)
class _Composition:
    """What every record of a composition shares."""

    uid: str | None
    template_id: str | None
    category: Category | None
    start: ParsedTime | None
    start_text: str | None
    default_offset: tzinfo
    links: tuple[RmLink, ...]


@dataclass(slots=True)
class _EntryState:
    """What the walk of one entry collects besides values."""

    collected: Collected
    extraction: ExtractionMap
    entry_archetype: str
    qualifiers: dict[str, str] = field(default_factory=dict)
    entry_time_texts: list[str] = field(default_factory=list)


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _type_of(node: Mapping[str, Any]) -> str | None:
    """Return the node's ``_type``: ``None`` if absent, ``""`` if it is not a string."""
    rm_type = node.get("_type")
    if rm_type is None or isinstance(rm_type, str):
        return rm_type
    return ""


def _name(node: Mapping[str, Any]) -> str | None:
    name = node.get("name")
    if isinstance(name, Mapping):
        value = name.get("value")
        if isinstance(value, str) and value:
            return value
    return None


def _value_at(node: Mapping[str, Any], *keys: str) -> object:
    current: object = node
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _archetype_ids(node: Mapping[str, Any]) -> set[str]:
    """Return the archetype IDs a node declares: its node id if that is one, and its details."""
    found = set()
    node_id = node.get("archetype_node_id")
    if isinstance(node_id, str) and node_id and not is_node_code(node_id):
        found.add(node_id)
    details_id = _value_at(node, "archetype_details", "archetype_id", "value")
    if isinstance(details_id, str) and details_id:
        found.add(details_id)
    return found


def _sibling_steps(attribute: str, items: Sequence[object]) -> list[str | None]:
    """Return the path step of each item of a list attribute, ``None`` for unusable items.

    The name predicate is added when the node id occurs more than once among
    the siblings (ADR-0021). Such an item without a name gets ``_UNNAMED``.
    """
    ids = [
        item.get("archetype_node_id")
        if isinstance(item, Mapping) and is_safe_node_id(item.get("archetype_node_id"))
        else None
        for item in items
    ]
    counts = Counter(node_id for node_id in ids if node_id is not None)
    steps: list[str | None] = []
    for item, node_id in zip(items, ids, strict=True):
        if node_id is None:
            steps.append(None)
            continue
        assert isinstance(item, Mapping)
        name = _name(item) if counts[node_id] > 1 else None
        if counts[node_id] > 1 and name is None:
            steps.append(_UNNAMED)
            continue
        steps.append(step(attribute, cast(str, node_id), name))
    return steps


# --- the composition ------------------------------------------------------------


def _composition_facts(
    composition: Mapping[str, Any],
    composition_uid: str | None,
    report: list[Diagnostic],
) -> _Composition:
    uid = _str(_value_at(composition, "uid", "value"))
    try:
        if uid is not None:
            versioned_object_id(uid)
    except ValueError:
        uid = None
    if uid is None and composition_uid is not None:
        try:
            versioned_object_id(composition_uid)
            uid = composition_uid
        except ValueError:
            uid = None
    if uid is None:
        report.append(Diagnostic(path="/", problem="no_composition_uid"))

    template_id = _str(_value_at(composition, "archetype_details", "template_id", "value"))
    if not template_id:
        template_id = None
        report.append(Diagnostic(path="/", problem="no_template_id"))

    category = None
    terminology = _value_at(composition, "category", "defining_code", "terminology_id", "value")
    code = _value_at(composition, "category", "defining_code", "code_string")
    if terminology == "openehr" and isinstance(code, str):
        category = _CATEGORIES.get(code)
    if category is None:
        report.append(Diagnostic(path="/category", problem="unknown_composition_category"))

    start_text = _str(_value_at(composition, "context", "start_time", "value"))
    start = parse_date_time(start_text) if start_text is not None else None
    if start_text is not None and start is None:
        report.append(Diagnostic(path="/context/start_time", problem="invalid_time"))
    default_offset = start.value.tzinfo if start is not None and start.has_offset else UTC
    assert default_offset is not None

    return _Composition(
        uid=uid,
        template_id=template_id,
        category=category,
        start=start,
        start_text=start_text,
        default_offset=default_offset,
        links=_links(composition.get("links"), "/links", report),
    )


def _links(value: object, path: str, report: list[Diagnostic]) -> tuple[RmLink, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        report.append(Diagnostic(path=path, problem="malformed_link"))
        return ()
    links = []
    for link in value:
        target = _str(_value_at(link, "target", "value")) if isinstance(link, Mapping) else None
        if not target:
            report.append(Diagnostic(path=path, problem="malformed_link"))
            continue
        assert isinstance(link, Mapping)
        links.append(
            RmLink(
                meaning=_str(_value_at(link, "meaning", "value")) or "",
                type=_str(_value_at(link, "type", "value")) or "",
                target=target,
            )
        )
    return tuple(links)


def _find_entries(
    items: object, attribute: str, parent: str, depth: int, report: list[Diagnostic]
) -> list[_Found]:
    """Return the ENTRYs in a ``content`` or SECTION ``items`` list, in document order."""
    where = f"{parent}/{attribute}"
    if items is None:
        return []
    if not isinstance(items, list):
        report.append(Diagnostic(path=where, problem="malformed_structure"))
        _report_lost_entries(items, where, report)
        return []
    if depth > MAX_DEPTH:
        report.append(Diagnostic(path=where, problem="too_deep"))
        _report_lost_entries(items, where, report)
        return []
    found: list[_Found] = []
    for item, item_step in zip(items, _sibling_steps(attribute, items), strict=True):
        if item_step == _UNNAMED:
            report.append(Diagnostic(path=where, problem="unnamed_repeated_node"))
            _report_lost_entries(item, where, report)
            continue
        if item_step is None or not isinstance(item, Mapping):
            report.append(Diagnostic(path=where, problem="malformed_structure"))
            _report_lost_entries(item, where, report)
            continue
        path = parent + item_step
        rm_type = _type_of(item)
        if rm_type in ENTRY_TYPES:
            found.append(_Found(node=item, rm_type=cast(RmType, rm_type), aql_path=path))
        elif rm_type == "SECTION":
            found.extend(_find_entries(item.get("items"), "items", path, depth + 1, report))
        else:
            report.append(Diagnostic(path=path, problem="unknown_structure"))
            _report_lost_entries(item, path, report)
    return found


def _report_lost_entries(value: object, path: str, report: list[Diagnostic]) -> None:
    """Report ``entry_skipped`` at ``path`` for every ENTRY in a part of the content not read.

    An ENTRY is a JSON object whose ``_type`` names an ENTRY class, at any
    depth. The scan is iterative and visits at most :data:`MAX_ENTRY_NODES`
    values; beyond that it reports ``too_large`` and stops.
    """
    stack = [value]
    visited = 0
    while stack:
        current = stack.pop()
        visited += 1
        if visited > MAX_ENTRY_NODES:
            report.append(Diagnostic(path=path, problem="too_large"))
            return
        if isinstance(current, Mapping):
            if _type_of(current) in ENTRY_TYPES:
                report.append(Diagnostic(path=path, problem="entry_skipped"))
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def _final_paths(found: list[_Found]) -> list[str]:
    """Append ``#<n>`` to every AQL path that more than one entry shares (ADR-0021)."""
    totals = Counter(entry.aql_path for entry in found)
    seen: Counter[str] = Counter()
    paths = []
    for entry in found:
        seen[entry.aql_path] += 1
        if totals[entry.aql_path] > 1:
            paths.append(f"{entry.aql_path}#{seen[entry.aql_path]}")
        else:
            paths.append(entry.aql_path)
    return paths


def _enumerate(
    composition: Mapping[str, Any], report: list[Diagnostic]
) -> list[tuple[_Found, str]]:
    """Return every ENTRY of the content with its final entry path, in document order.

    The one enumeration of entries and paths: :func:`flatten` builds its
    records from it and ``resolve.py`` reads entries back by it (ADR-0021).
    """
    found = _find_entries(composition.get("content"), "content", "", 0, report)
    return list(zip(found, _final_paths(found), strict=True))


# --- inside an entry --------------------------------------------------------------


def _is_element(node: Mapping[str, Any]) -> bool:
    if node.get("_type") == "ELEMENT":
        return True
    # EHRbase leaves out "_type" where the RM implies it (it does so for
    # HISTORY); an untyped node with a data value and no children is an ELEMENT.
    value = node.get("value")
    return (
        node.get("_type") is None
        and isinstance(value, Mapping)
        and isinstance(value.get("_type"), str)
        and str(value.get("_type")).startswith("DV_")
        and "items" not in node
    )


def _read_qualifier(
    state: _EntryState, root: str, node_path: str, value: object, path: str
) -> None:
    source = state.extraction.qualifier_at(root, node_path)
    if source is None:
        return
    found: str | None = None
    if source.value == "code":
        if isinstance(value, Mapping) and value.get("_type") == "DV_CODED_TEXT":
            code = code_phrase(value.get("defining_code"), path, None)
            if code is not None and code.terminology == "local" and code.code.strip():
                found = code.code
    elif isinstance(value, Mapping) and value.get("_type") in (
        "DV_DATE_TIME",
        "DV_DATE",
        "DV_TEXT",
    ):
        text = value.get("value")
        if isinstance(text, str) and text.strip():
            found = text
    if found is None:
        return
    earlier = state.qualifiers.setdefault(source.key, found)
    if earlier != found:
        state.collected.report(path, "conflicting_qualifier")


def _element(
    state: _EntryState, node: Mapping[str, Any], path: str, root: str, node_path: str
) -> None:
    name = _name(node) or cast(str, node.get("archetype_node_id"))
    name_code = coded(node.get("name"), f"{path}/name")
    value = node.get("value")
    if value is None:
        # No value: absent, or a null flavour. Nothing to read.
        return
    value_path = f"{path}/value"
    collect_element_value(value, name, name_code, value_path, state.collected)
    _read_qualifier(state, root, node_path, value, value_path)
    if root == state.entry_archetype and state.extraction.is_entry_time(root, node_path):
        text = value.get("value") if isinstance(value, Mapping) else None
        is_date = isinstance(value, Mapping) and value.get("_type") in ("DV_DATE_TIME", "DV_DATE")
        if is_date and isinstance(text, str):
            state.entry_time_texts.append(text)


def _walk(
    state: _EntryState,
    node: Mapping[str, Any],
    path: str,
    root: str,
    node_path: str,
    depth: int,
) -> None:
    """Walk the children of ``node``; ``root`` is the archetype of the nearest archetype root.

    ``path`` is the path from the entry with name predicates, ``node_path`` the
    path from ``root`` with node ids only (what the extraction map matches).
    """
    if depth > MAX_DEPTH:
        state.collected.report(path, "too_deep")
        return
    for attribute, value in node.items():
        if attribute in _NOT_CHILDREN or not isinstance(value, Mapping | list):
            continue
        if isinstance(value, list):
            items: Sequence[object] = value
            steps = _sibling_steps(attribute, items)
        else:
            items = [value]
            steps = [
                step(attribute, cast(str, value.get("archetype_node_id")))
                if is_safe_node_id(value.get("archetype_node_id"))
                else None
            ]
        for child, child_step in zip(items, steps, strict=True):
            if child_step == _UNNAMED:
                state.collected.report(f"{path}/{attribute}", "unnamed_repeated_node")
                continue
            _child(state, attribute, child, child_step, path, root, node_path, depth)


def _child(
    state: _EntryState,
    attribute: str,
    child: object,
    child_step: str | None,
    path: str,
    root: str,
    node_path: str,
    depth: int,
) -> None:
    where = f"{path}/{attribute}"
    if not isinstance(child, Mapping):
        state.collected.report(where, "malformed_structure")
        return
    rm_type = _type_of(child)
    node_id = child.get("archetype_node_id")
    if node_id is None:
        # Not archetyped: an attribute value (a data value, a party, an ID),
        # or one of the few RM containers without a node id.
        if rm_type is None or rm_type in _UNARCHETYPED_CONTAINERS:
            _walk(state, child, where, root, f"{node_path}/{attribute}", depth + 1)
        elif not (
            isinstance(rm_type, str) and (rm_type.startswith("DV_") or rm_type in _SUPPORT_TYPES)
        ):
            state.collected.report(where, "unknown_structure")
        return
    if child_step is None:
        state.collected.report(where, "malformed_structure")
        return
    child_path = path + child_step
    if rm_type is not None and rm_type not in _STRUCTURE_TYPES:
        state.collected.report(child_path, "unknown_structure")
        return
    archetypes = _archetype_ids(child)
    if archetypes:
        child_root = node_id if not is_node_code(cast(str, node_id)) else min(archetypes)
        child_node_path = ""
    else:
        child_root = root
        child_node_path = node_path + step(attribute, cast(str, node_id))
    if _is_element(child):
        _element(state, child, child_path, child_root, child_node_path)
    else:
        _walk(state, child, child_path, child_root, child_node_path, depth + 1)


# --- times and subject ----------------------------------------------------------------


def _parse(text: object, offset: tzinfo) -> ParsedTime | None:
    return parse_date_time(text, offset) if isinstance(text, str) else None


def _rm_time(
    entry: _Found, entry_path: str, offset: tzinfo, report: list[Diagnostic]
) -> tuple[ParsedTime, str] | None:
    """Return the time the RM gives an observation (earliest event) or action, with its text.

    A time that cannot be read is reported at ``<entry path>/data/events/time``
    (observation), ``<entry path>/data/origin`` or ``<entry path>/time`` (action).
    """
    candidates: list[tuple[str, object]] = []
    if entry.rm_type == "OBSERVATION":
        events = _value_at(entry.node, "data", "events")
        if isinstance(events, list):
            candidates = [
                ("/data/events/time", _value_at(event, "time", "value"))
                for event in events
                if _value_at(event, "time", "value") is not None
            ]
        origin = _value_at(entry.node, "data", "origin", "value")
        if not candidates and origin is not None:
            candidates.append(("/data/origin", origin))
    elif entry.rm_type == "ACTION":
        text = _value_at(entry.node, "time", "value")
        if text is not None:
            candidates.append(("/time", text))
    best: tuple[ParsedTime, str] | None = None
    for where, text in candidates:
        parsed = _parse(text, offset)
        if parsed is None or not isinstance(text, str):
            report.append(Diagnostic(path=entry_path + where, problem="invalid_time"))
            continue
        if best is None or parsed.value < best[0].value:
            best = (parsed, text)
    return best


def _subject(
    node: Mapping[str, Any], entry_path: str, report: list[Diagnostic]
) -> tuple[bool, Coded | None] | None:
    """Return whether the subject is a relative and the relationship, or ``None``.

    ``None`` (reported as ``unknown_subject``) for a subject that is not an
    object with ``_type`` PARTY_SELF, PARTY_IDENTIFIED or PARTY_RELATED: such
    a subject may be a relative, so no record is built (fail closed, rule 6).
    """
    subject = node.get("subject")
    rm_type = _type_of(subject) if isinstance(subject, Mapping) else None
    if rm_type not in _PARTY_TYPES:
        report.append(Diagnostic(path=f"{entry_path}/subject", problem="unknown_subject"))
        return None
    if rm_type != "PARTY_RELATED":
        return False, None
    assert isinstance(subject, Mapping)
    return True, coded(subject.get("relationship"), "/subject/relationship")


def _entry_archetype(node: Mapping[str, Any], entry_path: str, report: list[Diagnostic]) -> bool:
    """Whether the entry names its archetype clearly; reported as ``inconsistent_entry_archetype``.

    The node id must be an archetype ID, not a node code, and equal the
    archetype ID in ``archetype_details`` if the entry has that attribute.
    """
    node_id = cast(str, node["archetype_node_id"])
    clear = not is_node_code(node_id)
    if clear and node.get("archetype_details") is not None:
        clear = _value_at(node, "archetype_details", "archetype_id", "value") == node_id
    if not clear:
        report.append(Diagnostic(path=entry_path, problem="inconsistent_entry_archetype"))
    return clear


def _contained_archetypes(
    node: Mapping[str, Any], entry_path: str, report: list[Diagnostic]
) -> set[str] | None:
    """Return the archetype IDs written anywhere inside an entry, or ``None`` if it is too large.

    The scan does not depend on the RM structure the walk follows: it visits
    every JSON value below the entry except under ``subject``, ``links`` and
    ``feeder_audit``, and takes every ``archetype_node_id`` that is not a node
    code and every ``archetype_details/archetype_id/value``. So a subtree the
    walk skips (unknown type, no node id, too deep) still counts (rule 6). An
    ID with surrounding white space is trimmed and reported as
    ``untrimmed_archetype_id``. The entry's own archetype is not included.
    """
    found: set[str] = set()
    stack: list[tuple[object, str]] = [
        (value, f"/{key}") for key, value in node.items() if key not in _SCAN_EXCLUDED
    ]
    stack.reverse()
    visited = 0
    while stack:
        value, path = stack.pop()
        visited += 1
        if visited > MAX_ENTRY_NODES:
            report.append(Diagnostic(path=entry_path, problem="too_large"))
            return None
        if isinstance(value, list):
            stack.extend((item, path) for item in reversed(value))
            continue
        if not isinstance(value, Mapping):
            continue
        markers = (
            ("/archetype_node_id", value.get("archetype_node_id")),
            (
                "/archetype_details/archetype_id/value",
                _value_at(value, "archetype_details", "archetype_id", "value"),
            ),
        )
        for where, marker in markers:
            if not isinstance(marker, str):
                continue
            trimmed = marker.strip()
            if trimmed != marker:
                report.append(
                    Diagnostic(path=entry_path + path + where, problem="untrimmed_archetype_id")
                )
            if trimmed and not is_node_code(trimmed):
                found.add(trimmed)
        children = [
            (child, f"{path}/{key}") for key, child in value.items() if key not in _SCAN_EXCLUDED
        ]
        stack.extend(reversed(children))
    return found


# --- one record --------------------------------------------------------------------


def _record(
    entry: _Found,
    entry_path: str,
    facts: _Composition,
    *,
    ehr_id: UUID,
    time_committed: datetime,
    folder_paths: tuple[str, ...],
    extraction: ExtractionMap,
    report: list[Diagnostic],
) -> CanonicalRecord | None:
    node = entry.node
    archetype = cast(str, node["archetype_node_id"])
    # What decides Tier 2 is read first, and an entry where it cannot be read
    # gives no record (rule 6, ADR-0021).
    if not _entry_archetype(node, entry_path, report):
        return None
    subject = _subject(node, entry_path, report)
    if subject is None:
        return None
    subject_is_relative, relationship = subject
    contained = _contained_archetypes(node, entry_path, report)
    if contained is None:
        return None
    state = _EntryState(
        collected=Collected(entry_path=entry_path),
        extraction=extraction,
        entry_archetype=archetype,
    )
    _walk(state, node, "", archetype, "", 0)
    report.extend(state.collected.diagnostics)
    links = _links(node.get("links"), f"{entry_path}/links", report) + facts.links

    text_items = list(state.collected.text_items)
    offset = facts.default_offset
    entry_time: datetime | None = None
    for text in state.entry_time_texts:
        parsed = _parse(text, offset)
        if parsed is not None:
            entry_time = parsed.value
            break
    if entry_time is None:
        rm_time = _rm_time(entry, entry_path, offset, report)
        if rm_time is not None:
            entry_time = rm_time[0].value
            if rm_time[0].completed:
                text_items.append(("entry_time", rm_time[1]))
    if entry_time is None and facts.start is not None:
        entry_time = facts.start.value
    if facts.start is not None and facts.start.completed and facts.start_text is not None:
        text_items.append(("composition_start", facts.start_text))

    if facts.uid is None or facts.template_id is None or facts.category is None:
        return None
    try:
        return CanonicalRecord(
            record_id=record_id_for(facts.uid, entry_path),
            provenance=Provenance(
                ehr_id=ehr_id,
                composition_uid=facts.uid,
                entry_path=entry_path,
                template_id=facts.template_id,
                archetype_node_id=archetype,
                time_committed=time_committed,
            ),
            rm_type=entry.rm_type,
            composition_category=facts.category,
            composition_start=facts.start.value if facts.start is not None else None,
            entry_time=entry_time,
            subject_is_relative=subject_is_relative,
            relationship=relationship if subject_is_relative else None,
            name=_name(node) or archetype,
            codes=tuple(state.collected.codes),
            quantities=tuple(state.collected.quantities),
            text_items=tuple(text_items),
            qualifiers=state.qualifiers,
            contained_archetypes=tuple(sorted(contained)),
            links=links,
            folder_paths=folder_paths,
        )
    except (ValidationError, ValueError):
        report.append(Diagnostic(path=entry_path, problem="invalid_record"))
        return None


def flatten(
    composition: object,
    *,
    ehr_id: UUID,
    time_committed: datetime,
    folder_paths: Sequence[str] = (),
    composition_uid: str | None = None,
    extraction: ExtractionMap | None = None,
) -> FlattenResult:
    """Flatten one composition into one record per ENTRY.

    Args:
        composition: the composition as parsed canonical JSON (``dict``).
            Anything else gives no records and a ``not_a_composition``
            diagnostic.
        ehr_id: the EHR the composition belongs to; canonical JSON does not
            carry it.
        time_committed: when this version was committed (from the version's
            commit audit or AQL over ``VERSION``); must be timezone-aware.
        folder_paths: the FOLDER paths that reference the composition, found
            by the caller in the EHR's directory.
        composition_uid: the version UID, used only if the composition has no
            valid ``uid`` of its own.
        extraction: the qualifier and entry-time sources; the shipped
            ``extraction.yaml`` by default.

    Returns:
        The records in document order and the diagnostics. Never raises for
        the content of ``composition``.

    Raises:
        ValueError: if ``time_committed`` is naive (a caller error, not data).
    """
    ensure_aware(time_committed)
    extraction = default_extraction_map() if extraction is None else extraction
    report: list[Diagnostic] = []
    if not isinstance(composition, Mapping) or composition.get("_type") != "COMPOSITION":
        return FlattenResult(records=(), diagnostics=(Diagnostic("/", "not_a_composition"),))
    facts = _composition_facts(composition, composition_uid, report)
    records = []
    folders = tuple(folder_paths)
    for entry, entry_path in _enumerate(composition, report):
        record = _record(
            entry,
            entry_path,
            facts,
            ehr_id=ehr_id,
            time_committed=time_committed,
            folder_paths=folders,
            extraction=extraction,
            report=report,
        )
        if record is None:
            report.append(Diagnostic(path=entry_path, problem="entry_skipped"))
        else:
            records.append(record)
    return FlattenResult(records=tuple(records), diagnostics=tuple(report))
