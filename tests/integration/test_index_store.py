"""Acceptance tests for the asyncpg ``IndexStore`` (issue 22, ADR-0017).

Criterion 1: upsert is idempotent; a record in tiers {0, 1} has one row in each tier.
Criterion 2: ``delete_composition`` removes its records, child rows and edges.
Criterion 3: a quantity filter ``magnitude > 7.0`` with units returns exactly the
expected fixture rows and ignores rows with other units.
Criterion 4: ``fingerprint()`` is independent of insertion order.
Criterion 5: a search without the Tier 2 role cannot return a Tier 2 row.

The store also passes the conformance suite of ``tests/support/index_store_suite.py``,
the one the in-memory reference passes.

Every test runs in a database of its own on the index server of the Compose
stack, created with the migrations and dropped afterwards. The stores connect
as login roles made for the test, each a member of one of the three group
roles of ADR-0017, the way a service connects: the Tier 2 scope comes from the
database's own privileges, never from a flag.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import urllib.parse
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest

from ehr_strata.contracts import (
    IndexStore,
    QuantityPredicate,
    StructuredFilter,
    TierAccessError,
    TierQuery,
)
from ehr_strata.index import migrations
from ehr_strata.index.store import PostgresIndexStore, StoredRecord
from support.index_examples import (
    DIM,
    EHR_A,
    EHR_B,
    coded,
    make_assignment,
    make_record,
    quantity,
    unit_vector,
    versioned_object_id,
)
from support.index_store_suite import (
    BAD_TIERS,
    IndexStoreSuite,
    StorePair,
    assert_refused_tier,
    by_filter,
    by_vector,
    edge,
)
from support.memory_index_store import MemoryIndexStore

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

MODEL_ID = "test/hashing-4"
TIER_SCHEMAS = ("tier0", "tier1", "tier2")
GROUPS = (migrations.ROLE_WRITER, migrations.ROLE_READER, migrations.ROLE_READER_T2)


def _dsn(base: str, database: str, *, user: str | None = None, password: str = "") -> str:
    parts = urllib.parse.urlsplit(base)
    netloc = parts.netloc
    if user is not None:
        host = netloc.rpartition("@")[2]
        netloc = f"{user}:{urllib.parse.quote(password, safe='')}@{host}"
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc, path=f"/{database}"))


@dataclass
class IndexDatabase:
    """A fresh index database with one login per group role."""

    admin: asyncpg.Connection
    """Superuser connection, for looking at the rows behind the store's back."""
    dsns: dict[str, str]
    """DSN of a login that is a member of the group role named by the key."""

    async def open(self, group: str) -> PostgresIndexStore:
        return await PostgresIndexStore.connect(self.dsns[group], min_size=1, max_size=2)

    async def count(self, table: str, record_id: str | None = None) -> int:
        """Rows in ``table``, or rows of ``record_id`` in it. ``table`` is one of ours."""
        if record_id is None:
            return int(await self.admin.fetchval(f"SELECT count(*) FROM {table}"))
        return int(
            await self.admin.fetchval(
                f"SELECT count(*) FROM {table} WHERE record_id = $1", record_id
            )
        )

    async def edge_rows(self, table: str) -> int:
        return int(await self.admin.fetchval(f"SELECT count(*) FROM {table}"))


async def _create_index_database(
    index_dsn: str, fts_config: str, dim: int = DIM
) -> tuple[str, asyncpg.Connection, list[str], str]:
    name = f"strata_test_{secrets.token_hex(8)}"
    server = await asyncpg.connect(index_dsn)
    try:
        await server.execute(f'CREATE DATABASE "{name}" TEMPLATE template0')
    finally:
        await server.close()
    admin = await asyncpg.connect(_dsn(index_dsn, name))
    await migrations.init(admin, model_id=MODEL_ID, dim=dim, fts_config=fts_config)
    password = secrets.token_urlsafe(18)
    logins: list[str] = []
    for group in GROUPS:
        login = f"strata_test_{group.removeprefix('strata_')}_{secrets.token_hex(6)}"
        # Local test login, dropped afterwards. The server quotes the name and
        # the password, so no value is pasted into SQL text here.
        statement = await admin.fetchval(
            "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L IN ROLE %I', $1::text, $2::text, "
            "$3::text)",
            login,
            password,
            group,
        )
        await admin.execute(statement)
        logins.append(login)
    return name, admin, logins, password


async def _drop_index_database(
    index_dsn: str, name: str, admin: asyncpg.Connection, logins: list[str]
) -> None:
    await admin.close()
    server = await asyncpg.connect(index_dsn)
    try:
        await server.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        for login in logins:
            statement = await server.fetchval(
                "SELECT format('DROP ROLE IF EXISTS %I', $1::text)", login
            )
            await server.execute(statement)
    finally:
        await server.close()


@pytest.fixture
async def make_index(index_dsn: str) -> AsyncIterator[Callable[..., Awaitable[IndexDatabase]]]:
    """Return a factory of fresh index databases; all of them are dropped afterwards."""
    made: list[tuple[str, asyncpg.Connection, list[str]]] = []

    async def make(fts_config: str = "simple", dim: int = DIM) -> IndexDatabase:
        name, admin, logins, password = await _create_index_database(index_dsn, fts_config, dim)
        made.append((name, admin, logins))
        return IndexDatabase(
            admin=admin,
            dsns={
                group: _dsn(index_dsn, name, user=login, password=password)
                for group, login in zip(GROUPS, logins, strict=True)
            },
        )

    try:
        yield make
    finally:
        for name, admin, logins in made:
            await _drop_index_database(index_dsn, name, admin, logins)


