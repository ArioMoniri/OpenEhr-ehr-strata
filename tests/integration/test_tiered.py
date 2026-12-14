"""Acceptance tests for the tiered mode on the real index (issue 37; ADR-0022, ADR-0017).

The retriever passes the whole conformance suite of ``support.retriever_suite``
on PostgreSQL with pgvector, with relative edges closed (the default) and
open: the suite's ``build`` loads each corpus into a database of its own
through the store's write path as a member of ``strata_writer``, and the
retriever reads it as ``strata_reader`` (Tiers 0 and 1) and
``strata_reader_t2`` (Tier 2), so the Tier 2 scope of each store comes from
the database's own privileges.

Then a scenario committed to EHRbase 2.40.0 and ingested by the worker with
the link builder (``support.link_scenario``, as in ``test_link_builder.py``):
the edges are the builder's, not written by hand. Criterion 2 (items of
Tiers 1 and 2 are reached through those edges and list them), criterion 4
(a ``strata_reader`` login gets no Tier 2 item, edge or difference; a
``strata_reader_t2`` login reaches the patient's Tier 2 entry, and the
relative's own Tier 2 record only with relative edges open and the
relative's EHR in the scope), and the cost of a retrieval: store calls and
milliseconds at ``k_per_tier`` 10 and 100.

Every name, text and code is synthetic.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from ehr_strata.contracts import Scope, Tier
from ehr_strata.embed import HashingEmbedder
from ehr_strata.index import migrations
from ehr_strata.index.store import PostgresIndexStore
from ehr_strata.links.builder import LinkBuilder, LinkConfig, run_linked_cycle
from ehr_strata.openehr import ConflictError, OpenEhrClient
from ehr_strata.retrieval.tiered import TieredConfig, TieredRetriever
from ehr_strata.tiers import load_rules
from support.fake_retriever import (
    EHR_A,
    EHR_B,
    EHR_C,
    standard_corpus,
    standard_filtered_request,
    standard_request,
)
from support.index_database import IndexDatabase, dsn_for, index_databases
from support.link_compositions import TEMPLATE_ID
from support.link_scenario import Committed, commit_scenario
from support.retriever_suite import (
    RetrievalCorpus,
    RetrieverCase,
    RetrieverSuite,
    with_changes,
)
from support.vector_corpus import DEFAULT_FTS_CONFIG, corpus_for, upsert_corpus

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

EMBEDDER = HashingEmbedder(dim=64)
GROUPS = (migrations.ROLE_WRITER, migrations.ROLE_READER, migrations.ROLE_READER_T2)
ALL: frozenset[Tier] = frozenset({0, 1, 2})
EVERY_EHR = frozenset({EHR_A, EHR_B, EHR_C})
DEFAULT = TieredConfig()
OPEN = TieredConfig(follow_relative_edges=True)


def _key(corpus: RetrievalCorpus) -> str:
    version = None if corpus.index_version is None else corpus.index_version.model_dump_json()
    return json.dumps([sorted(r.record_id for r in corpus.records), version])


@dataclass
class _Database:
    name: str
    dsns: dict[str, str]


class Indexes:
    """Index databases on the stack's server, one per corpus, made on first use."""

    def __init__(self, server_dsn: str) -> None:
        self.server_dsn = server_dsn
        self.made: dict[str, _Database] = {}
        self.logins: list[str] = []

    async def database_for(self, corpus: RetrievalCorpus) -> _Database:
        key = _key(corpus)
        if key in self.made:
            return self.made[key]
        name = f"strata_test_{secrets.token_hex(8)}"
        server = await asyncpg.connect(self.server_dsn)
        try:
            await server.execute(f'CREATE DATABASE "{name}" TEMPLATE template0')
        finally:
            await server.close()
        database = _Database(name=name, dsns={})
        self.made[key] = database
        admin = await asyncpg.connect(dsn_for(self.server_dsn, name))
        try:
            version = corpus.index_version
            fts = DEFAULT_FTS_CONFIG if version is None else version.fts_config
            await migrations.init(
                admin,
                model_id=EMBEDDER.model_id,
                dim=EMBEDDER.dim,
                fts_config=fts or DEFAULT_FTS_CONFIG,
            )
            password = secrets.token_urlsafe(18)
            for group in GROUPS:
                login = f"strata_test_{group.removeprefix('strata_')}_{secrets.token_hex(6)}"
                statement = await admin.fetchval(
                    "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L IN ROLE %I', "
                    "$1::text, $2::text, $3::text)",
                    login,
                    password,
                    group,
                )
                await admin.execute(statement)
                self.logins.append(login)
                database.dsns[group] = dsn_for(self.server_dsn, name, user=login, password=password)
        finally:
            await admin.close()
        writer = await PostgresIndexStore.connect(database.dsns[migrations.ROLE_WRITER])
        try:
            await upsert_corpus(writer, corpus, EMBEDDER)
            if corpus.index_version is not None:
                await writer.update_meta(
                    rules_version=corpus.index_version.rules_version,
                    as_of=corpus.index_version.as_of,
                    ingestion_watermark=corpus.index_version.ingestion_watermark,
                )
        finally:
            await writer.close()
        return database

    async def drop_all(self) -> None:
        server = await asyncpg.connect(self.server_dsn)
        try:
            for database in self.made.values():
                await server.execute(f'DROP DATABASE IF EXISTS "{database.name}" WITH (FORCE)')
            for login in self.logins:
                statement = await server.fetchval(
                    "SELECT format('DROP ROLE IF EXISTS %I', $1::text)", login
                )
                await server.execute(statement)
        finally:
            await server.close()


