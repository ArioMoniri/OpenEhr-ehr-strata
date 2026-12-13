"""Round trip of the flattener against a real EHRbase (issue 16).

Criterion 3: an AQL query with the composition UID and a record's
``entry_path`` returns the same entry. Criterion 5: ``record_id`` is stable
from version 1 to version 2 of a composition. Both are checked on what
EHRbase 2.40.0 stores and returns, never on a mock.

The project's own templates do not exist yet, so this uses EHRbase's test
template ``minimal_observation.en.v1`` (``third_party/ehrbase/test-templates``),
whose one ENTRY archetype, ``openEHR-EHR-OBSERVATION.minimal.v1``, is in no
rule file: it is an archetype the flattener has never seen. The composition is
built from the server's own example, with several observations so that
siblings with the same node id occur, and every free text replaced by a
synthetic marker. Nothing here is patient data.
"""

from __future__ import annotations

import copy
import hashlib
import re
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.canonical import flatten, split_entry_path
from ehr_strata.openehr import ConflictError, Ehr, OpenEhrClient

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATE_ID = "minimal_observation.en.v1"
TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
OBSERVATION = "openEHR-EHR-OBSERVATION.minimal.v1"
TEXT_PATH = "/data[at0001]/events[at0002]/data[at0003]/items[at0004]/value/value"


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def template_id(client: OpenEhrClient, repo_root: Path) -> str:
    try:
        return await client.upload_template((repo_root / TEMPLATE_FILE).read_text("utf-8"))
    except ConflictError:
        return TEMPLATE_ID


@pytest.fixture
async def ehr(client: OpenEhrClient) -> Ehr:
    return await client.create_ehr()


def _marker(label: str) -> str:
    return f"SYNTHETIC-{label}-{uuid.uuid4().hex[:12]}"