@pytest.fixture
async def index(make_index: Callable[..., Awaitable[IndexDatabase]]) -> IndexDatabase:
    """A fresh index database (text search configuration ``simple``)."""
    return await make_index()


@pytest.fixture
async def writer(index: IndexDatabase) -> AsyncIterator[PostgresIndexStore]:
    store = await index.open(migrations.ROLE_WRITER)
    try:
        yield store
    finally:
        await store.close()


@pytest.fixture
async def reader(index: IndexDatabase) -> AsyncIterator[PostgresIndexStore]:
    store = await index.open(migrations.ROLE_READER)
    try:
        yield store
    finally:
        await store.close()


@pytest.fixture
async def reader_t2(index: IndexDatabase) -> AsyncIterator[PostgresIndexStore]:
    store = await index.open(migrations.ROLE_READER_T2)
    try:
        yield store
    finally:
        await store.close()


# --- The conformance suite ------------------------------------------------------------------


class TestPostgresIndexStore(IndexStoreSuite):
    """The asyncpg store passes every test the in-memory reference passes.

    ``full`` connects as a member of ``strata_writer``, ``restricted`` as a
    member of ``strata_reader``. The text search configuration is ``simple``,
    the one closest to the reference's exact-word matching; English stemming
    is tested separately below.
    """

    @pytest.fixture
    async def stores(self, writer: PostgresIndexStore, reader: PostgresIndexStore) -> StorePair:
        return StorePair(full=writer, restricted=reader)


def test_the_store_satisfies_the_protocol() -> None:
    assert issubclass(PostgresIndexStore, IndexStore)


# --- Criterion 1: idempotent upsert, one row per tier ----------------------------------------


async def test_a_record_in_tiers_0_and_1_has_one_row_in_each(
    index: IndexDatabase, writer: PostgresIndexStore
) -> None:
    record = make_record(
        1,
        codes=[coded("x1"), coded("x2", path="/data/items[at0003]")],
        quantities=[quantity(7.5), quantity(140.0, "mg/dL", path="/data/items[at0004]/value")],
    )
    assignment = make_assignment(record, {0, 1})

    for _ in range(3):
        await writer.upsert(record, assignment, "text", unit_vector(0))

        for schema, expected in zip(TIER_SCHEMAS, (1, 1, 0), strict=True):
            assert await index.count(f"{schema}.records", record.record_id) == expected
            assert await index.count(f"{schema}.codes", record.record_id) == 2 * expected
            assert await index.count(f"{schema}.quantities", record.record_id) == 2 * expected
        band = await index.admin.fetchval(
            "SELECT band FROM tier0.records WHERE record_id = $1", record.record_id
        )
        assert band == "current"


async def test_upsert_twice_changes_nothing(
    index: IndexDatabase, writer: PostgresIndexStore
) -> None:
    record = make_record(1, codes=[coded("x1")], quantities=[quantity(7.5)])
    target = make_record(2)
    assignment = make_assignment(record, {0, 1})
    await writer.upsert(record, assignment, "text", unit_vector(0))
    await writer.upsert(target, make_assignment(target, {1}), "t", unit_vector(1))
    await writer.replace_edges(EHR_A, [edge(record.record_id, target.record_id)])
    before = await writer.fingerprint()
    edges_before = await index.edge_rows("public.edges")

    await writer.upsert(record, assignment, "text", unit_vector(0))

    assert await writer.fingerprint() == before
    # The rows were updated in place: the trigger that removes the edges of a
    # deleted row did not fire.
    assert await index.edge_rows("public.edges") == edges_before == 2


async def test_upsert_shrinks_the_child_rows(
    index: IndexDatabase, writer: PostgresIndexStore
) -> None:
    record = make_record(1, codes=[coded("x1"), coded("x2")], quantities=[quantity(1.0)])
    await writer.upsert(record, make_assignment(record, {1}), "text", unit_vector(0))
    smaller = make_record(1, codes=[coded("x3")])
    await writer.upsert(smaller, make_assignment(smaller, {1}), "text", unit_vector(0))

    assert await index.count("tier1.codes", record.record_id) == 1
    assert await index.count("tier1.quantities", record.record_id) == 0
    (hit,) = await writer.search(1, by_filter())
    assert hit.codes == smaller.codes
    assert hit.quantities == ()


# --- Criterion 2: delete_composition ------------------------------------------------------


async def test_delete_composition_removes_records_child_rows_and_edges(
    index: IndexDatabase, writer: PostgresIndexStore
) -> None:
    gone = make_record(1, codes=[coded("x1")], quantities=[quantity(8.0)])
    gone_too = make_record(
        1,
        entry_path="/content[openEHR-EHR-OBSERVATION.blood_pressure.v2]",
        quantities=[quantity(120.0, "mm[Hg]")],
    )
    kept, hereditary = make_record(2, codes=[coded("x1")]), make_record(3)
    await writer.upsert(gone, make_assignment(gone, {0, 1}), "a", unit_vector(0))
    await writer.upsert(gone_too, make_assignment(gone_too, {2}), "b", unit_vector(1))
    await writer.upsert(kept, make_assignment(kept, {1}), "c", unit_vector(2))
    await writer.upsert(hereditary, make_assignment(hereditary, {2}), "d", unit_vector(3))
    await writer.replace_edges(
        EHR_A,
        [
            edge(gone.record_id, kept.record_id),
            edge(kept.record_id, gone.record_id),
            edge(gone_too.record_id, kept.record_id),
            edge(hereditary.record_id, gone_too.record_id),
            edge(kept.record_id, hereditary.record_id),
        ],
    )
    assert await index.edge_rows("public.edges") == 4
    assert await index.edge_rows("tier2.edges") == 3

    assert await writer.delete_composition(versioned_object_id(1)) == 2

    for schema in TIER_SCHEMAS:
        for table in ("records", "codes", "quantities"):
            for record in (gone, gone_too):
                assert await index.count(f"{schema}.{table}", record.record_id) == 0
    assert await index.count("tier1.records", kept.record_id) == 1
    assert await index.count("tier1.codes", kept.record_id) == 1
    assert await index.count("tier2.records", hereditary.record_id) == 1
    # Only the edge between the two records that are left remains.
    assert await index.edge_rows("public.edges") == 0
    assert await index.edge_rows("tier2.edges") == 1
    (left,) = await writer.neighbours([kept.record_id], 2, None)
    assert left.hit.record_id == hereditary.record_id


