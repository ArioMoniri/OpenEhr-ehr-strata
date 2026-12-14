"""Synthetic compositions for the tests of the link builder (issue 31).

Every composition has the shape of EHRbase's example for its test template
``minimal_observation.en.v1`` (``third_party/ehrbase/test-templates/``): one
COMPOSITION of category ``event`` holding OBSERVATIONs of the EHRbase test
archetype ``openEHR-EHR-OBSERVATION.minimal.v1`` with one ELEMENT (``at0004``).
That archetype is not in the rule file's ``known_archetypes``, so a recent
entry is in Tier 0 (rule ``UNKNOWN-ARCHETYPE-RECENT``) and an entry whose
subject is a relative is in Tier 2 (rule ``T2-RELATIVE-SUBJECT``); other tiers
come from clinician overrides in the tests. Every free text is an obviously
synthetic marker, the only code used is ``SNOMED-CT`` ``38341003`` (the code
of the client's own integration tests) or one of the test's own ``LOCAL-TEST``
codes, and nothing here is patient data.

``unit_base()`` is a hand-written composition of that shape for the unit tests;
the integration and golden tests start from the server's own example
(``OpenEhrClient.get_template_example``) instead, so what EHRbase stores is
what the tests send.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

TEMPLATE_ID = "minimal_observation.en.v1"
OBSERVATION = "openEHR-EHR-OBSERVATION.minimal.v1"
EVENT_TIME = "2026-11-30T08:00:00Z"
SNOMED = "SNOMED-CT"
TEST_TERMINOLOGY = "LOCAL-TEST"
MOTHER = ("openehr", "10")
"""The openEHR terminology's relationship code for a mother."""


@dataclass(frozen=True)
class Spec:
    """One entry: its name, an optional coded value, a relative subject, LINKs."""

    name: str
    code: tuple[str, str] | None = None
    relative: bool = False
    links: tuple[str, ...] = ()
    """Targets of LINKs on the entry, as DV_EHR_URI values."""
    text: str = field(default_factory=lambda: f"SYNTHETIC-{uuid.uuid4().hex[:12]}")


def entry_path(name: str | None) -> str:
    """The flattener's path of the entry called ``name`` (ADR-0021).

    The flattener names an entry in its path only when its composition has
    another entry of the same archetype: give ``None`` for the only entry.
    """
    if name is None:
        return f"/content[{OBSERVATION}]"
    return f"/content[{OBSERVATION},'{name}']"


def link_target(ehr_id: uuid.UUID | str, object_id: uuid.UUID | str, name: str | None) -> str:
    """An absolute LINK target to entry ``name``, with the path percent-encoded (ADR-0020)."""
    return f"ehr:/{ehr_id}/compositions/{object_id}" + quote(entry_path(name), safe="/")


def _coded(text: str, terminology: str, code: str) -> dict[str, Any]:
    return {
        "_type": "DV_CODED_TEXT",
        "value": text,
        "defining_code": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": terminology},
            "code_string": code,
        },
    }


