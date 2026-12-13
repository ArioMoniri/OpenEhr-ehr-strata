"""Acceptance tests for the flat vector mode on the real index (issue 35; ADR-0022, ADR-0017).

Criterion 1: the result equals the top ``k_per_tier`` of the per-tier
searches merged by distance; Tier 2 is not copied into a shared index.
Criterion 2: without the Tier 2 scope no Tier 2 item is returned and
``withheld_tiers`` says so.
Criterion 3: every item carries its provenance.

The retriever also passes the whole conformance suite of
``support.retriever_suite`` here, on PostgreSQL with pgvector: the suite's
``build`` loads each corpus it asks for into a database of its own through
the store's write path (``upsert``, ``replace_edges``, ``update_meta``) as a
member of ``strata_writer``, and the retriever reads it the way a service
does, as a member of ``strata_reader`` for Tiers 0 and 1 and of
``strata_reader_t2`` for Tier 2. The Tier 2 scope of each store comes from
the database's own privileges.

A database is made once per corpus and test session and dropped at the end,
with its logins; the stores are opened for each test and closed after it.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import secrets
import urllib.parse
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import asyncpg
import pytest

from ehr_strata.contracts import (
    IndexVersion,
    RetrievalRequest,
    Scope,
    Tier,
    TierAccessError,
    plan_tiers,
)
from ehr_strata.embed import HashingEmbedder
from ehr_strata.index import migrations
from ehr_strata.index.store import PostgresIndexStore
from ehr_strata.retrieval.filters import filtered_query
from ehr_strata.retrieval.flat_vector import EmbedderMismatchError, FlatVectorRetriever
from support.fake_retriever import (
    EHR_A,
    EHR_B,
    EHR_C,
    standard_corpus,
    standard_filtered_request,
    standard_request,
)
from support.retriever_suite import (
    RetrievalCorpus,
    RetrieverCase,
    RetrieverSuite,
    request_variants,
    with_changes,
)
from support.vector_corpus import (
    DEFAULT_FTS_CONFIG,
    corpus_for,
    extended_corpus,
    past_allowed,
    upsert_corpus,
)

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

EMBEDDER = HashingEmbedder(dim=64)
GROUPS = (migrations.ROLE_WRITER, migrations.ROLE_READER, migrations.ROLE_READER_T2)
ALL: frozenset[Tier] = frozenset({0, 1, 2})
EVERY_EHR = frozenset({EHR_A, EHR_B, EHR_C})


def _dsn(base: str, database: str, *, user: str | None = None, password: str = "") -> str:
    parts = urllib.parse.urlsplit(base)
    netloc = parts.netloc
    if user is not None:
        host = netloc.rpartition("@")[2]
        netloc = f"{user}:{urllib.parse.quote(password, safe='')}@{host}"
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc, path=f"/{database}"))


def _key(corpus: RetrievalCorpus) -> str:
    """What identifies a corpus's database: its records and its index version."""
    version = None if corpus.index_version is None else corpus.index_version.model_dump_json()
    return json.dumps([sorted(r.record_id for r in corpus.records), version])


@dataclass
class _Database:
    name: str
    dsns: dict[str, str]
    """DSN of a login that is a member of the group role named by the key."""


class Indexes:
    """Index databases on the stack's server, one per corpus, made on first use."""

    def __init__(self, server_dsn: str) -> None:
        self.server_dsn = server_dsn
        self.made: dict[str, _Database] = {}
        self.logins: list[str] = []

    async def database_for(self, corpus: RetrievalCorpus) -> _Database:
        """Return the database holding ``corpus``, loading it through the store the first time."""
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
        admin = await asyncpg.connect(_dsn(self.server_dsn, name))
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
                # The server quotes the name and the password; nothing is pasted into SQL.
                statement = await admin.fetchval(
                    "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L IN ROLE %I', "
                    "$1::text, $2::text, $3::text)",
                    login,
                    password,
                    group,
                )
                await admin.execute(statement)
                self.logins.append(login)
                database.dsns[group] = _dsn(self.server_dsn, name, user=login, password=password)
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
        """Drop every database made and every login."""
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
    """The databases of this module; all are dropped, with their logins, at its end."""
    made = Indexes(stack.index_dsn)
    try:
        yield made
    finally:
        asyncio.run(made.drop_all())


@dataclass
class Opened:
    """The stores opened for one test, closed after it."""

    stores: list[PostgresIndexStore]

    async def open(self, dsn: str) -> PostgresIndexStore:
        store = await PostgresIndexStore.connect(dsn, min_size=1, max_size=4)
        self.stores.append(store)
        return store