# --- Criterion 3: quantity filters compare numbers, in one unit ---------------------------


QUANTITY_FIXTURE: dict[int, list[tuple[float, str]]] = {
    1: [(6.9, "mmol/L")],
    2: [(7.0, "mmol/L")],
    3: [(7.01, "mmol/L")],
    4: [(8.0, "mmol/L")],
    5: [(12.0, "mmol/L")],  # "12" sorts before "7" as text
    6: [(144.0, "mg/dL")],
    7: [(7.5, "mg/dL")],  # above 7, but in other units
    8: [(5.0, "mmol/L"), (200.0, "mg/dL")],
    9: [(3.0, "mg/dL"), (9.5, "mmol/L")],
    10: [],
}


@pytest.fixture
async def quantity_fixture(writer: PostgresIndexStore) -> dict[int, str]:
    record_ids = {}
    for n, values in QUANTITY_FIXTURE.items():
        record = make_record(
            n,
            quantities=[
                quantity(magnitude, units, path=f"/data/items[at0001]/value[{i}]")
                for i, (magnitude, units) in enumerate(values)
            ],
        )
        await writer.upsert(record, make_assignment(record, {1}), f"r{n}", unit_vector(n % DIM))
        record_ids[n] = record.record_id
    return record_ids


async def test_magnitude_above_7_in_mmol_per_litre(
    writer: PostgresIndexStore, quantity_fixture: dict[int, str]
) -> None:
    above_seven = StructuredFilter(
        quantity=QuantityPredicate(name="Result", operator=">", magnitude=7.0, units="mmol/L")
    )

    hits = await writer.search(1, by_filter(above_seven))

    assert {h.record_id for h in hits} == {quantity_fixture[n] for n in (3, 4, 5, 9)}


@pytest.mark.parametrize(
    ("operator", "magnitude", "magnitude_to", "units"),
    [
        (">", 7.0, None, "mmol/L"),
        (">=", 7.0, None, "mmol/L"),
        ("<", 7.0, None, "mmol/L"),
        ("<=", 7.0, None, "mmol/L"),
        ("=", 7.0, None, "mmol/L"),
        ("between", 7.0, 9.5, "mmol/L"),
        (">", 7.0, None, "mg/dL"),
        ("<", 100.0, None, "mg/dL"),
        (">", 0.0, None, "mmol/l"),  # units are compared exactly: no case folding
    ],
)
async def test_quantity_filters_select_what_the_contract_says(
    writer: PostgresIndexStore,
    quantity_fixture: dict[int, str],
    operator: str,
    magnitude: float,
    magnitude_to: float | None,
    units: str,
) -> None:
    predicate = QuantityPredicate(
        name="Result",
        operator=operator,  # type: ignore[arg-type]
        magnitude=magnitude,
        magnitude_to=magnitude_to,
        units=units,
    )
    expected = set()
    for n, values in QUANTITY_FIXTURE.items():
        stored = make_record(
            n,
            quantities=[
                quantity(m, u, path=f"/data/items[at0001]/value[{i}]")
                for i, (m, u) in enumerate(values)
            ],
        )
        if StructuredFilter(quantity=predicate).matches(stored):
            expected.add(quantity_fixture[n])

    hits = await writer.search(1, by_filter(StructuredFilter(quantity=predicate)))

    assert {h.record_id for h in hits} == expected


async def test_a_quantity_filter_by_code(writer: PostgresIndexStore) -> None:
    hba1c = coded("hba1c", path="/data/items[at0001]/name")
    other = coded("ldl", path="/data/items[at0001]/name")
    coded_match = make_record(1, quantities=[quantity(8.0, code=hba1c)])
    other_code = make_record(2, quantities=[quantity(8.0, code=other)])
    no_code = make_record(3, quantities=[quantity(8.0)])
    for record in (coded_match, other_code, no_code):
        await writer.upsert(record, make_assignment(record, {1}), "t", unit_vector(0))

    by_code = StructuredFilter(
        quantity=QuantityPredicate(code=hba1c, operator=">", magnitude=7.0, units="mmol/L")
    )
    assert [h.record_id for h in await writer.search(1, by_filter(by_code))] == [
        coded_match.record_id
    ]
    # StructuredFilter.code also matches the code of a quantity.
    carried = StructuredFilter(code=hba1c)
    assert [h.record_id for h in await writer.search(1, by_filter(carried))] == [
        coded_match.record_id
    ]


# --- Criterion 4: the fingerprint ------------------------------------------------------------