@pytest.fixture(scope="module")
def indexes(stack: Any) -> Iterator[Indexes]:
    made = Indexes(stack.index_dsn)
    try:
        yield made
    finally:
        asyncio.run(made.drop_all())


@pytest.fixture
async def opened() -> AsyncIterator[list[PostgresIndexStore]]:
    stores: list[PostgresIndexStore] = []
    try:
        yield stores
    finally:
        for store in stores:
            await store.close()


@dataclass
class Built:
    retriever: TieredRetriever
    reader: PostgresIndexStore
    reader_t2: PostgresIndexStore


@pytest.fixture
def build_over(indexes: Indexes, opened: list[PostgresIndexStore]):  # type: ignore[no-untyped-def]
    async def build(corpus: RetrievalCorpus, config: TieredConfig = DEFAULT) -> Built:
        database = await indexes.database_for(corpus)
        reader = await PostgresIndexStore.connect(
            database.dsns[migrations.ROLE_READER], min_size=1, max_size=4
        )
        opened.append(reader)
        reader_t2 = await PostgresIndexStore.connect(
            database.dsns[migrations.ROLE_READER_T2], min_size=1, max_size=4
        )
        opened.append(reader_t2)
        retriever = TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2, config=config)
        return Built(retriever, reader, reader_t2)

    return build


CORPUS = corpus_for(standard_corpus(), EMBEDDER)


class TestTieredRetrieverOnPostgres(RetrieverSuite):
    """The whole conformance suite on the real index, relative edges closed."""

    @pytest.fixture
    def case(self, build_over) -> RetrieverCase:  # type: ignore[no-untyped-def]
        async def build(corpus: RetrievalCorpus) -> TieredRetriever:
            return (await build_over(corpus)).retriever

        return RetrieverCase(
            build=build,
            corpus=CORPUS,
            request=standard_request("tiered"),
            filtered=standard_filtered_request("tiered"),
        )


class TestTieredRetrieverOnPostgresWithRelativeEdgesOpen(RetrieverSuite):
    """The whole conformance suite on the real index, ``patient_to_relative`` followed."""

    @pytest.fixture
    def case(self, build_over) -> RetrieverCase:  # type: ignore[no-untyped-def]
        async def build(corpus: RetrievalCorpus) -> TieredRetriever:
            return (await build_over(corpus, OPEN)).retriever

        return RetrieverCase(
            build=build,
            corpus=CORPUS,
            request=standard_request("tiered"),
            filtered=standard_filtered_request("tiered"),
        )


# --- the cost of a retrieval ---------------------------------------------------------------


class Counting:
    """Counts the calls a retriever makes on a store."""

    def __init__(self, store: PostgresIndexStore) -> None:
        self.store = store
        self.calls: list[str] = []

    @property
    def tier2_scope(self) -> bool:
        return self.store.tier2_scope

    def __getattr__(self, name: str) -> Any:
        member = getattr(self.store, name)
        if not callable(member):
            return member

        async def call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append(name)
            return await member(*args, **kwargs)

        return call


