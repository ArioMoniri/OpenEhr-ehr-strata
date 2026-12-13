"""Golden edges: for every synthetic patient the stored edges equal the expected ones (issue 31).

Criterion 1 on the real stack: ``link_edges.yaml`` describes synthetic
patients (compositions, episode folders, ITEM_TAGs, clinician overrides,
LINKs, a relative link) and every edge row the index must hold for each of
them after one ingestion cycle with the link builder, by entry name, edge
type, link source, tiers and table. The scenario is committed to EHRbase
2.40.0 and ingested into a fresh index database; nothing is mocked.
Criterion 2 as rows: every row with an end in Tier 2 is in ``tier2.edges``,
read behind the store as superuser.

These are not the fixture patients of issue 9 (not built yet); see the
header of ``link_edges.yaml``.
"""

from __future__ import annotations

import collections
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from ehr_strata.embed import HashingEmbedder
from ehr_strata.links.builder import LinkBuilder, LinkConfig, run_linked_cycle
from ehr_strata.openehr import ConflictError, OpenEhrClient
from ehr_strata.tiers import load_rules
from support.index_database import IndexDatabase, index_databases
from support.link_compositions import TEMPLATE_ID
from support.link_scenario import EdgeKey, commit_scenario, physical_rows, stored_edges

pytestmark = [pytest.mark.golden, pytest.mark.anyio]

GOLDEN = Path(__file__).with_name("link_edges.yaml")
TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
OVERLAP = timedelta(seconds=30)


@pytest.fixture
def embedder() -> HashingEmbedder:
    return HashingEmbedder()


@pytest.fixture
async def make_index(
    index_dsn: str, embedder: HashingEmbedder
) -> AsyncIterator[Callable[[], Awaitable[IndexDatabase]]]:
    async with index_databases(index_dsn, embedder) as make:
        yield make


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url), item_tags_enabled=True) as openehr:
        yield openehr


@pytest.fixture
async def example(client: OpenEhrClient, repo_root: Path) -> dict[str, Any]:
    with contextlib.suppress(ConflictError):
        await client.upload_template((repo_root / TEMPLATE_FILE).read_text("utf-8"))
    return await client.get_template_example(TEMPLATE_ID)


def expected_of(scenario: dict[str, Any]) -> dict[str, collections.Counter[EdgeKey]]:
    found: dict[str, collections.Counter[EdgeKey]] = {}
    for patient, rows in scenario["expected"].items():
        found[patient] = collections.Counter(
            (str(s), str(d), str(t), str(src), int(st), int(dt), str(table))
            for s, d, t, src, st, dt, table in rows
        )
    return found


async def test_the_stored_edges_of_every_patient_are_the_expected_ones(
    client: OpenEhrClient,
    example: dict[str, Any],
    make_index: Callable[[], Awaitable[IndexDatabase]],
    embedder: HashingEmbedder,
) -> None:
    scenario = yaml.safe_load(GOLDEN.read_text("utf-8"))
    assert set(scenario["expected"]) == set(scenario["patients"])
    index = await make_index()
    store = await index.open()
    try:
        await store.update_meta(ingestion_watermark=datetime.now(UTC) - timedelta(seconds=1))
        committed = await commit_scenario(client, example, scenario)
        builder = LinkBuilder(
            LinkConfig.model_validate(scenario["config"]),
            relative_links=committed.relative_links,
            directory=client,
            tags=client,
        )
        report = await run_linked_cycle(
            client,
            store,
            builder=builder,
            rules=load_rules(),
            embedder=embedder,
            as_of=AS_OF,
            overrides=committed.override_set(),
            overlap=OVERLAP,
        )
        assert report.cycle.failed == ()
        assert report.links.refused == {}
        assert set(committed.ehrs.values()) <= report.links.checked

        stored = await stored_edges(store, committed)
        expected = expected_of(scenario)
        for patient, ehr_id in committed.ehrs.items():
            assert stored.get(ehr_id, collections.Counter()) == expected[patient], patient

        # Criterion 2 as rows: an edge with an end in Tier 2 is a row of tier2.edges.
        rows = await physical_rows(index.admin, committed.ehrs.values())
        assert all(2 not in (r["src_tier"], r["dst_tier"]) for r in rows["public"])
        assert all(2 in (r["src_tier"], r["dst_tier"]) for r in rows["tier2"])
        assert len(rows["tier2"]) == sum(
            n for c in expected.values() for k, n in c.items() if k[6] == "tier2"
        )
        assert len(rows["public"]) == sum(
            n for c in expected.values() for k, n in c.items() if k[6] == "public"
        )
    finally:
        await store.close()