async def test_two_indexes_filled_in_different_orders_have_one_fingerprint(
    make_index: Callable[..., Awaitable[IndexDatabase]],
) -> None:
    records = [
        make_record(n, codes=[coded(f"x{n}")], quantities=[quantity(float(n))]) for n in range(1, 5)
    ]
    tiers = [{0, 1}, {1}, {2}, {0}]
    edges = [
        edge(records[0].record_id, records[1].record_id),
        edge(records[1].record_id, records[2].record_id, evidence={"code": "local:x2"}),
        edge(records[2].record_id, records[3].record_id, weight=0.25),
        edge(records[0].record_id, records[3].record_id, edge_type="same_folder"),
    ]

    async def fill(record_order: list[int], edge_order: list[int]) -> str:
        index = await make_index()
        store = await index.open(migrations.ROLE_WRITER)
        try:
            for i in record_order:
                await store.upsert(
                    records[i],
                    make_assignment(records[i], tiers[i]),  # type: ignore[arg-type]
                    f"text {i}",
                    unit_vector(i),
                )
            await store.replace_edges(EHR_A, [edges[i] for i in edge_order])
            return await store.fingerprint()
        finally:
            await store.close()

    first = await fill([0, 1, 2, 3], [0, 1, 2, 3])
    second = await fill([3, 1, 0, 2], [2, 0, 3, 1])
    assert first == second
    assert first != await fill([0, 1, 2], [0])


# --- Criterion 5: Tier 2 needs the Tier 2 role ----------------------------------------------


@pytest.fixture
async def with_tier2(writer: PostgresIndexStore) -> dict[str, str]:
    chronic, hereditary, both = make_record(1), make_record(2), make_record(3)
    await writer.upsert(chronic, make_assignment(chronic, {1}), "chronic", unit_vector(0))
    await writer.upsert(hereditary, make_assignment(hereditary, {2}), "chronic", unit_vector(0))
    await writer.upsert(both, make_assignment(both, {1, 2}), "chronic", unit_vector(0))
    await writer.replace_edges(
        EHR_A,
        [
            edge(chronic.record_id, hereditary.record_id),
            edge(hereditary.record_id, chronic.record_id),
            edge(chronic.record_id, both.record_id),
        ],
    )
    return {
        "chronic": chronic.record_id,
        "hereditary": hereditary.record_id,
        "both": both.record_id,
    }


async def test_the_scope_comes_from_the_database_role(
    writer: PostgresIndexStore, reader: PostgresIndexStore, reader_t2: PostgresIndexStore
) -> None:
    assert writer.tier2_scope
    assert reader_t2.tier2_scope
    assert not reader.tier2_scope


async def test_a_reader_without_the_tier2_role_cannot_search_tier2(
    reader: PostgresIndexStore, with_tier2: dict[str, str]
) -> None:
    for query in (
        by_vector(0),
        by_filter(),
        TierQuery(ehr_id=EHR_A, text="chronic", k=10),
    ):
        with pytest.raises(TierAccessError):
            await reader.search(2, query)
    with pytest.raises(TierAccessError):
        await reader.neighbours([with_tier2["chronic"]], 2, None)


async def test_a_reader_without_the_tier2_role_never_sees_a_tier2_row(
    reader: PostgresIndexStore, with_tier2: dict[str, str]
) -> None:
    seen: set[str] = set()
    for tier in (0, 1):
        for query in (
            by_vector(0),
            by_filter(include_past=True),
            TierQuery(ehr_id=EHR_A, text="chronic", k=10, include_past=True),
        ):
            seen |= {h.record_id for h in await reader.search(tier, query)}  # type: ignore[arg-type]
        for start in with_tier2.values():
            found = await reader.neighbours([start], tier, None)  # type: ignore[arg-type]
            seen |= {n.hit.record_id for n in found}
            seen |= {n.edge.src_record_id for n in found}
    # The record in Tier 1 and Tier 2 is seen in Tier 1, as a Tier 1 row.
    assert seen == {with_tier2["chronic"], with_tier2["both"]}
    assert await reader.get_record(with_tier2["hereditary"]) is None
    stored = await reader.get_record(with_tier2["both"])
    assert stored is not None
    assert stored.tiers == frozenset({1})


async def test_the_tier2_reader_sees_tier2(
    reader_t2: PostgresIndexStore, with_tier2: dict[str, str]
) -> None:
    hits = await reader_t2.search(2, by_vector(0))
    assert {h.record_id for h in hits} == {with_tier2["hereditary"], with_tier2["both"]}
    assert all(h.tier == 2 for h in hits)
    found = await reader_t2.neighbours([with_tier2["chronic"]], 2, None)
    assert {n.hit.record_id for n in found} == {with_tier2["hereditary"], with_tier2["both"]}
    stored = await reader_t2.get_record(with_tier2["both"])
    assert stored is not None
    assert stored.tiers == frozenset({1, 2})


async def test_the_database_refuses_tier2_even_if_the_store_is_wrong(
    reader: PostgresIndexStore, with_tier2: dict[str, str]
) -> None:
    # Pretend the store got its scope wrong: the database role still decides.
    reader._tier2 = True
    with pytest.raises(TierAccessError):
        await reader.search(2, by_filter())
    with pytest.raises(TierAccessError):
        await reader.neighbours([with_tier2["chronic"]], 2, None)