@pytest.mark.parametrize("k", [10, 100])
async def test_the_cost_of_a_retrieval_is_bounded_and_measured(build_over, k: int) -> None:  # type: ignore[no-untyped-def]
    built = await build_over(CORPUS, OPEN)
    reader, reader_t2 = Counting(built.reader), Counting(built.reader_t2)
    retriever = TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2, config=OPEN)  # type: ignore[arg-type]
    req = with_changes(standard_request("tiered"), k_per_tier=k)
    scope = Scope(tiers=ALL, ehr_ids=EVERY_EHR)
    ctx = await retriever.retrieve(req, scope)
    items = len(ctx.ranked())
    calls = reader.calls + reader_t2.calls
    hops = OPEN.max_hops
    # meta (twice with Tier 2), two entry searches, at most one neighbours call
    # per hop and tier, and one look-up per listed item of Tiers 0 and 1.
    assert calls.count("search") == 2
    assert calls.count("neighbours") <= 2 * hops
    assert calls.count("get_record") <= len(ctx.tier0) + len(ctx.tier1)
    rounds = 50
    start = time.perf_counter()
    for _ in range(rounds):
        await built.retriever.retrieve(req, scope)
    elapsed = (time.perf_counter() - start) / rounds * 1000
    print(
        f"\ntiered k={k}: {items} items, {len(calls)} store calls "
        f"({', '.join(f'{c} {calls.count(c)}' for c in sorted(set(calls)))}), "
        f"{elapsed:.1f} ms per retrieve"
    )


# --- a scenario with the link builder's edges, on EHRbase --------------------------------------

AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
SNOMED = ["SNOMED-CT", "38341003"]
TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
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


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def example(client: OpenEhrClient, repo_root: Path) -> dict[str, Any]:
    with contextlib.suppress(ConflictError):
        await client.upload_template((repo_root / TEMPLATE_FILE).read_text("utf-8"))
    return await client.get_template_example(TEMPLATE_ID)


@dataclass
class Scenario:
    committed: Committed
    index: IndexDatabase
    reader_dsn: str
    reader_t2_dsn: str
    names: dict[str, str]


@pytest.fixture
async def scenario(
    client: OpenEhrClient, example: dict[str, Any], index_dsn: str
) -> AsyncIterator[Scenario]:
    embedder = HashingEmbedder()
    login = f"strata_test_reader_t2_{secrets.token_hex(6)}"
    password = secrets.token_urlsafe(18)
    try:
        async with index_databases(index_dsn, embedder) as make:
            index = await make()
            statement = await index.admin.fetchval(
                "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L IN ROLE %I', "
                "$1::text, $2::text, $3::text)",
                login,
                password,
                migrations.ROLE_READER_T2,
            )
            await index.admin.execute(statement)
            store = await index.open()
            try:
                await store.update_meta(
                    ingestion_watermark=datetime.now(UTC) - timedelta(seconds=1)
                )
                committed = await commit_scenario(client, example, SCENARIO)
                builder = LinkBuilder(
                    LinkConfig(episode_parent="episodes"),
                    relative_links=committed.relative_links,
                    directory=client,
                )
                report = await run_linked_cycle(
                    client,
                    store,
                    builder=builder,
                    rules=load_rules(),
                    embedder=embedder,
                    as_of=AS_OF,
                    overrides=committed.override_set(),
                    overlap=timedelta(seconds=30),
                )
                assert report.cycle.failed == ()
                names: dict[str, str] = {}
                for ehr_id in committed.ehrs.values():
                    async for stored in store.iter_records(ehr_id=ehr_id):
                        names[stored.record.name] = stored.record.record_id
            finally:
                await store.close()
            t2 = dsn_for(index_dsn, index.name, user=login, password=password)
            yield Scenario(committed, index, index.reader_dsn, t2, names)
    finally:
        server = await asyncpg.connect(index_dsn)
        try:
            statement = await server.fetchval(
                "SELECT format('DROP ROLE IF EXISTS %I', $1::text)", login
            )
            await server.execute(statement)
        finally:
            await server.close()


