"""Synthetic compositions of the EHRbase test template, and a CDR double that answers AQL.

``minimal_composition`` writes a COMPOSITION of ``minimal_observation.en.v1``
(``third_party/ehrbase/test-templates``) in canonical JSON, in the shape
EHRbase 2.40.0 gives for that template's example (``GET
/definition/template/adl1.4/minimal_observation.en.v1/example``): one
OBSERVATION ``openEHR-EHR-OBSERVATION.minimal.v1`` per entry, each with one
ELEMENT at ``/data[at0001]/events[at0002]/data[at0003]/items[at0004]``. The
archetype IDs and node ids are the template's own; nothing is invented. The
template constrains the element to ``DV_TEXT``; EHRbase stores a
``DV_QUANTITY`` there all the same (``docs/openehr-client.md``, "Template
validation does not catch a wrong data value type"), which the flat AQL
tests use to put numbers into real compositions. The template models
nothing clinical, and every text here is a synthetic placeholder.

``FakeCdr`` answers the queries of ``ehr_strata.retrieval.aql_library`` over
compositions held in memory, as EHRbase answers them (the integration tests
run the same queries against EHRbase itself), and records every query.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from ehr_strata.canonical import entry_nodes
from ehr_strata.openehr import AqlColumn, AqlResult
from ehr_strata.retrieval.aql_library import COMPOSITIONS_OF_EHR, COMPOSITIONS_WITH_ENTRY

TEMPLATE_ID = "minimal_observation.en.v1"
COMPOSITION_ARCHETYPE = "openEHR-EHR-COMPOSITION.minimal.v1"
OBSERVATION = "openEHR-EHR-OBSERVATION.minimal.v1"
ELEMENT_NAME = "text"
"""Name of the template's one element, as the server's example writes it."""
ELEMENT_PATH = "/data[at0001]/events[at0002]/data[at0003]/items[at0004]/value"


def _code_phrase(terminology: str, code: str) -> dict[str, Any]:
    return {
        "_type": "CODE_PHRASE",
        "terminology_id": {"_type": "TERMINOLOGY_ID", "value": terminology},
        "code_string": code,
    }


def _date_time(value: str) -> dict[str, Any]:
    return {"_type": "DV_DATE_TIME", "value": value}


def text_value(value: str) -> dict[str, Any]:
    """A ``DV_TEXT``."""
    return {"_type": "DV_TEXT", "value": value}


def quantity_value(magnitude: float, units: str) -> dict[str, Any]:
    """A ``DV_QUANTITY`` with one decimal of precision."""
    return {"_type": "DV_QUANTITY", "magnitude": magnitude, "units": units, "precision": 1}


RELATIVE: dict[str, Any] = {
    "_type": "PARTY_RELATED",
    "name": "SYNTHETIC relative",
    "relationship": {
        "_type": "DV_CODED_TEXT",
        "value": "mother",
        "defining_code": _code_phrase("openehr", "10"),
    },
}
"""A relative as the subject of an entry; ``openehr`` code 10 is "mother" in
the openEHR terminology group "subject relationship", as used by
``tests/integration/test_flatten_roundtrip.py``."""


@dataclass(frozen=True)
class MinimalEntry:
    """One OBSERVATION of the test template: its name, element value and subject."""

    name: str
    value: Mapping[str, Any]
    time: str
    """The event time, ISO 8601 with an offset."""
    relative: bool = False


def _observation(entry: MinimalEntry) -> dict[str, Any]:
    return {
        "_type": "OBSERVATION",
        "name": text_value(entry.name),
        "archetype_details": {
            "archetype_id": {"value": OBSERVATION},
            "rm_version": "1.0.4",
        },
        "language": _code_phrase("ISO_639-1", "en"),
        "encoding": _code_phrase("IANA_character-sets", "UTF-8"),
        "subject": copy.deepcopy(RELATIVE) if entry.relative else {"_type": "PARTY_SELF"},
        "data": {
            "name": text_value("Event Series"),
            "origin": _date_time(entry.time),
            "events": [
                {
                    "_type": "POINT_EVENT",
                    "name": text_value("Any event"),
                    "time": _date_time(entry.time),
                    "data": {
                        "_type": "ITEM_TREE",
                        "name": text_value("Tree"),
                        "items": [
                            {
                                "_type": "ELEMENT",
                                "name": text_value(ELEMENT_NAME),
                                "value": dict(entry.value),
                                "archetype_node_id": "at0004",
                            }
                        ],
                        "archetype_node_id": "at0003",
                    },
                    "archetype_node_id": "at0002",
                }
            ],
            "archetype_node_id": "at0001",
        },
        "archetype_node_id": OBSERVATION,
    }


def minimal_composition(
    entries: Sequence[MinimalEntry], *, start_time: str, uid: str | None = None
) -> dict[str, Any]:
    """Return a COMPOSITION of the test template with ``entries`` as its content.

    ``uid`` is set as EHRbase sets it on a stored composition; leave it out
    for a composition to be committed.
    """
    composition: dict[str, Any] = {
        "_type": "COMPOSITION",
        "name": text_value("Minimal"),
        "archetype_details": {
            "archetype_id": {"value": COMPOSITION_ARCHETYPE},
            "template_id": {"value": TEMPLATE_ID},
            "rm_version": "1.0.4",
        },
        "language": _code_phrase("ISO_639-1", "en"),
        "territory": _code_phrase("ISO_3166-1", "GB"),
        "category": {
            "_type": "DV_CODED_TEXT",
            "value": "event",
            "defining_code": _code_phrase("openehr", "433"),
        },
        "composer": {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC composer"},
        "context": {
            "_type": "EVENT_CONTEXT",
            "start_time": _date_time(start_time),
            "setting": {
                "_type": "DV_CODED_TEXT",
                "value": "home",
                "defining_code": _code_phrase("openehr", "225"),
            },
        },
        "content": [_observation(entry) for entry in entries],
        "archetype_node_id": COMPOSITION_ARCHETYPE,
    }
    if uid is not None:
        composition["uid"] = {"_type": "OBJECT_VERSION_ID", "value": uid}
    return composition


# --- a CDR in memory -------------------------------------------------------------


@dataclass(frozen=True)
class StoredComposition:
    """One composition version as the CDR holds it."""

    ehr_id: UUID
    uid: str
    time_committed: datetime
    body: Mapping[str, Any]

    def archetypes(self) -> set[str]:
        """The archetype IDs of the entries in the composition."""
        try:
            nodes = entry_nodes(self.body)
        except ValueError:
            return set()
        return {str(node.get("archetype_node_id")) for _, node in nodes}

    def row(self) -> tuple[Any, ...]:
        """The row the library's queries give for it: EHR, UID, commit time, composition."""
        committed = self.time_committed.isoformat().replace("+00:00", "Z")
        return (
            str(self.ehr_id),
            self.uid,
            {"_type": "DV_DATE_TIME", "value": committed},
            copy.deepcopy(self.body),
        )


