"""The link builder in the ingestion cycle, on EHRbase 2.40.0 and the index database (issue 31).

Criterion 2: edges with an end in Tier 2 are rows of ``tier2.edges``, and a
login in ``strata_reader`` (no Tier 2 scope) sees none of them: following
edges from every record it can see leads to no Tier 2 record and to no
evidence that names one, it may not follow edges into Tier 2, and it may
not read ``tier2.edges`` at all. Criterion 3: after creates, updates and a
delete, a rebuild from EHRbase into a fresh index gives the fingerprint of
incremental ingestion, which covers both edge tables. Crash: the index
database is lost between the record writes and the edge writes of an update
that moves an entry into Tier 2; no edge to it is left in ``public.edges``
and the next cycle gives the edges of a clean ingestion. Also the store's
``iter_edges`` on PostgreSQL and the quieted HTTP loggers.

Nothing is mocked except the lost connection. Every test uses fresh index
databases (``support.index_database``) and its own EHRs; scenarios are built
by ``support.link_scenario`` from EHRbase's example for the test template
``minimal_observation.en.v1`` with synthetic markers and codes. Except for
the rebuild test, each index starts at a watermark just before the test's
own commits.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest

from ehr_strata.contracts import TierAccessError
from ehr_strata.embed import HashingEmbedder
from ehr_strata.index.store import PostgresIndexStore
from ehr_strata.ingest.changes import EPOCH
from ehr_strata.links.builder import (
    HTTP_LOGGERS,
    LinkBuilder,
    LinkConfig,
    LinkedCycleReport,
    run_linked_cycle,
)
from ehr_strata.openehr import ConflictError, OpenEhrClient, ValidationError
from ehr_strata.tiers import OverrideSet, RuleSet, load_rules
from support.index_database import IndexDatabase, index_databases
from support.link_compositions import TEMPLATE_ID, Spec, build
from support.link_scenario import Committed, commit_scenario, physical_rows, stored_edges

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
OVERLAP = timedelta(seconds=30)
SNOMED = ["SNOMED-CT", "38341003"]
SNOMED_CODE = ("SNOMED-CT", "38341003")

SCENARIO: dict[str, Any] = {
    "patients": {
        "P": {
            "compositions": {
                "P-c1": {
                    "filed": "episodes/e1",
                    "entries": [
                        {"name": "P-acute", "code": SNOMED},
                        {"name": "P-mother", "code": SNOMED, "relative": True},
                    ],
                },
                "P-c2": {
                    "filed": "episodes/e1",
                    "entries": [
                        {"name": "P-chronic", "code": SNOMED, "tiers": [1], "links": ["P-acute"]}
                    ],
                },
                "P-c3": {"entries": [{"name": "P-note", "code": SNOMED}]},
            }
        },
        "M": {
            "compositions": {
                "M-c1": {
                    "entries": [
                        {"name": "M-own", "code": SNOMED, "tiers": [2]},
                        {"name": "M-other"},
                    ]
                }
            }
        },
    },
    "relatives": [
        {
            "id": "SYNTHETIC-L-P-M",
            "proband": "P",
            "relative": "M",
            "entries": ["P-mother"],
            "disclosure": True,
        }
    ],
}
TIER2_NAMES = {"P-mother", "M-own"}


@pytest.fixture
def embedder() -> HashingEmbedder:
    return HashingEmbedder()


@pytest.fixture
def rules() -> RuleSet:
    return load_rules()


@pytest.fixture
async def make_index(
    index_dsn: str, embedder: HashingEmbedder
) -> AsyncIterator[Callable[[], Awaitable[IndexDatabase]]]:
    async with index_databases(index_dsn, embedder) as make:
        yield make


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def example(client: OpenEhrClient, repo_root: Path) -> dict[str, Any]:
    with contextlib.suppress(ConflictError):
        await client.upload_template((repo_root / TEMPLATE_FILE).read_text("utf-8"))
    return await client.get_template_example(TEMPLATE_ID)


@pytest.fixture
def http_levels() -> Iterator[None]:
    """Put the HTTP loggers' levels back after a test that quiets them."""
    saved = {name: logging.getLogger(name).level for name in HTTP_LOGGERS}
    try:
        yield
    finally:
        for name, level in saved.items():
            logging.getLogger(name).setLevel(level)