async def test_a_reader_cannot_write(
    reader: PostgresIndexStore, with_tier2: dict[str, str]
) -> None:
    record = make_record(9)
    with pytest.raises(PermissionError):
        await reader.upsert(record, make_assignment(record, {1}), "t", unit_vector(0))
    with pytest.raises(PermissionError):
        await reader.delete_composition(versioned_object_id(1))


# --- Lexical search in English -------------------------------------------------------------


async def test_english_text_search_stems_and_ranks(
    make_index: Callable[..., Awaitable[IndexDatabase]],
) -> None:
    index = await make_index("english")
    store = await index.open(migrations.ROLE_WRITER)
    try:
        assert (await store.meta()).fts_config == "english"
        once, twice, other = make_record(1), make_record(2), make_record(3)
        await store.upsert(once, make_assignment(once, {1}), "an inhaler", unit_vector(0))
        await store.upsert(
            twice, make_assignment(twice, {1}), "inhaler; spare inhaler", unit_vector(0)
        )
        await store.upsert(other, make_assignment(other, {1}), "metformin", unit_vector(0))

        hits = await store.search(1, TierQuery(ehr_id=EHR_A, text="inhalers", k=10))

        assert [h.record_id for h in hits] == [twice.record_id, once.record_id]
        assert hits[0].rank is not None and hits[1].rank is not None
        assert hits[0].rank > hits[1].rank
        assert all(h.distance is None for h in hits)
    finally:
        await store.close()


# --- The Tier 0 HNSW index ---------------------------------------------------------------


async def test_a_tier0_vector_search_can_use_the_partial_hnsw_index(
    index: IndexDatabase, writer: PostgresIndexStore
) -> None:
    for n in range(1, 6):
        record = make_record(n)
        await writer.upsert(record, make_assignment(record, {0}), f"t{n}", unit_vector(n % DIM))
    sql, args = writer.search_sql(0, by_vector(0, k=3))
    # The band appears as a literal, which is what lets the planner match the
    # partial index; a bound parameter would not.
    assert "band = 'current'" in sql

    async with index.admin.transaction():
        await index.admin.execute("SET LOCAL enable_seqscan = off")
        await index.admin.execute("SET LOCAL enable_sort = off")
        plan = await index.admin.fetchval(f"EXPLAIN (FORMAT JSON) {sql}", *args)
    assert "records_embedding_hnsw" in json.dumps(plan)


# --- What later issues need: meta, lookup, enumeration --------------------------------------


async def test_meta_is_read_and_the_ingestion_state_written(
    writer: PostgresIndexStore, reader: PostgresIndexStore
) -> None:
    meta = await reader.meta()
    assert (meta.embedding_model_id, meta.embedding_dim, meta.embedding_type) == (
        MODEL_ID,
        DIM,
        "vector",
    )
    assert meta.fts_config == "simple"
    assert (meta.rules_version, meta.as_of, meta.ingestion_watermark) == (None, None, None)

    as_of = datetime(2026, 12, 1, tzinfo=UTC)
    watermark = datetime(2026, 12, 2, 10, 30, tzinfo=UTC)
    await writer.update_meta(rules_version="0.1.0", as_of=as_of)
    await writer.update_meta(ingestion_watermark=watermark)

    meta = await reader.meta()
    assert (meta.rules_version, meta.as_of, meta.ingestion_watermark) == (
        "0.1.0",
        as_of,
        watermark,
    )
    await writer.update_meta(rules_version=None)
    assert (await reader.meta()).rules_version is None
    with pytest.raises(PermissionError):
        await reader.update_meta(rules_version="0.2.0")


async def test_get_record_returns_the_record_in_every_visible_tier(
    writer: PostgresIndexStore,
) -> None:
    record = make_record(1, codes=[coded("x1")], quantities=[quantity(7.25)])
    rules = ("T1-CHRONIC", "T2-HEREDITARY")
    await writer.upsert(
        record, make_assignment(record, {0, 1, 2}, rules_fired=rules), "text", [0.6, 0.8, 0, 0]
    )

    stored = await writer.get_record(record.record_id)

    assert isinstance(stored, StoredRecord)
    assert stored.record == record
    assert stored.text == "text"
    assert stored.vector == pytest.approx((0.6, 0.8, 0.0, 0.0))
    assert stored.tiers == frozenset({0, 1, 2})
    assert stored.hits[0].band == "current"
    assert stored.hits[0].rules_fired == stored.hits[1].rules_fired == ()
    assert stored.hits[2].rules_fired == rules
    assert all(h.provenance == record.provenance for h in stored.hits.values())
    assert await writer.get_record("no-such-record") is None


async def test_iter_records_enumerates_by_tier_and_ehr(writer: PostgresIndexStore) -> None:
    in_0, in_01, in_2 = make_record(1), make_record(2), make_record(3)
    elsewhere = make_record(4, ehr_id=EHR_B)
    for record, tiers in ((in_0, {0}), (in_01, {0, 1}), (in_2, {2}), (elsewhere, {1})):
        await writer.upsert(record, make_assignment(record, tiers), "t", unit_vector(0))  # type: ignore[arg-type]

    async def ids(**kwargs: Any) -> list[str]:
        return [stored.record.record_id async for stored in writer.iter_records(**kwargs)]

    everything = sorted(r.record_id for r in (in_0, in_01, in_2, elsewhere))
    assert await ids() == everything
    assert await ids(batch_size=1) == everything
    assert await ids(tier=0) == sorted([in_0.record_id, in_01.record_id])
    assert await ids(tier=2) == [in_2.record_id]
    assert await ids(ehr_id=EHR_B) == [elsewhere.record_id]
    assert await ids(ehr_id=EHR_A, tier=1) == [in_01.record_id]
    (both,) = [s async for s in writer.iter_records(tier=1, ehr_id=EHR_A)]
    # A record found through one tier still lists every tier it is in.
    assert both.tiers == frozenset({0, 1})