async def _retriever(
    dsn: str, *, tier2_dsn: str | None = None, config: TieredConfig = DEFAULT
) -> tuple[TieredRetriever, list[PostgresIndexStore]]:
    reader = await PostgresIndexStore.connect(dsn, min_size=1, max_size=2)
    stores = [reader]
    tier2 = None
    if tier2_dsn is not None:
        tier2 = await PostgresIndexStore.connect(tier2_dsn, min_size=1, max_size=2)
        stores.append(tier2)
    return TieredRetriever(reader, HashingEmbedder(), tier2_reader=tier2, config=config), stores


def _request(committed: Committed) -> Any:
    return with_changes(
        standard_request("tiered"),
        ehr_id=committed.ehrs["P"],
        question="SYNTHETIC P-acute",
        k_per_tier=10,
    )


async def test_built_edges_reach_tier1_and_a_reader_without_tier2_sees_nothing_of_it(
    scenario: Scenario,
) -> None:
    committed, names = scenario.committed, scenario.names
    by_id = {v: k for k, v in names.items()}
    req = _request(committed)
    scope = Scope(tiers=frozenset({0, 1}), ehr_ids=frozenset(committed.ehrs.values()))
    blind, stores = await _retriever(scenario.reader_dsn)
    seeing, more = await _retriever(scenario.reader_dsn, tier2_dsn=scenario.reader_t2_dsn)
    try:
        ctx = await blind.retrieve(req, scope)
        assert [by_id[i.record_id] for i in ctx.tier0] == ["P-acute"]
        (chronic,) = ctx.tier1
        assert by_id[chronic.record_id] == "P-chronic"
        kinds = {e.edge_type for e in chronic.reached_by}
        assert kinds >= {"shared_code", "same_folder"}
        assert all(by_id[e.src_record_id] == "P-acute" for e in chronic.reached_by)
        assert ctx.withheld_tiers == (2,) and ctx.tier2 == ()
        # The same caller through a retriever that could read Tier 2: the same result.
        assert await seeing.retrieve(req, scope) == ctx
    finally:
        for store in stores + more:
            await store.close()


async def test_a_tier2_reader_reaches_the_patients_tier2_entry_and_the_relative_only_when_open(
    scenario: Scenario,
) -> None:
    committed, names = scenario.committed, scenario.names
    by_id = {v: k for k, v in names.items()}
    req = _request(committed)
    p, m = committed.ehrs["P"], committed.ehrs["M"]
    closed, s1 = await _retriever(scenario.reader_dsn, tier2_dsn=scenario.reader_t2_dsn)
    opened, s2 = await _retriever(
        scenario.reader_dsn, tier2_dsn=scenario.reader_t2_dsn, config=OPEN
    )
    try:
        patient_only = Scope(tiers=ALL, ehr_ids=frozenset({p}))
        both = Scope(tiers=ALL, ehr_ids=frozenset({p, m}))
        for retriever, scope in ((closed, patient_only), (closed, both), (opened, patient_only)):
            ctx = await retriever.retrieve(req, scope)
            assert [by_id[i.record_id] for i in ctx.tier2] == ["P-mother"]
            (mother,) = ctx.tier2
            assert {e.edge_type for e in mother.reached_by} >= {"same_composition", "shared_code"}
            assert all(i.provenance.ehr_id == p for i in ctx.ranked())
        ctx = await opened.retrieve(req, both)
        assert sorted(by_id[i.record_id] for i in ctx.tier2) == ["M-own", "P-mother"]
        (own,) = [i for i in ctx.tier2 if by_id[i.record_id] == "M-own"]
        (edge,) = own.reached_by
        assert edge.edge_type == "patient_to_relative"
        assert by_id[edge.src_record_id] == "P-mother"
        assert edge.evidence["relative_link"] == "SYNTHETIC-L-P-M"
        # What the caller sees of the relative: the relative's own record, with
        # its provenance (the relative's EHR and composition), as stored.
        assert own.provenance.ehr_id == m
        assert own.provenance.composition_uid == committed.entries["M-own"].uid
        assert own.tiers == frozenset({2}) and own.band is None
        assert own.score < next(i.score for i in ctx.tier2 if i.record_id == edge.src_record_id)
    finally:
        for store in s1 + s2:
            await store.close()