async def start_here(store: PostgresIndexStore) -> None:
    await store.update_meta(ingestion_watermark=datetime.now(UTC) - timedelta(seconds=1))


def builder_for(client: OpenEhrClient, committed: Committed) -> LinkBuilder:
    return LinkBuilder(
        LinkConfig(episode_parent="episodes"),
        relative_links=committed.relative_links,
        directory=client,
    )


async def cycle(
    client: OpenEhrClient,
    store: PostgresIndexStore,
    builder: LinkBuilder,
    rules: RuleSet,
    embedder: HashingEmbedder,
    overrides: OverrideSet,
) -> LinkedCycleReport:
    return await run_linked_cycle(
        client,
        store,
        builder=builder,
        rules=rules,
        embedder=embedder,
        as_of=AS_OF,
        overrides=overrides,
        overlap=OVERLAP,
    )


async def ids_by_name(store: PostgresIndexStore, committed: Committed) -> dict[str, str]:
    found: dict[str, str] = {}
    for ehr_id in committed.ehrs.values():
        async for stored in store.iter_records(ehr_id=ehr_id):
            found[stored.record.name] = stored.record.record_id
    return found


async def assert_reader_sees_no_tier2_edge(
    index: IndexDatabase, committed: Committed, hidden: set[str], hidden_paths: set[str]
) -> None:
    """Criterion 2 through a ``strata_reader`` login: no edge leads to or names a Tier 2 record."""
    reader = await index.open(index.reader_dsn)
    try:
        visible: list[str] = []
        for ehr_id in committed.ehrs.values():
            visible += [s.record.record_id async for s in reader.iter_records(ehr_id=ehr_id)]
        assert visible
        assert not set(visible) & hidden
        for tier in (0, 1):
            for hit in await reader.neighbours(visible, tier, None):
                ends = {hit.edge.src_record_id, hit.edge.dst_record_id}
                assert not ends & hidden, hit.edge
                values = {str(v) for v in hit.edge.evidence.values()}
                assert not values & hidden, hit.edge
                assert not any(p in v for v in values for p in hidden_paths), hit.edge
        with pytest.raises(TierAccessError):
            await reader.neighbours(visible, 2, None)
        with pytest.raises(TierAccessError):
            async for _ in reader.iter_edges():
                pass
    finally:
        await reader.close()
    login = await asyncpg.connect(index.reader_dsn)
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await login.fetch("SELECT * FROM tier2.edges")
        rows = await login.fetch(
            "SELECT src_record_id, dst_record_id FROM public.edges "
            "WHERE src_record_id = ANY($1::text[]) OR dst_record_id = ANY($1::text[])",
            list(hidden),
        )
        assert rows == []
    finally:
        await login.close()


# --- Criterion 2 --------------------------------------------------------------------------


async def test_edges_into_tier_2_are_tier2_rows_that_a_reader_cannot_see(
    client: OpenEhrClient,
    example: dict[str, Any],
    make_index: Callable[[], Awaitable[IndexDatabase]],
    rules: RuleSet,
    embedder: HashingEmbedder,
) -> None:
    index = await make_index()
    store = await index.open()
    try:
        await start_here(store)
        committed = await commit_scenario(client, example, SCENARIO)
        builder = builder_for(client, committed)
        report = await cycle(client, store, builder, rules, embedder, committed.override_set())
        assert report.cycle.failed == ()
        assert report.links.refused == {}

        names = await ids_by_name(store, committed)
        hidden = {names[n] for n in TIER2_NAMES}
        rows = await physical_rows(index.admin, committed.ehrs.values())
        assert rows["tier2"], "the scenario has edges into Tier 2"
        assert rows["public"], "the scenario has edges outside Tier 2"
        for row in rows["public"]:
            assert not {row["src_record_id"], row["dst_record_id"]} & hidden
        for row in rows["tier2"]:
            assert 2 in (row["src_tier"], row["dst_tier"])
        # Every edge with an end in Tier 2 is a tier2 row; the writer sees them all.
        edges = await stored_edges(store, committed)
        everything = [k for counter in edges.values() for k in counter.elements()]
        assert {k[2] for k in everything if k[6] == "tier2"} >= {
            "patient_to_relative",
            "same_composition",
            "shared_code",
            "same_folder",
        }
        assert all(k[6] == "tier2" for k in everything if {k[0], k[1]} & TIER2_NAMES)

        paths = {committed.entries[n].path for n in TIER2_NAMES if "," in committed.entries[n].path}
        await assert_reader_sees_no_tier2_edge(index, committed, hidden, paths)
    finally:
        await store.close()


