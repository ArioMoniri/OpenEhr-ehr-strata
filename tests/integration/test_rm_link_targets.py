"""RM LINKs on a real EHRbase, through the flattener, to ``rm_link`` edges (issue 28).

Criterion 1 end to end: a LINK stored by EHRbase 2.40.0, read back and
flattened, gives exactly one ``rm_link`` edge to the entry it targets. Two
findings the source depends on are pinned here, so an upgrade that changes
them is noticed (review of #89):

* EHRbase parses ``DV_EHR_URI.value`` as a URI and refuses an absolute
  target whose path holds ``[``, ``]`` or a space, the form of every
  flattener entry path, with 400. The percent-encoded path is stored and
  returned verbatim, and the source decodes it once.
* A relative target (``ehr:compositions/<uid><path>``, Architecture
  Overview 11.3.1.4) is stored with ``[`` and ``]`` unencoded, and resolves
  in the carrier's EHR; a space in it is refused with 400 all the same, so a
  name with a space must be encoded there too.

Uses EHRbase's test template ``minimal_observation.en.v1``, like the
flattener round trip; every text is a synthetic marker. Nothing here is
patient data.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from ehr_strata.canonical import flatten
from ehr_strata.contracts import CanonicalRecord
from ehr_strata.links.rm_link import RmLinkSource
from ehr_strata.openehr import ConflictError, Ehr, OpenEhrClient, ValidationError
from support.index_examples import make_assignment

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATE_ID = "minimal_observation.en.v1"
TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
OBSERVATION = "openEHR-EHR-OBSERVATION.minimal.v1"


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


async def _composition(
    client: OpenEhrClient, entries: list[tuple[str, list[dict[str, Any]]]]
) -> dict[str, Any]:
    """The server's example with one observation per (name, links)."""
    example = await client.get_template_example(TEMPLATE_ID)
    example["composer"] = {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC composer"}
    example["context"]["health_care_facility"]["name"] = "SYNTHETIC facility"
    (observation,) = example["content"]
    content = []
    for name, links in entries:
        entry = copy.deepcopy(observation)
        entry["name"]["value"] = name
        (element,) = entry["data"]["events"][0]["data"]["items"]
        element["value"] = {"_type": "DV_TEXT", "value": _marker("value")}
        if links:
            entry["links"] = links
        content.append(entry)
    example["content"] = content
    return example


def _link(target: str) -> dict[str, Any]:
    return {
        "_type": "LINK",
        "meaning": {"_type": "DV_TEXT", "value": "SYNTHETIC follow-up of"},
        "type": {"_type": "DV_TEXT", "value": "issue"},
        "target": {"_type": "DV_EHR_URI", "value": target},
    }


async def _records(client: OpenEhrClient, ehr: Ehr, uid: str) -> tuple[CanonicalRecord, ...]:
    version = await client.get_version(ehr.ehr_id, uid)
    assert version.data is not None
    result = flatten(version.data, ehr_id=ehr.ehr_id, time_committed=version.time_committed)
    return result.records


def _by_name(records: tuple[CanonicalRecord, ...], name: str) -> CanonicalRecord:
    (record,) = [r for r in records if r.name == name]
    return record


async def test_a_stored_encoded_link_and_a_relative_link_give_one_edge_each(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    target = await client.create_composition(
        ehr.ehr_id,
        await _composition(client, [("SYNTHETIC problem", []), ("SYNTHETIC-other", [])]),
    )
    targets = await _records(client, ehr, target.uid)
    problem = _by_name(targets, "SYNTHETIC problem")
    other = _by_name(targets, "SYNTHETIC-other")
    assert problem.provenance.entry_path == f"/content[{OBSERVATION},'SYNTHETIC problem']"

    encoded = f"ehr:/{ehr.ehr_id}/compositions/{target.uid}" + quote(
        problem.provenance.entry_path, safe="/"
    )
    relative = f"ehr:compositions/{target.uid}{other.provenance.entry_path}"
    carrier = await client.create_composition(
        ehr.ehr_id,
        await _composition(
            client,
            [("SYNTHETIC encoded", [_link(encoded)]), ("SYNTHETIC relative", [_link(relative)])],
        ),
    )
    carriers = await _records(client, ehr, carrier.uid)
    from_encoded = _by_name(carriers, "SYNTHETIC encoded")
    from_relative = _by_name(carriers, "SYNTHETIC relative")

    # EHRbase returns both targets as they were sent.
    assert [x.target for x in from_encoded.links] == [encoded]
    assert [x.target for x in from_relative.links] == [relative]

    records = [*carriers, *targets]
    assignments = {r.record_id: make_assignment(r, {0} if r in carriers else {1}) for r in records}
    edges = list(RmLinkSource().propose(records, assignments))

    assert {(e.src_record_id, e.dst_record_id) for e in edges} == {
        (from_encoded.record_id, problem.record_id),
        (from_relative.record_id, other.record_id),
    }
    assert len(edges) == 2
    for edge in edges:
        assert edge.edge_type == "rm_link"
        assert edge.evidence["meaning"] == "SYNTHETIC follow-up of"
        assert edge.evidence["type"] == "issue"
    assert {e.evidence["target"] for e in edges} == {encoded, relative}


async def test_ehrbase_refuses_an_absolute_target_with_an_unencoded_entry_path(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    target = await client.create_composition(
        ehr.ehr_id, await _composition(client, [("SYNTHETIC problem", [])])
    )
    path = f"/content[{OBSERVATION},'SYNTHETIC problem']"
    unencoded = f"ehr:/{ehr.ehr_id}/compositions/{target.uid}{path}"

    with pytest.raises(ValidationError) as refused:
        await client.create_composition(
            ehr.ehr_id, await _composition(client, [("SYNTHETIC carrier", [_link(unencoded)])])
        )

    assert refused.value.status == 400


async def test_ehrbase_refuses_a_relative_target_with_a_space(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    target = await client.create_composition(
        ehr.ehr_id, await _composition(client, [("SYNTHETIC problem", [])])
    )
    relative = f"ehr:compositions/{target.uid}/content[{OBSERVATION},'SYNTHETIC problem']"

    with pytest.raises(ValidationError) as refused:
        await client.create_composition(
            ehr.ehr_id, await _composition(client, [("SYNTHETIC carrier", [_link(relative)])])
        )

    assert refused.value.status == 400