@pytest.fixture
async def opened() -> AsyncIterator[Opened]:
    stores = Opened([])
    try:
        yield stores
    finally:
        for store in stores.stores:
            await store.close()


@dataclass
class Built:
    retriever: FlatVectorRetriever
    reader: PostgresIndexStore
    reader_t2: PostgresIndexStore
    database: _Database


@pytest.fixture
def build_over(indexes: Indexes, opened: Opened):  # type: ignore[no-untyped-def]
    async def build(corpus: RetrievalCorpus) -> Built:
        database = await indexes.database_for(corpus)
        reader = await opened.open(database.dsns[migrations.ROLE_READER])
        reader_t2 = await opened.open(database.dsns[migrations.ROLE_READER_T2])
        retriever = FlatVectorRetriever(reader, EMBEDDER, tier2_reader=reader_t2)
        return Built(retriever, reader, reader_t2, database)

    return build


CORPUS = corpus_for(standard_corpus(), EMBEDDER)
EXTENDED = corpus_for(extended_corpus(), EMBEDDER)


class TestFlatVectorRetrieverOnPostgres(RetrieverSuite):
    """The whole conformance suite, on the real index."""

    @pytest.fixture
    def case(self, build_over) -> RetrieverCase:  # type: ignore[no-untyped-def]
        async def build(corpus: RetrievalCorpus) -> FlatVectorRetriever:
            return (await build_over(corpus)).retriever

        return RetrieverCase(
            build=build,
            corpus=CORPUS,
            request=standard_request("flat_vector"),
            filtered=standard_filtered_request("flat_vector"),
        )


# --- criterion 1 -------------------------------------------------------------------------------


async def _per_tier_reference(
    built: Built, req: RetrievalRequest, scope: Scope
) -> dict[Tier, list[tuple[str, float]]]:
    """Each searched tier searched on its own by the store, then cut per tier.

    The store with the Tier 2 scope searches every tier with a large k; a
    record already listed under a lower tier is left out of a higher one,
    and so is a record of the ``past`` band of Tier 0 when Tier 0 is in the
    scope and the request has neither a filter nor primacy (ADR-0013);
    then the first ``k_per_tier`` are kept.
    """
    (vector,) = EMBEDDER.embed([req.question])
    listed: set[str] = set()
    expected: dict[Tier, list[tuple[str, float]]] = {0: [], 1: [], 2: []}
    for tier in plan_tiers(req, scope).searched:
        q = filtered_query(req.ehr_id, req.filters, k=10_000, vector=vector)
        kept = []
        for hit in await built.reader_t2.search(tier, q):
            stored = await built.reader_t2.get_record(hit.record_id)
            assert stored is not None
            in_past = (
                0 in scope.tiers
                and 0 in stored.hits
                and stored.hits[0].band == "past"
                and not past_allowed(req)
            )
            if hit.record_id not in listed and not in_past:
                assert hit.distance is not None
                kept.append((hit.record_id, -hit.distance))
        expected[tier] = kept[: req.k_per_tier]
        listed |= {key for key, _ in expected[tier]}
    return expected


@pytest.mark.parametrize("corpus", [CORPUS, EXTENDED], ids=["standard", "extended"])
async def test_result_is_the_per_tier_searches_merged_by_distance(  # type: ignore[no-untyped-def]
    build_over, corpus: RetrievalCorpus
) -> None:
    built = await build_over(corpus)
    scopes = [
        frozenset(tiers) for size in range(4) for tiers in itertools.combinations((0, 1, 2), size)
    ]
    requests = [
        standard_request("flat_vector"),
        standard_filtered_request("flat_vector"),
        with_changes(standard_request("flat_vector"), time={"primacy": 1.0}),
    ]
    for base, tiers, max_tier, k in itertools.product(requests, scopes, (0, 1, 2), (1, 2, 10)):
        req = with_changes(base, max_tier=max_tier, k_per_tier=k)
        scope = Scope(tiers=tiers, ehr_ids=EVERY_EHR)
        ctx = await built.retriever.retrieve(req, scope)
        got = {t: [(i.record_id, i.score) for i in ctx.in_tier(t)] for t in (0, 1, 2)}
        assert got == await _per_tier_reference(built, req, scope), (sorted(tiers), max_tier, k)
        merged = sorted((-score, key) for lst in got.values() for key, score in lst)
        assert [key for _, key in merged] == [i.record_id for i in ctx.ranked()]