# --- the store's iter_edges on PostgreSQL -------------------------------------------------


async def test_iter_edges_reads_both_tables_by_ehr_and_type_in_pages(
    client: OpenEhrClient,
    example: dict[str, Any],
    make_index: Callable[[], Awaitable[IndexDatabase]],
    rules: RuleSet,
    embedder: HashingEmbedder,
) -> None:
    index = await make_index()
    store = await index.open()
    try:
        await start_here(store)
        committed = await commit_scenario(client, example, SCENARIO)
        await cycle(
            client, store, builder_for(client, committed), rules, embedder, committed.override_set()
        )
        every = [s async for s in store.iter_edges()]
        assert len(every) == len(set(every))
        # The window also holds other tests' recent compositions: count every row.
        counted = await index.admin.fetchval(
            "SELECT (SELECT count(*) FROM public.edges) + (SELECT count(*) FROM tier2.edges)"
        )
        assert len(every) == counted
        assert [s async for s in store.iter_edges(batch_size=1)] == every

        proband = committed.ehrs["P"]
        by_ehr = [s async for s in store.iter_edges(ehr_id=proband)]
        assert by_ehr == [s for s in every if s.ehr_id == proband]
        relative = [s async for s in store.iter_edges(edge_types=("patient_to_relative",))]
        assert [s.edge.edge_type for s in relative] == ["patient_to_relative"]
        assert relative[0].ehr_id == proband
        assert (relative[0].src_tier, relative[0].dst_tier) == (2, 2)
        assert [s async for s in store.iter_edges(edge_types=())] == []
        unknown = UUID("00000000-0000-4000-8000-000000000000")
        assert [s async for s in store.iter_edges(ehr_id=unknown)] == []
    finally:
        await store.close()


# --- a crash between the record writes and the edge writes --------------------------------