async def test_iter_records_without_the_scope_refuses_tier2(
    reader: PostgresIndexStore, with_tier2: dict[str, str]
) -> None:
    with pytest.raises(TierAccessError):
        [s async for s in reader.iter_records(tier=2)]
    seen = {s.record.record_id: s.tiers async for s in reader.iter_records()}
    assert seen == {with_tier2["chronic"]: frozenset({1}), with_tier2["both"]: frozenset({1})}


async def test_a_stored_record_can_be_upserted_again_unchanged(writer: PostgresIndexStore) -> None:
    # What retier does: read the record back and store it with a new assignment,
    # without the CDR and without embedding the text again.
    record = make_record(1, quantities=[quantity(0.1)])
    await writer.upsert(record, make_assignment(record, {1}), "text", [0.1, 0.2, 0.3, 0.4])
    before = await writer.fingerprint()

    stored = await writer.get_record(record.record_id)
    assert stored is not None
    await writer.upsert(
        stored.record, make_assignment(stored.record, {1}), stored.text, stored.vector
    )

    assert await writer.fingerprint() == before


async def test_the_tier2_reader_cannot_write_either(
    index: IndexDatabase, reader_t2: PostgresIndexStore, with_tier2: dict[str, str]
) -> None:
    # It has the scope, so the store tries; the database role refuses.
    record = make_record(9)
    with pytest.raises(PermissionError):
        await reader_t2.upsert(record, make_assignment(record, {1}), "t", unit_vector(0))
    with pytest.raises(PermissionError):
        await reader_t2.delete_composition(versioned_object_id(1))
    with pytest.raises(PermissionError):
        await reader_t2.replace_edges(EHR_A, [])
    assert await index.count("tier1.records", record.record_id) == 0
    assert await index.edge_rows("public.edges") == 1
    assert await index.edge_rows("tier2.edges") == 3


# --- Review of PR 75: lexical search has the meaning of the reference ------------------------

LEXICAL_TEXTS = {
    1: "metformin 500 mg",
    2: "insulin glargine",
    3: "HbA1c 7.5 mmol/L",
    4: "type-2 diabetes",
    5: "non-smoker",
    6: "e.coli infection",
}

# A question is words, never operators: "or", "-", quotes, "&", "|", "!" and
# ":*" are read as text, and text is split into [a-z0-9]+ after lower-casing,
# so "mmol/L", "7.5", "type-2" and "e.coli" are two words each.
LEXICAL_QUERIES = (
    "metformin or insulin",
    "metformin OR insulin",
    "-metformin",
    "metformin -insulin",
    '"insulin glargine"',
    "insulin & glargine",
    "insulin | metformin",
    "!metformin",
    "metformin:*",
    "(insulin)",
    "glargine insulin",
    "diabetes!!!",
    "mmol",
    "l",
    "mmol/L",
    "MMOL/l",
    "7",
    "5",
    "7.5",
    "5 7",
    "2",
    "type",
    "type-2",
    "coli",
    "e.coli",
    "E.COLI",
    "infection e",
    "non",
    "smoker",
    "non-smoker",
    "hba1c",
    "HbA1c 7.5",
    "500mg",
    "500 mg",
    "-",
    "???",
)


async def _fill_lexical(store: Any) -> dict[int, str]:
    record_ids = {}
    for n, text in LEXICAL_TEXTS.items():
        record = make_record(n)
        await store.upsert(record, make_assignment(record, {1}), text, unit_vector(0))
        record_ids[n] = record.record_id
    return record_ids


async def test_lexical_search_selects_what_the_reference_selects(
    writer: PostgresIndexStore,
) -> None:
    reference = MemoryIndexStore(DIM)
    await _fill_lexical(writer)
    await _fill_lexical(reference)

    differences = {}
    for text in LEXICAL_QUERIES:
        query = TierQuery(ehr_id=EHR_A, text=text, k=50)
        found = {h.record_id for h in await writer.search(1, query)}
        expected = {h.record_id for h in await reference.search(1, query)}
        if found != expected:
            differences[text] = (len(found), len(expected))
    assert differences == {}


async def test_a_question_is_never_read_as_operators(writer: PostgresIndexStore) -> None:
    ids = await _fill_lexical(writer)

    async def found(text: str) -> set[str]:
        return {
            h.record_id for h in await writer.search(1, TierQuery(ehr_id=EHR_A, text=text, k=50))
        }

    assert await found("metformin or insulin") == set()
    assert await found("-metformin") == {ids[1]}
    assert await found("metformin -insulin") == set()
    assert await found("insulin | metformin") == set()
    assert await found("mmol/L") == {ids[3]}
    assert await found("7.5") == {ids[3]}
    assert await found("type-2") == {ids[4]}
    assert await found("e.coli") == {ids[6]}
    assert await found("???") == set()