async def _composition(client: OpenEhrClient, entries: list[tuple[str, Any]]) -> dict[str, Any]:
    """The server's example with one observation per (name, element value)."""
    example = await client.get_template_example(TEMPLATE_ID)
    example["composer"] = {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC composer"}
    example["context"]["health_care_facility"]["name"] = "SYNTHETIC facility"
    (observation,) = example["content"]
    content = []
    for name, value in entries:
        entry = copy.deepcopy(observation)
        entry["name"]["value"] = name
        (element,) = entry["data"]["events"][0]["data"]["items"]
        element["value"] = value
        content.append(entry)
    example["content"] = content
    return example


def _text(value: str) -> dict[str, Any]:
    return {"_type": "DV_TEXT", "value": value}


async def _flatten_version(client: OpenEhrClient, ehr: Ehr, version_uid: str) -> Any:
    version = await client.get_version(ehr.ehr_id, version_uid)
    assert version.data is not None
    result = flatten(version.data, ehr_id=ehr.ehr_id, time_committed=version.time_committed)
    return version.data, result


async def _select(client: OpenEhrClient, uid: str, path: str) -> list[Any]:
    result = await client.query(
        f"SELECT c{path} FROM EHR e CONTAINS COMPOSITION c WHERE c/uid/value = $uid",
        {"uid": uid},
    )
    return [row[0] for row in result.rows]


async def test_every_entry_path_resolves_by_aql_to_the_same_entry(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    # Five observations share node id and name and are interleaved with two
    # that share another name; one has a name with a quote and a backslash;
    # one holds a DV_QUANTITY where the template wants DV_TEXT.
    entries = [
        ("Minimal", _text(_marker("m1"))),
        ("SYNTHETIC other", _text(_marker("o1"))),
        ("Minimal", _text(_marker("m2"))),
        ("Minimal", _text(_marker("m3"))),
        ("SYNTHETIC it's a\\b", _text(_marker("quote"))),
        ("Minimal", _text(_marker("m4"))),
        ("SYNTHETIC other", _text(_marker("o2"))),
        ("Minimal", _text(_marker("m5"))),
        ("SYNTHETIC quantity", {"_type": "DV_QUANTITY", "magnitude": 1.5, "units": "mm"}),
    ]
    created = await client.create_composition(ehr.ehr_id, await _composition(client, entries))
    stored, result = await _flatten_version(client, ehr, created.uid)

    minimal = f"/content[{OBSERVATION},'Minimal']"
    other = f"/content[{OBSERVATION},'SYNTHETIC other']"
    assert len(result.records) == len(stored["content"]) == 9
    assert [r.provenance.entry_path for r in result.records] == [
        f"{minimal}#1",
        f"{other}#1",
        f"{minimal}#2",
        f"{minimal}#3",
        f"/content[{OBSERVATION},'SYNTHETIC it\\'s a\\\\b']",
        f"{minimal}#4",
        f"{other}#2",
        f"{minimal}#5",
        f"/content[{OBSERVATION},'SYNTHETIC quantity']",
    ]
    sharing = {minimal: 5, other: 2}
    for record, entry in zip(result.records, stored["content"], strict=True):
        assert record.provenance.composition_uid == created.uid
        assert record.provenance.template_id == TEMPLATE_ID
        assert record.provenance.ehr_id == ehr.ehr_id
        aql_path, ordinal = split_entry_path(record.provenance.entry_path)
        rows = await _select(client, created.uid, aql_path)
        assert None not in rows
        # EHRbase 2.40.0 returns the matches of one path in document order
        # without ORDER BY: an observed property, to re-check on upgrade
        # (ADR-0021).
        assert len(rows) == sharing.get(aql_path, 1)
        assert rows[(ordinal or 1) - 1] == entry
        # And a value inside the entry, by the entry path and the value path.
        values = await _select(client, created.uid, aql_path + TEXT_PATH)
        assert values[(ordinal or 1) - 1] == entry["data"]["events"][0]["data"]["items"][0][
            "value"
        ].get("value")

    # The flattener trusted _type: the wrong-type element is a Quantity.
    (quantity,) = result.records[8].quantities
    assert (quantity.magnitude, quantity.units) == (1.5, "mm")
    assert quantity.path == "/data[at0001]/events[at0002]/data[at0003]/items[at0004]/value"


async def test_record_id_is_stable_from_version_1_to_version_2(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    entries = [("Minimal", _text(_marker("a"))), ("SYNTHETIC other", _text(_marker("b")))]
    created = await client.create_composition(ehr.ehr_id, await _composition(client, entries))
    stored, first = await _flatten_version(client, ehr, created.uid)

    changed = copy.deepcopy(stored)
    changed["content"][1]["data"]["events"][0]["data"]["items"][0]["value"]["value"] = _marker("b2")
    updated = await client.update_composition(ehr.ehr_id, created.uid, changed)
    assert updated.uid.endswith("::2")
    _, second = await _flatten_version(client, ehr, updated.uid)

    assert [r.record_id for r in first.records] == [r.record_id for r in second.records]
    assert [r.provenance.entry_path for r in first.records] == [
        r.provenance.entry_path for r in second.records
    ]
    assert {r.provenance.composition_uid for r in second.records} == {updated.uid}
    assert first.records[1].text_items != second.records[1].text_items
    object_id = created.uid.split("::")[0]
    for record in second.records:
        expected = hashlib.sha256((object_id + record.provenance.entry_path).encode()).hexdigest()
        assert record.record_id == expected
        assert re.fullmatch(r"[0-9a-f]{64}", record.record_id)
    # The commit times come from the versions, and differ.
    assert first.records[0].provenance.time_committed < second.records[0].provenance.time_committed


async def test_subject_links_category_and_times_of_a_stored_composition(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    """What the flattener reads besides values, on what EHRbase really returns."""
    target = await client.create_composition(
        ehr.ehr_id, await _composition(client, [("Minimal", _text(_marker("target")))])
    )
    entries = [("Minimal", _text(_marker("self"))), ("SYNTHETIC relative", _text(_marker("r")))]
    composition = await _composition(client, entries)
    composition["content"][1]["subject"] = {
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
    link = {
        "_type": "LINK",
        "meaning": {"_type": "DV_TEXT", "value": "SYNTHETIC link"},
        "type": {"_type": "DV_TEXT", "value": "issue"},
        "target": {"_type": "DV_EHR_URI", "value": f"ehr://{ehr.ehr_id}/{target.uid}"},
    }
    composition["content"][0]["links"] = [link]
    created = await client.create_composition(ehr.ehr_id, composition)
    stored, result = await _flatten_version(client, ehr, created.uid)

    self_entry, relative = result.records
    assert (self_entry.subject_is_relative, self_entry.relationship) == (False, None)
    assert relative.subject_is_relative is True
    assert relative.relationship is not None
    assert (relative.relationship.terminology, relative.relationship.code) == ("openehr", "10")
    # EHRbase drops "_type": "LINK"; the link is read all the same.
    assert [(x.meaning, x.type, x.target) for x in self_entry.links] == [
        ("SYNTHETIC link", "issue", f"ehr://{ehr.ehr_id}/{target.uid}")
    ]
    assert relative.links == ()
    assert {r.composition_category for r in result.records} == {"event"}
    assert {r.provenance.archetype_node_id for r in result.records} == {OBSERVATION}
    assert {r.contained_archetypes for r in result.records} == {()}
    # The example's times have no UTC offset; they are read as UTC and kept as written.
    start_text = stored["context"]["start_time"]["value"]
    assert self_entry.composition_start is not None
    assert self_entry.composition_start.utcoffset() == timedelta(0)
    assert ("composition_start", start_text) in self_entry.text_items
    event_text = stored["content"][0]["data"]["events"][0]["time"]["value"]
    assert ("entry_time", event_text) in self_entry.text_items
    assert self_entry.entry_time is not None
    assert self_entry.entry_time.utcoffset() == timedelta(0)
    # Nothing in the stored composition was unreadable.
    assert result.diagnostics == ()