async def test_a_crash_before_the_edges_leaves_no_edge_to_a_record_moved_into_tier_2(
    client: OpenEhrClient,
    example: dict[str, Any],
    make_index: Callable[[], Awaitable[IndexDatabase]],
    rules: RuleSet,
    embedder: HashingEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index, probe_index = await make_index(), await make_index()
    store, probe = await index.open(), await probe_index.open()
    try:
        for target in (store, probe):
            await start_here(target)
        committed = await commit_scenario(client, example, SCENARIO)
        builder = builder_for(client, committed)
        overrides = committed.override_set()
        await cycle(client, store, builder, rules, embedder, overrides)

        # P-acute becomes about the mother: Tier 2. Its edges in public.edges
        # (to P-chronic) must go with the record write, before the edges are.
        ehr_p = committed.ehrs["P"]
        moved = build(
            example,
            [
                Spec("P-acute", code=SNOMED_CODE, relative=True),
                Spec("P-mother", code=SNOMED_CODE, relative=True),
            ],
        )
        await client.update_composition(ehr_p, committed.compositions["P-c1"], moved)

        async def lost(*args: Any, **kwargs: Any) -> None:
            raise ConnectionError("simulated loss of the index database")

        monkeypatch.setattr(store, "replace_edges", lost)
        with pytest.raises(ConnectionError):
            await cycle(client, store, builder, rules, embedder, overrides)
        monkeypatch.undo()

        names = await ids_by_name(store, committed)
        hidden = {names[n] for n in (*TIER2_NAMES, "P-acute")}
        rows = await physical_rows(index.admin, committed.ehrs.values())
        for row in rows["public"]:
            assert not {row["src_record_id"], row["dst_record_id"]} & hidden
        await assert_reader_sees_no_tier2_edge(index, committed, hidden, set())

        # The watermark was not written: the next cycle reads the update again
        # and writes the edges a clean ingestion writes.
        await cycle(client, store, builder, rules, embedder, overrides)
        await cycle(client, probe, builder, rules, embedder, overrides)
        assert await stored_edges(store, committed) == await stored_edges(probe, committed)
        assert await store.fingerprint() == await probe.fingerprint()
    finally:
        await store.close()
        await probe.close()


KILL_ONCE = """
CREATE SEQUENCE public.strata_test_kill;
CREATE FUNCTION public.strata_test_kill() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    -- nextval is not rolled back with the transaction it ends: once only.
    IF nextval('public.strata_test_kill') = 1 THEN
        PERFORM pg_terminate_backend(pg_backend_pid());
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER strata_test_kill BEFORE INSERT ON public.edges
    FOR EACH ROW EXECUTE FUNCTION public.strata_test_kill();
CREATE TRIGGER strata_test_kill BEFORE INSERT ON tier2.edges
    FOR EACH ROW EXECUTE FUNCTION public.strata_test_kill();
"""
"""Ends the server process of the first session that inserts an edge row,
inside its ``replace_edges`` transaction: a real lost connection mid-write."""


async def test_a_connection_lost_inside_replace_edges_is_rolled_back_and_repaired(
    client: OpenEhrClient,
    example: dict[str, Any],
    make_index: Callable[[], Awaitable[IndexDatabase]],
    rules: RuleSet,
    embedder: HashingEmbedder,
) -> None:
    index, probe_index = await make_index(), await make_index()
    store, probe = await index.open(), await probe_index.open()
    try:
        for target in (store, probe):
            await start_here(target)
        committed = await commit_scenario(client, example, SCENARIO)
        builder = builder_for(client, committed)
        overrides = committed.override_set()
        await cycle(client, store, builder, rules, embedder, overrides)
        watermark = (await store.meta()).ingestion_watermark

        ehr_p = committed.ehrs["P"]
        moved = build(
            example,
            [
                Spec("P-acute", code=SNOMED_CODE, relative=True),
                Spec("P-mother", code=SNOMED_CODE, relative=True),
            ],
        )
        await client.update_composition(ehr_p, committed.compositions["P-c1"], moved)
        await index.admin.execute(KILL_ONCE)
        with pytest.raises(asyncpg.InterfaceError) as caught:
            await cycle(client, store, builder, rules, embedder, overrides)
        # asyncpg reports the closed connection when the transaction exits;
        # the lost connection itself is the exception behind it.
        chain: list[BaseException] = []
        error: BaseException | None = caught.value
        while error is not None:
            chain.append(error)
            error = error.__cause__ or error.__context__
        assert any(isinstance(e, asyncpg.ConnectionDoesNotExistError) for e in chain), chain
        await store.close()
        store = await index.open()
        assert (await index.admin.fetchval("SELECT last_value FROM public.strata_test_kill")) == 1

        # The edge transaction was rolled back; the record writes before it
        # stand, and with them the store's removal of the moved record's rows.
        assert (await store.meta()).ingestion_watermark == watermark
        names = await ids_by_name(store, committed)
        hidden = {names[n] for n in (*TIER2_NAMES, "P-acute")}
        rows = await physical_rows(index.admin, committed.ehrs.values())
        for row in rows["public"]:
            assert not {row["src_record_id"], row["dst_record_id"]} & hidden
        await assert_reader_sees_no_tier2_edge(index, committed, hidden, set())

        await cycle(client, store, builder, rules, embedder, overrides)
        await cycle(client, probe, builder, rules, embedder, overrides)
        assert await stored_edges(store, committed) == await stored_edges(probe, committed)
        assert await store.fingerprint() == await probe.fingerprint()
    finally:
        await store.close()
        await probe.close()


# --- EHRbase cannot report directory changes ----------------------------------------------


async def test_ehrbase_refuses_contains_folder_in_aql(client: OpenEhrClient) -> None:
    # Why a change of the directory alone is not seen by a cycle (ADR-0008 and
    # ADR-0020 amendments for #31, docs/openehr-client.md). If an EHRbase
    # upgrade enables it, this fails and the gap can be closed.
    with pytest.raises(ValidationError) as refused:
        await client.query("SELECT f/uid/value FROM EHR e CONTAINS FOLDER f")
    assert refused.value.status == 400
    assert (
        "CONTAINS FOLDER is an experimental feature and currently disabled"
        in refused.value.server_message
    )


# --- Criterion 3: rebuild -----------------------------------------------------------------


async def test_a_rebuild_from_ehrbase_gives_the_fingerprint_of_incremental_ingestion_with_edges(
    client: OpenEhrClient,
    example: dict[str, Any],
    make_index: Callable[[], Awaitable[IndexDatabase]],
    rules: RuleSet,
    embedder: HashingEmbedder,
) -> None:
    index = await make_index()
    store = await index.open()
    committed = await commit_scenario(client, example, SCENARIO)
    builder = builder_for(client, committed)
    overrides = committed.override_set()
    try:
        first = await cycle(client, store, builder, rules, embedder, overrides)
        assert first.cycle.window_start == EPOCH
        ehr_p, ehr_m = committed.ehrs["P"], committed.ehrs["M"]
        await client.update_composition(
            ehr_p,
            committed.compositions["P-c3"],
            build(example, [Spec("P-note", code=("LOCAL-TEST", "T-9"))]),
        )
        await cycle(client, store, builder, rules, embedder, overrides)
        await client.delete_composition(ehr_m, committed.compositions["M-c1"])
        await client.create_composition(ehr_m, build(example, [Spec("M-later", code=SNOMED_CODE)]))
        await cycle(client, store, builder, rules, embedder, overrides)
        incremental = await store.fingerprint()
        edges = await stored_edges(store, committed)

        rebuilt_index = await make_index()
        rebuilt = await rebuilt_index.open()
        try:
            await cycle(client, rebuilt, builder, rules, embedder, overrides)
            assert await rebuilt.fingerprint() == incremental
            assert await stored_edges(rebuilt, committed) == edges
        finally:
            await rebuilt.close()
        # The relative's Tier 2 record is gone, and with it the edge to it.
        assert not [k for c in edges.values() for k in c if k[2] == "patient_to_relative"]
        report = await builder.rebuild(store)
        assert report.replaced == frozenset()
    finally:
        await store.close()


# --- logging ------------------------------------------------------------------------------


async def test_a_linked_cycle_logs_no_request_line_and_no_identifier_of_the_links(
    client: OpenEhrClient,
    example: dict[str, Any],
    make_index: Callable[[], Awaitable[IndexDatabase]],
    rules: RuleSet,
    embedder: HashingEmbedder,
    caplog: pytest.LogCaptureFixture,
    http_levels: None,
) -> None:
    index = await make_index()
    store = await index.open()
    try:
        await start_here(store)
        committed = await commit_scenario(client, example, SCENARIO)
        caplog.set_level(logging.DEBUG)
        caplog.clear()
        await cycle(
            client, store, builder_for(client, committed), rules, embedder, committed.override_set()
        )
        http = [r for r in caplog.records if r.name.split(".")[0] in HTTP_LOGGERS]
        assert http == []
        ids = {str(e) for e in committed.ehrs.values()}
        for record in caplog.records:
            if record.name.startswith("ehr_strata.links"):
                assert not any(i in record.getMessage() for i in ids), record.getMessage()
    finally:
        await store.close()