async def test_english_lexical_search_as_it_behaves(
    make_index: Callable[..., Awaitable[IndexDatabase]],
) -> None:
    # Pinned behaviour of an index built with fts_config 'english'. Where it
    # differs from the reference (stemming, stop words), the test says so.
    index = await make_index("english")
    store = await index.open(migrations.ROLE_WRITER)
    try:
        ids = await _fill_lexical(store)

        async def found(text: str) -> set[str]:
            query = TierQuery(ehr_id=EHR_A, text=text, k=50)
            return {h.record_id for h in await store.search(1, query)}

        # The same as the reference.
        assert await found("metformin or insulin") == set()
        assert await found("-metformin") == {ids[1]}
        assert await found("mmol/L") == {ids[3]}
        assert await found("mmol") == {ids[3]}
        assert await found("7.5") == {ids[3]}
        assert await found("type-2") == {ids[4]}
        assert await found("e.coli") == {ids[6]}
        assert await found("hba1c") == {ids[3]}
        # Not the same: English stems words (the reference finds nothing) ...
        assert await found("infections") == {ids[6]}
        assert await found("smokers") == {ids[5]}
        # ... and drops stop words: a query of stop words only finds nothing,
        # and a stop word in a query is not required.
        assert await found("the") == set()
        assert await found("the insulin") == {ids[2]}
    finally:
        await store.close()


# --- Review of PR 75: test gaps ---------------------------------------------------------------


async def test_a_quantity_of_another_name_in_the_same_units_does_not_match(
    writer: PostgresIndexStore,
) -> None:
    result = make_record(1, quantities=[quantity(8.0)])
    cholesterol = make_record(2, quantities=[quantity(8.0, name="Total cholesterol")])
    for record in (result, cholesterol):
        await writer.upsert(record, make_assignment(record, {1}), "t", unit_vector(0))

    above_seven = StructuredFilter(
        quantity=QuantityPredicate(name="Result", operator=">", magnitude=7.0, units="mmol/L")
    )
    hits = await writer.search(1, by_filter(above_seven))
    assert [h.record_id for h in hits] == [result.record_id]


async def test_the_fingerprint_depends_on_rules_fired(writer: PostgresIndexStore) -> None:
    record = make_record(1)
    await writer.upsert(
        record, make_assignment(record, {1}, rules_fired=("T1-A",)), "t", unit_vector(0)
    )
    first = await writer.fingerprint()
    await writer.upsert(
        record, make_assignment(record, {1}, rules_fired=("T1-B",)), "t", unit_vector(0)
    )
    assert await writer.fingerprint() != first


async def test_the_fingerprint_depends_on_a_tier2_edge(
    index: IndexDatabase, writer: PostgresIndexStore
) -> None:
    chronic, hereditary = make_record(1), make_record(2)
    await writer.upsert(chronic, make_assignment(chronic, {1}), "c", unit_vector(0))
    await writer.upsert(hereditary, make_assignment(hereditary, {2}), "h", unit_vector(1))
    await writer.replace_edges(EHR_A, [edge(chronic.record_id, hereditary.record_id)])
    assert await index.edge_rows("tier2.edges") == 1
    with_edge = await writer.fingerprint()

    await writer.replace_edges(EHR_A, [edge(chronic.record_id, hereditary.record_id, weight=0.5)])
    reweighted = await writer.fingerprint()
    await writer.replace_edges(EHR_A, [])
    without = await writer.fingerprint()

    assert len({with_edge, reweighted, without}) == 3


async def test_an_upsert_that_fails_midway_leaves_nothing_behind(
    index: IndexDatabase, writer: PostgresIndexStore
) -> None:
    record = make_record(1, codes=[coded("x1")], quantities=[quantity(8.0)])
    await writer.upsert(record, make_assignment(record, {0}), "old", unit_vector(0))
    before = await writer.fingerprint()
    # The last statement of the upsert, the Tier 2 quantities, will fail.
    await index.admin.execute(f"REVOKE INSERT ON tier2.quantities FROM {migrations.ROLE_WRITER}")

    with pytest.raises(PermissionError):
        await writer.upsert(record, make_assignment(record, {1, 2}), "new", unit_vector(1))

    await index.admin.execute(f"GRANT INSERT ON tier2.quantities TO {migrations.ROLE_WRITER}")
    assert await writer.fingerprint() == before
    for schema, expected in zip(TIER_SCHEMAS, (1, 0, 0), strict=True):
        assert await index.count(f"{schema}.records", record.record_id) == expected
        assert await index.count(f"{schema}.codes", record.record_id) == expected
        assert await index.count(f"{schema}.quantities", record.record_id) == expected


