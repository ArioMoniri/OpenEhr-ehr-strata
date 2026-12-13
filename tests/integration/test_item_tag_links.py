"""ITEM_TAG edges end to end on EHRbase (issue 29, criterion 3).

Criterion 3: with tags enabled on EHRbase (the Compose stack enables the
experimental endpoints) the ITEM_TAG source yields ``item_tag`` edges; with
tags disabled in the client it yields nothing and logs once. The tags are
written to and read from the real server through ``OpenEhrClient``; nothing
is mocked, and the tests fail, through the ``stack`` fixture, when the
Compose stack is not running.

A server without the tag endpoints cannot be shown here, because the stack
has them on; ``tests/unit/links/test_item_tag.py`` covers that path of
``read_item_tags``.

Every test creates its own EHR. All content is synthetic (see
``support.committed_records``).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.links.item_tag import ItemTagSource, read_item_tags
from ehr_strata.openehr import Ehr, ItemTag, OpenEhrClient
from support.committed_records import commit_synthetic, ensure_template, marker, record_of
from support.index_examples import make_assignment

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

LOGGER = "ehr_strata.links.item_tag"


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url), item_tags_enabled=True) as openehr:
        yield openehr


@pytest.fixture
async def ehr(client: OpenEhrClient, repo_root: Path) -> Ehr:
    await ensure_template(client, repo_root)
    return await client.create_ehr()


async def test_with_tags_enabled_shared_tags_give_item_tag_edges(
    client: OpenEhrClient, ehr: Ehr
) -> None:
    a, b, c, d = [await commit_synthetic(client, ehr.ehr_id, f"tag-{n}") for n in "abcd"]
    episode = marker("episode")
    await client.put_composition_tags(
        ehr.ehr_id, a.uid, [ItemTag(key="strata-test-episode", value=episode)]
    )
    await client.put_composition_tags(
        ehr.ehr_id,
        b.uid,
        [ItemTag(key="strata-test-episode", value=episode), ItemTag(key="strata-test-seen")],
    )
    await client.put_composition_tags(
        ehr.ehr_id, c.uid, [ItemTag(key="strata-test-episode", value=marker("other"))]
    )
    # d's tag names its one entry by path.
    records = [await record_of(client, stored) for stored in (a, b, c, d)]
    ra, rb, rc, rd = records
    await client.put_composition_tags(
        ehr.ehr_id,
        d.uid,
        [ItemTag(key="strata-test-seen", target_path=rd.provenance.entry_path)],
    )
    assignments = {
        ra.record_id: make_assignment(ra, {0}),
        rb.record_id: make_assignment(rb, {1}),
        rc.record_id: make_assignment(rc, {1}),
        rd.record_id: make_assignment(rd, {0}),
    }

    tags = await read_item_tags(client, records)
    assert tags is not None
    assert set(tags) == {s.versioned_object_id for s in (a, b, c, d)}
    edges = list(ItemTagSource(tags).propose(records, assignments))

    got = {(e.src_record_id, e.dst_record_id, tuple(sorted(e.evidence.items()))) for e in edges}
    shared_episode = (("tag_key", "strata-test-episode"), ("tag_value", episode))
    seen = (("tag_key", "strata-test-seen"),)
    assert got == {
        (ra.record_id, rb.record_id, shared_episode),
        (rb.record_id, ra.record_id, shared_episode),
        (rb.record_id, rd.record_id, seen),
        (rd.record_id, rb.record_id, seen),
    }
    assert {e.edge_type for e in edges} == {"item_tag"}
    assert rc.record_id not in {e.src_record_id for e in edges}


async def test_with_tags_disabled_in_the_client_the_source_yields_nothing_and_logs_once(
    client: OpenEhrClient, ehr: Ehr, stack: Any, caplog: pytest.LogCaptureFixture
) -> None:
    a, b = [await commit_synthetic(client, ehr.ehr_id, f"untagged-{n}") for n in "ab"]
    shared = marker("episode")
    for stored in (a, b):
        await client.put_composition_tags(
            ehr.ehr_id, stored.uid, [ItemTag(key="strata-test-episode", value=shared)]
        )
    records = [await record_of(client, stored) for stored in (a, b)]
    assignments = {
        records[0].record_id: make_assignment(records[0], {0}),
        records[1].record_id: make_assignment(records[1], {1}),
    }

    async with OpenEhrClient(str(stack.ehrbase_url)) as without_tags:
        tags = await read_item_tags(without_tags, records)
    assert tags is None
    source = ItemTagSource(tags)

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert list(source.propose(records, assignments)) == []
        assert list(source.propose(records, assignments)) == []

    logged = [r for r in caplog.records if r.name == LOGGER]
    assert len(logged) == 1
    assert logged[0].levelno >= logging.INFO
    assert shared not in logged[0].getMessage()
    assert str(ehr.ehr_id) not in logged[0].getMessage()