async def test_tier2_is_not_copied_into_a_shared_index(build_over, index_dsn: str) -> None:  # type: ignore[no-untyped-def]
    built = await build_over(CORPUS)
    ctx = await built.retriever.retrieve(
        with_changes(standard_request("flat_vector"), k_per_tier=100),
        Scope(tiers=ALL, ehr_ids=EVERY_EHR),
    )
    tier2_ids = [i.record_id for i in ctx.tier2]
    assert tier2_ids, "the example gives no Tier 2 item"
    admin = await asyncpg.connect(_dsn(index_dsn, built.database.name))
    try:
        for record_id in tier2_ids:
            assert (
                await admin.fetchval(
                    "SELECT count(*) FROM tier2.records WHERE record_id = $1", record_id
                )
                == 1
            )
            for table in ("tier0.records", "tier1.records"):
                count = await admin.fetchval(
                    f"SELECT count(*) FROM {table} WHERE record_id = $1", record_id
                )
                assert count == 0, f"Tier 2 record {record_id} is also in {table}"
        tables = await admin.fetch(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_schema NOT IN ('pg_catalog', 'information_schema') "
            "AND table_type = 'BASE TABLE' ORDER BY 1, 2"
        )
        # No table of the retriever's own: the index's schema is all there is.
        assert {r["table_schema"] for r in tables} <= {"public", "tier0", "tier1", "tier2"}
    finally:
        await admin.close()
    # The store that reads Tiers 0 and 1 cannot read Tier 2 at all.
    assert built.reader.tier2_scope is False
    with pytest.raises(TierAccessError):
        await built.reader.search(2, filtered_query(EHR_A, (), k=1))


# --- criterion 2 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tiers", [frozenset(), frozenset({0}), frozenset({1}), frozenset({0, 1})], ids=str
)
async def test_without_the_tier2_scope_tier2_is_withheld(
    build_over, tiers: frozenset[Tier]
) -> None:  # type: ignore[no-untyped-def]
    built = await build_over(CORPUS)
    # A retriever with no Tier 2 store at all: the database itself refuses
    # every Tier 2 read of the one it has.
    blind = FlatVectorRetriever(built.reader, EMBEDDER)
    case = RetrieverCase(
        build=None,  # type: ignore[arg-type]
        corpus=CORPUS,
        request=standard_request("flat_vector"),
        filtered=standard_filtered_request("flat_vector"),
    )
    scope = Scope(tiers=tiers, ehr_ids=EVERY_EHR)
    for (label, req), max_tier in itertools.product(request_variants(case), (0, 1, 2)):
        req = with_changes(req, max_tier=max_tier)
        ctx = await built.retriever.retrieve(req, scope)
        assert 2 in ctx.withheld_tiers, label
        assert ctx.withheld_tiers == tuple(t for t in (0, 1, 2) if t not in tiers), label
        assert not ctx.tier2 and all(2 not in i.tiers for i in ctx.ranked()), label
        assert await blind.retrieve(req, scope) == ctx, label


# --- criterion 3 -------------------------------------------------------------------------------


async def test_every_item_carries_its_provenance(build_over) -> None:  # type: ignore[no-untyped-def]
    built = await build_over(CORPUS)
    for req in (standard_request("flat_vector"), standard_filtered_request("flat_vector")):
        ctx = await built.retriever.retrieve(
            with_changes(req, k_per_tier=100), Scope(tiers=ALL, ehr_ids=EVERY_EHR)
        )
        assert ctx.ranked()
        for item in ctx.ranked():
            record = CORPUS.record(item.record_id)
            assert item.provenance == record.provenance
            assert item.provenance.composition_uid == record.provenance.composition_uid
            assert item.provenance.entry_path == record.provenance.entry_path
            assert item.quantities == record.quantities


# --- the index's embedder ----------------------------------------------------------------------


async def test_an_embedder_other_than_the_index_model_is_refused(build_over) -> None:  # type: ignore[no-untyped-def]
    built = await build_over(CORPUS)
    other = FlatVectorRetriever(built.reader, HashingEmbedder(dim=32), tier2_reader=built.reader_t2)
    with pytest.raises(EmbedderMismatchError):
        await other.retrieve(standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=EVERY_EHR))


async def test_the_index_version_comes_from_the_meta(build_over) -> None:  # type: ignore[no-untyped-def]
    built = await build_over(CORPUS)
    ctx = await built.retriever.retrieve(
        standard_request("flat_vector"), Scope(tiers=frozenset(), ehr_ids=EVERY_EHR)
    )
    meta = await built.reader.meta()
    assert ctx.index_version == IndexVersion(
        rules_version=meta.rules_version or "",
        as_of=meta.as_of,  # type: ignore[arg-type]
        embedding_model_id=meta.embedding_model_id,
        fts_config=meta.fts_config,
        ingestion_watermark=meta.ingestion_watermark,
    )
    assert ctx.index_version == CORPUS.version()