async def test_replace_edges_cannot_race_a_record_out_of_its_tier(
    index: IndexDatabase, writer: PostgresIndexStore
) -> None:
    source, target = make_record(1), make_record(2)
    await writer.upsert(source, make_assignment(source, {1}), "s", unit_vector(0))
    await writer.upsert(target, make_assignment(target, {1}), "t", unit_vector(1))

    # Another session removes the target and has not committed yet.
    other = await asyncpg.connect(index.dsns[migrations.ROLE_WRITER])
    try:
        removal = other.transaction()
        await removal.start()
        await other.execute("DELETE FROM tier1.records WHERE record_id = $1", target.record_id)
        replacing = asyncio.ensure_future(
            writer.replace_edges(EHR_A, [edge(source.record_id, target.record_id)])
        )
        # Wait until replace_edges either finishes or waits for the other
        # session's row lock; either way the outcome below is decided.
        for _ in range(200):
            if replacing.done():
                break
            waiting = await index.admin.fetchval(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            if waiting:
                break
            await asyncio.sleep(0.05)
        await removal.commit()
        with pytest.raises(ValueError, match="edge"):
            await replacing
    finally:
        await other.close()

    # No edge was stored to a record that is in no tier.
    assert await index.edge_rows("public.edges") == 0


@pytest.mark.parametrize("component", [1e39, -1e39, 3.5e38])
async def test_a_component_beyond_float4_is_refused_before_the_database(
    writer: PostgresIndexStore, component: float
) -> None:
    record = make_record(1)
    with pytest.raises(ValueError, match="range"):
        await writer.upsert(record, make_assignment(record, {1}), "t", [component, 1.0, 0.0, 0.0])
    with pytest.raises(ValueError, match="range"):
        await writer.search(1, by_vector(vector=(component, 1.0, 0.0, 0.0)))


async def test_a_component_that_rounds_to_zero_everywhere_is_refused(
    writer: PostgresIndexStore,
) -> None:
    record = make_record(1)
    with pytest.raises(ValueError, match="zero"):
        await writer.upsert(record, make_assignment(record, {1}), "t", [1e-50, 0.0, 0.0, 0.0])


async def test_a_component_beyond_halfvec_is_refused_before_the_database(
    make_index: Callable[..., Awaitable[IndexDatabase]],
) -> None:
    dim = migrations.MAX_VECTOR_DIM + 1
    index = await make_index(dim=dim)
    store = await index.open(migrations.ROLE_WRITER)
    try:
        assert (await store.meta()).embedding_type == "halfvec"
        record = make_record(1)
        largest = [65504.0] + [0.0] * (dim - 1)
        await store.upsert(record, make_assignment(record, {1}), "t", largest)
        with pytest.raises(ValueError, match="range"):
            await store.upsert(
                record, make_assignment(record, {1}), "t", [70000.0] + [0.0] * (dim - 1)
            )
        (hit,) = await store.search(1, by_filter())
        assert hit.text == "t"
    finally:
        await store.close()


# --- Issue 94: tiers outside the set and strings the index cannot hold, per role ------------


@pytest.mark.parametrize("bad", BAD_TIERS, ids=repr)
async def test_every_role_refuses_a_tier_outside_the_set_before_the_database(
    writer: PostgresIndexStore,
    reader: PostgresIndexStore,
    reader_t2: PostgresIndexStore,
    with_tier2: dict[str, str],
    bad: object,
) -> None:
    # Measured before the fix: strata_reader got PermissionError for -1 (the
    # database refused tier2), strata_reader_t2 and strata_writer a pydantic
    # ValidationError, because -1 selected tier2 and Hit refuses tier=-1, or
    # an empty list when no row matched; -2 and -3 read tier0 and tier1, and 3
    # was an IndexError. Now every role gets the same ValueError.
    for store in (writer, reader, reader_t2):
        for q in (by_vector(0), by_filter(), TierQuery(ehr_id=EHR_A, text="chronic", k=10)):
            outcome: object
            try:
                outcome = await store.search(bad, q)  # type: ignore[arg-type]
            except Exception as exc:
                outcome = exc
            assert_refused_tier(outcome)
            with pytest.raises(ValueError, match="tier"):
                store.search_sql(bad, q)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="tier"):
            await store.neighbours([with_tier2["chronic"]], bad, None)  # type: ignore[arg-type]
        if bad is not None:
            with pytest.raises(ValueError, match="tier"):
                [s async for s in store.iter_records(tier=bad)]  # type: ignore[arg-type]


async def test_a_tier2_capable_role_gives_no_existence_oracle_through_a_bad_tier(
    writer: PostgresIndexStore, reader_t2: PostgresIndexStore
) -> None:
    # Before the fix, tier=-1 answered [] with no Tier 2 row and a
    # ValidationError with one: whether a Tier 2 record exists was readable
    # from the kind of failure. Now the answer is the same either way.
    def outcome_of(exc: BaseException) -> tuple[type[BaseException], str]:
        return type(exc), str(exc)

    seen: list[tuple[type[BaseException], str]] = []
    for filled in (False, True):
        if filled:
            record = make_record(1)
            await writer.upsert(record, make_assignment(record, {2}), "h", unit_vector(0))
        for store in (writer, reader_t2):
            with pytest.raises(ValueError) as refused:
                await store.search(-1, by_filter())  # type: ignore[arg-type]
            seen.append(outcome_of(refused.value))
    assert len(set(seen)) == 1


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"], ids=repr)
async def test_every_role_refuses_an_unstorable_string_before_the_database(
    writer: PostgresIndexStore,
    reader: PostgresIndexStore,
    reader_t2: PostgresIndexStore,
    with_tier2: dict[str, str],
    bad: str,
) -> None:
    # Before the fix NUL reached the driver (CharacterNotInRepertoireError)
    # and a lone surrogate failed to encode in asyncpg (DataError).
    unstorable = StructuredFilter(
        quantity=QuantityPredicate(name="Result", operator=">", magnitude=1.0, units=bad)
    )
    for store, tiers in ((writer, (0, 1, 2)), (reader_t2, (0, 1, 2)), (reader, (0, 1))):
        for tier in tiers:
            with pytest.raises(ValueError, match="units") as refused:
                await store.search(tier, by_filter(unstorable))  # type: ignore[arg-type]
            assert not isinstance(refused.value, asyncpg.PostgresError)
            with pytest.raises(ValueError, match="units"):
                store.search_sql(tier, by_filter(unstorable))  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="record_ids"):
                await store.neighbours([with_tier2["chronic"], bad], tier, None)  # type: ignore[arg-type]
    with pytest.raises(TierAccessError):
        await reader.search(2, by_filter(unstorable))
    for store in (writer, reader, reader_t2):
        with pytest.raises(ValueError, match="record_id"):
            await store.get_record(with_tier2["chronic"] + bad)