COLUMNS = (
    AqlColumn(name="ehr_id", path="e/ehr_id/value"),
    AqlColumn(name="uid", path="c/uid/value"),
    AqlColumn(name="committed", path="v/commit_audit/time_committed"),
    AqlColumn(name="composition", path="c"),
)
"""The columns of the library's queries, as EHRbase names them."""


@dataclass
class FakeCdr:
    """Answers the flat AQL library's queries over ``compositions``; records each query.

    Rows come in the order of the queries' ``ORDER BY``: commit time, then
    UID. They are served page by page as ``OpenEhrClient.query_all`` reads
    them (``offset`` and ``fetch``, until a page is short), and every page
    is recorded in ``pages`` as ``(offset, fetch)``. Any other query fails
    the test.
    """

    compositions: Sequence[StoredComposition]
    queries: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    pages: list[tuple[int, int]] = field(default_factory=list)

    async def query_all(
        self,
        q: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        page_size: int = 1000,
    ) -> AqlResult:
        """Run one of the library's queries; see ``OpenEhrClient.query_all``."""
        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        params = dict(parameters or {})
        self.queries.append((q, params))
        stored = sorted(self.compositions, key=lambda s: (s.time_committed, s.uid))
        chosen = [s for s in stored if str(s.ehr_id) == params["ehr_id"]]
        if q == COMPOSITIONS_WITH_ENTRY.text:
            chosen = [s for s in chosen if params["archetype_id"] in s.archetypes()]
        elif q != COMPOSITIONS_OF_EHR.text:
            raise AssertionError(f"not a query of the library: {q!r}")
        rows: list[tuple[Any, ...]] = []
        offset = 0
        while True:
            self.pages.append((offset, page_size))
            page = [s.row() for s in chosen[offset : offset + page_size]]
            rows.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return AqlResult(columns=COLUMNS, rows=tuple(rows))


__all__ = [
    "COLUMNS",
    "ELEMENT_NAME",
    "ELEMENT_PATH",
    "OBSERVATION",
    "RELATIVE",
    "TEMPLATE_ID",
    "FakeCdr",
    "MinimalEntry",
    "StoredComposition",
    "minimal_composition",
    "quantity_value",
    "text_value",
]