def unit_base() -> dict[str, Any]:
    """A composition of the example's shape, with one observation, for the unit tests."""
    return {
        "_type": "COMPOSITION",
        "name": {"_type": "DV_TEXT", "value": "Minimal"},
        "archetype_details": {
            "archetype_id": {"value": "openEHR-EHR-COMPOSITION.minimal.v1"},
            "template_id": {"value": TEMPLATE_ID},
            "rm_version": "1.0.4",
        },
        "archetype_node_id": "openEHR-EHR-COMPOSITION.minimal.v1",
        "language": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "ISO_639-1"},
            "code_string": "en",
        },
        "territory": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "ISO_3166-1"},
            "code_string": "DE",
        },
        "category": _coded("event", "openehr", "433"),
        "composer": {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC composer"},
        "context": {
            "_type": "EVENT_CONTEXT",
            "start_time": {"_type": "DV_DATE_TIME", "value": EVENT_TIME},
            "setting": _coded("home", "openehr", "225"),
            "health_care_facility": {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC facility"},
        },
        "content": [
            {
                "_type": "OBSERVATION",
                "name": {"_type": "DV_TEXT", "value": "Minimal"},
                "archetype_details": {
                    "archetype_id": {"value": OBSERVATION},
                    "rm_version": "1.0.4",
                },
                "language": {
                    "_type": "CODE_PHRASE",
                    "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "ISO_639-1"},
                    "code_string": "en",
                },
                "encoding": {
                    "_type": "CODE_PHRASE",
                    "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "IANA_character-sets"},
                    "code_string": "UTF-8",
                },
                "subject": {"_type": "PARTY_SELF"},
                "data": {
                    "_type": "HISTORY",
                    "name": {"_type": "DV_TEXT", "value": "Event Series"},
                    "origin": {"_type": "DV_DATE_TIME", "value": EVENT_TIME},
                    "events": [
                        {
                            "_type": "POINT_EVENT",
                            "name": {"_type": "DV_TEXT", "value": "Any event"},
                            "time": {"_type": "DV_DATE_TIME", "value": EVENT_TIME},
                            "data": {
                                "_type": "ITEM_TREE",
                                "name": {"_type": "DV_TEXT", "value": "Tree"},
                                "items": [
                                    {
                                        "_type": "ELEMENT",
                                        "name": {"_type": "DV_TEXT", "value": "text"},
                                        "value": {"_type": "DV_TEXT", "value": "SYNTHETIC"},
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
        ],
    }


def build(base: Mapping[str, Any], specs: Sequence[Spec]) -> dict[str, Any]:
    """Return ``base`` with one observation per spec, at the synthetic event time."""
    built = copy.deepcopy(dict(base))
    built["composer"] = {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC composer"}
    built["context"]["health_care_facility"] = {
        "_type": "PARTY_IDENTIFIED",
        "name": "SYNTHETIC facility",
    }
    built["context"]["start_time"]["value"] = EVENT_TIME
    if "end_time" in built["context"]:
        built["context"]["end_time"]["value"] = EVENT_TIME
    template = built["content"][0]
    content = []
    for spec in specs:
        entry = copy.deepcopy(template)
        entry["name"]["value"] = spec.name
        entry["data"]["origin"]["value"] = EVENT_TIME
        (event,) = entry["data"]["events"]
        event["time"]["value"] = EVENT_TIME
        (element,) = event["data"]["items"]
        if spec.code is None:
            element["value"] = {"_type": "DV_TEXT", "value": spec.text}
        else:
            element["value"] = _coded(spec.text, *spec.code)
        if spec.relative:
            entry["subject"] = {
                "_type": "PARTY_RELATED",
                "name": "SYNTHETIC relative",
                "relationship": _coded("mother", *MOTHER),
            }
        if spec.links:
            entry["links"] = [
                {
                    "_type": "LINK",
                    "meaning": {"_type": "DV_TEXT", "value": "SYNTHETIC follow-up of"},
                    "type": {"_type": "DV_TEXT", "value": "issue"},
                    "target": {"_type": "DV_EHR_URI", "value": target},
                }
                for target in spec.links
            ]
        content.append(entry)
    built["content"] = content
    return built


def folder(
    name: str, *, items: Sequence[uuid.UUID | str] = (), folders: Sequence[Any] = ()
) -> dict[str, Any]:
    """A FOLDER of the directory that holds the versioned compositions ``items``."""
    found: dict[str, Any] = {
        "_type": "FOLDER",
        "archetype_node_id": "openEHR-EHR-FOLDER.generic.v1",
        "name": {"_type": "DV_TEXT", "value": name},
    }
    if items:
        found["items"] = [
            {
                "_type": "OBJECT_REF",
                "namespace": "local",
                "type": "VERSIONED_COMPOSITION",
                "id": {"_type": "HIER_OBJECT_ID", "value": str(item)},
            }
            for item in items
        ]
    if folders:
        found["folders"] = list(folders)
    return found
