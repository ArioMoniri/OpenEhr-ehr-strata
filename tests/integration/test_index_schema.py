"""Acceptance tests for the index schema (issue 20, SPEC section 8, ADR-0003, ADR-0017).

Criterion 1: the migrations create schemas ``tier0``, ``tier1``, ``tier2``, the
child tables, the edge tables, ``meta`` and one HNSW index per tier.
Criterion 2: ``strata_reader`` gets permission denied on any object in
``tier2``; ``strata_reader_t2`` can read it.
Criterion 3: quantities are ``double precision`` with a units column; no
numeric value is stored only as text.

Every test runs in a database of its own, created on the index server of the
Compose stack and dropped afterwards, so the tests can be repeated and can
share a server. The three roles belong to the server, not to a database; the
migrations create them once and the tests leave them in place.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import urllib.parse
from collections.abc import AsyncIterator
from typing import Any, get_args

import asyncpg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ehr_strata.contracts import EdgeType, Quantity, QuantityPredicate
from ehr_strata.index import migrations

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

MODEL_ID = "test/hashing-4"
DIM = 4
TIERS = ("tier0", "tier1", "tier2")
TIER_TABLES = ("records", "codes", "quantities")
EHR_ID = "11111111-1111-4111-8111-111111111111"
OBJECT_ID = "c0000000-0000-4000-8000-00000000000{n}"


def _with_database(dsn: str, name: str, *, user: str | None = None, password: str = "") -> str:
    parts = urllib.parse.urlsplit(dsn)
    netloc = parts.netloc
    if user is not None:
        host = netloc.rpartition("@")[2]
        netloc = f"{user}:{urllib.parse.quote(password, safe='')}@{host}"
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc, path=f"/{name}"))


async def _create_database(index_dsn: str) -> str:
    name = f"strata_test_{secrets.token_hex(8)}"
    admin = await asyncpg.connect(index_dsn)
    try:
        await admin.execute(f'CREATE DATABASE "{name}" TEMPLATE template0')
    finally:
        await admin.close()
    return name


async def _drop_database(index_dsn: str, name: str) -> None:
    admin = await asyncpg.connect(index_dsn)
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await admin.close()


@pytest.fixture
async def empty_dsn(index_dsn: str) -> AsyncIterator[str]:
    """DSN of a new, empty database on the index server."""
    name = await _create_database(index_dsn)
    try:
        yield _with_database(index_dsn, name)
    finally:
        await _drop_database(index_dsn, name)


@pytest.fixture
async def empty(empty_dsn: str) -> AsyncIterator[asyncpg.Connection]:
    """Superuser connection to a new database in which nothing has run."""
    connection = await asyncpg.connect(empty_dsn)
    try:
        yield connection
    finally:
        await connection.close()


@pytest.fixture
async def db(empty: asyncpg.Connection) -> asyncpg.Connection:
    """Superuser connection to a new database with the migrations applied."""
    await migrations.init(empty, model_id=MODEL_ID, dim=DIM)
    return empty


def vector_text(values: list[float]) -> str:
    """pgvector's text form; no helper package is needed to pass a vector."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def record_row(n: int = 1, **changes: Any) -> dict[str, Any]:
    """Columns of one ``records`` row. A value of ``...`` leaves the column out."""
    object_id = OBJECT_ID.format(n=n)
    row: dict[str, Any] = {
        "record_id": f"{n:064x}",
        "ehr_id": EHR_ID,
        "composition_uid": f"{object_id}::local.ehrbase.org::1",
        "entry_path": "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]",
        "template_id": "strata.test.v0",
        "archetype_node_id": "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
        "time_committed": "2026-11-30T09:00:00+00:00",
        "entry_time": "2026-11-30T08:00:00+00:00",
        "band": None,
        "text": f"entry {n}",
        "embedding": vector_text([1.0, 0.0, 0.0, 0.0]),
        "rules_fired": "{T-TEST}",
        "as_of": "2026-12-01T00:00:00+00:00",
    }
    row |= changes
    if "record" not in changes:
        # The whole CanonicalRecord as JSON. The database checks only that it
        # names the same record and the same place as the columns beside it.
        row["record"] = json.dumps(
            {
                "record_id": row["record_id"],
                "provenance": {
                    "composition_uid": row["composition_uid"],
                    "entry_path": row["entry_path"],
                },
                "rm_type": "EVALUATION",
                "qualifiers": {"course_label": "at0094"},
            },
            default=lambda value: None,
        )
    return {column: value for column, value in row.items() if value is not ...}


CASTS = {
    "record": "jsonb",
    "ehr_id": "uuid",
    "time_committed": "timestamptz",
    "entry_time": "timestamptz",
    "as_of": "timestamptz",
    "rules_fired": "text[]",
    "evidence": "jsonb",
    "src_tier": "smallint",
    "dst_tier": "smallint",
    "weight": "double precision",
    "ordinal": "integer",
    "magnitude": "double precision",
}


async def insert(connection: asyncpg.Connection, table: str, row: dict[str, Any]) -> None:
    """Insert ``row``; every value travels as text and is converted by the server."""
    placeholders = []
    for i, column in enumerate(row, start=1):
        kind = CASTS.get(column, "text")
        if column == "embedding":
            # "vector" or "halfvec". The text form is all that is needed to pass one.
            kind = await connection.fetchval("SELECT embedding_type FROM public.meta")
        placeholders.append(f"${i}::text::{kind}")
    await connection.execute(
        f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(placeholders)})",
        *[None if value is None else str(value) for value in row.values()],
    )


async def insert_record(
    connection: asyncpg.Connection, tier: str, n: int = 1, **changes: Any
) -> str:
    """Insert record ``n`` into ``tier`` and return its ``record_id``."""
    if tier == "tier0":
        changes.setdefault("band", "current")
    row = record_row(n, **changes)
    await insert(connection, f"{tier}.records", row)
    return str(row.get("record_id"))


def quantity_row(
    record_id: str, magnitude: Any, units: str = "mmol/L", **changes: Any
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "record_id": record_id,
        "ordinal": 0,
        "name": "Result",
        "magnitude": magnitude,
        "units": units,
        "path": "/data/items[at0001]/value",
    }
    row |= changes
    return {column: value for column, value in row.items() if value is not ...}


def edge_row(src_tier: int, dst_tier: int, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "ehr_id": EHR_ID,
        "src_record_id": f"{1:064x}",
        "dst_record_id": f"{2:064x}",
        "src_tier": src_tier,
        "dst_tier": dst_tier,
        "edge_type": "shared_code",
        "source": "shared_codes",
        "evidence": json.dumps({"code": "local:x1"}),
        "weight": 1.0,
    }
    row |= changes
    return {column: value for column, value in row.items() if value is not ...}


async def relations(connection: asyncpg.Connection) -> set[str]:
    """Every table, view, sequence and index outside the system schemas, except pgvector's own."""
    rows = await connection.fetch(
        """
        SELECT n.nspname || '.' || c.relname AS name
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname NOT LIKE 'pg\\_%'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
          AND NOT EXISTS (
              SELECT 1 FROM pg_depend d
              WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e')
        """
    )
    return {row["name"] for row in rows}


EXPECTED_RELATIONS = {f"{tier}.{table}" for tier in TIERS for table in TIER_TABLES} | {
    "tier2.edges",
    "public.edges",
    "public.meta",
    "public.schema_migrations",
}


# --- Criterion 1: what the migrations create --------------------------------------


async def test_migrations_create_the_tier_schemas_and_tables(db: asyncpg.Connection) -> None:
    schemas = await db.fetch("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'tier%'")
    assert {row["nspname"] for row in schemas} == set(TIERS)
    # Exactly these: no clinical data has anywhere else to go.
    assert await relations(db) == EXPECTED_RELATIONS


async def test_the_three_tiers_have_tables_of_the_same_shape(db: asyncpg.Connection) -> None:
    async def shape(schema: str) -> list[tuple[Any, ...]]:
        rows = await db.fetch(
            """
            SELECT table_name, column_name, ordinal_position, data_type, udt_name,
                   is_nullable, is_generated
            FROM information_schema.columns
            WHERE table_schema = $1 AND table_name = ANY($2::text[])
            ORDER BY table_name, ordinal_position
            """,
            schema,
            list(TIER_TABLES),
        )
        return [tuple(row.values()) for row in rows]

    tier0 = await shape("tier0")
    assert tier0
    assert await shape("tier1") == tier0
    assert await shape("tier2") == tier0


async def test_records_have_the_columns_of_the_spec(db: asyncpg.Connection) -> None:
    rows = await db.fetch(
        """
        SELECT column_name, format_type(a.atttypid, a.atttypmod) AS type
        FROM information_schema.columns c
        JOIN pg_attribute a
          ON a.attrelid = 'tier1.records'::regclass AND a.attname = c.column_name
        WHERE c.table_schema = 'tier1' AND c.table_name = 'records'
        """
    )
    columns = {row["column_name"]: row["type"] for row in rows}
    assert columns == {
        "record_id": "text",
        "ehr_id": "uuid",
        "composition_uid": "text",
        "versioned_object_id": "text",
        "entry_path": "text",
        "template_id": "text",
        "archetype_node_id": "text",
        "time_committed": "timestamp with time zone",
        "entry_time": "timestamp with time zone",
        "band": "text",
        "text": "text",
        "record": "jsonb",
        "embedding": f"vector({DIM})",
        "fts": "tsvector",
        "rules_fired": "text[]",
        "as_of": "timestamp with time zone",
    }


async def test_there_is_one_hnsw_index_per_tier(db: asyncpg.Connection) -> None:
    rows = await db.fetch(
        """
        SELECT n.nspname AS schema, t.relname AS tbl, am.amname AS method,
               opc.opcname AS opclass, a.attname AS col,
               pg_get_expr(i.indpred, i.indrelid) AS predicate
        FROM pg_index i
        JOIN pg_class c ON c.oid = i.indexrelid
        JOIN pg_class t ON t.oid = i.indrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        JOIN pg_am am ON am.oid = c.relam
        JOIN pg_opclass opc ON opc.oid = i.indclass[0]
        JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = i.indkey[0]
        WHERE am.amname = 'hnsw'
        """
    )
    found = {row["schema"]: dict(row) for row in rows}
    assert len(rows) == 3
    assert set(found) == set(TIERS)
    for row in rows:
        assert (row["tbl"], row["col"], row["opclass"]) == (
            "records",
            "embedding",
            "vector_cosine_ops",
        )
    # ADR-0013: only the current band of Tier 0 holds entry points.
    assert found["tier0"]["predicate"] == "(band = 'current'::text)"
    assert found["tier1"]["predicate"] is None
    assert found["tier2"]["predicate"] is None


async def test_nearest_neighbours_come_back_in_cosine_order(db: asyncpg.Connection) -> None:
    vectors = {1: [1.0, 0.0, 0.0, 0.0], 2: [0.8, 0.6, 0.0, 0.0], 3: [0.0, 1.0, 0.0, 0.0]}
    for n, vector in vectors.items():
        await insert_record(db, "tier1", n, embedding=vector_text(vector))
    rows = await db.fetch(
        "SELECT record_id, embedding <=> $1::text::vector AS distance "
        "FROM tier1.records ORDER BY distance LIMIT 3",
        vector_text([1.0, 0.0, 0.0, 0.0]),
    )
    assert [row["record_id"] for row in rows] == [f"{n:064x}" for n in (1, 2, 3)]
    assert [row["distance"] for row in rows] == pytest.approx([0.0, 0.2, 1.0], abs=1e-6)


async def test_the_hnsw_index_serves_a_nearest_neighbour_query(db: asyncpg.Connection) -> None:
    for n in range(1, 6):
        await insert_record(db, "tier2", n, embedding=vector_text([1.0, n / 10, 0.0, 0.0]))
    async with db.transaction():
        await db.execute("SET LOCAL enable_seqscan = off")
        plan = await db.fetch(
            "EXPLAIN SELECT record_id FROM tier2.records "
            "ORDER BY embedding <=> '[1,0,0,0]'::vector LIMIT 2"
        )
    assert "records_embedding_hnsw" in "\n".join(row[0] for row in plan)


async def test_meta_records_the_model_and_the_dimension(db: asyncpg.Connection) -> None:
    meta = await migrations.read_meta(db)
    assert meta is not None
    assert (meta.embedding_model_id, meta.embedding_dim, meta.embedding_type) == (
        MODEL_ID,
        DIM,
        "vector",
    )
    assert (meta.rules_version, meta.as_of, meta.ingestion_watermark) == (None, None, None)
    assert meta.fts_config == "english"
    assert await db.fetchval("SELECT count(*) FROM public.meta") == 1
    # One index, one model: a second row is refused.
    with pytest.raises(asyncpg.PostgresError):
        await db.execute(
            "INSERT INTO public.meta "
            "(singleton, embedding_model_id, embedding_dim, embedding_type, fts_config)"
            " VALUES (false, 'other', 8, 'vector', 'english')"
        )
    with pytest.raises(asyncpg.UniqueViolationError):
        await db.execute(
            "INSERT INTO public.meta "
            "(embedding_model_id, embedding_dim, embedding_type, fts_config)"
            " VALUES ('other', 8, 'vector', 'english')"
        )


async def test_the_text_is_indexed_for_full_text_search(db: asyncpg.Connection) -> None:
    await insert_record(db, "tier1", 1, text="Fracture of the left radius")
    await insert_record(db, "tier1", 2, text="Metformin 500 mg")
    # fts is generated from text; it is never written.
    rows = await db.fetch(
        "SELECT record_id FROM tier1.records WHERE fts @@ plainto_tsquery('english', 'fractures')"
    )
    assert [row["record_id"] for row in rows] == [f"{1:064x}"]
    with pytest.raises(asyncpg.PostgresError):
        await insert_record(db, "tier1", 3, fts="made up")
    methods = await db.fetch(
        "SELECT schemaname FROM pg_indexes WHERE indexdef LIKE '%USING gin (fts)%'"
    )
    assert {row["schemaname"] for row in methods} == set(TIERS)


# --- Versioned, idempotent, droppable (invariant I1) ----------------------------------


async def test_init_applies_every_migration_once(empty: asyncpg.Connection) -> None:
    assert await migrations.schema_version(empty) is None
    known = [m.version for m in migrations.load_migrations()]

    first = await migrations.init(empty, model_id=MODEL_ID, dim=DIM)
    before = await empty.fetch("SELECT * FROM public.schema_migrations ORDER BY version")
    second = await migrations.init(empty, model_id=MODEL_ID, dim=DIM)
    after = await empty.fetch("SELECT * FROM public.schema_migrations ORDER BY version")

    assert list(first) == known
    assert list(second) == []
    assert before == after
    assert [row["version"] for row in after] == known
    assert [row["checksum"] for row in after] == [m.checksum for m in migrations.load_migrations()]
    assert await migrations.schema_version(empty) == known[-1]


async def test_init_keeps_the_data(db: asyncpg.Connection) -> None:
    await insert_record(db, "tier1", 1)
    await migrations.init(db, model_id=MODEL_ID, dim=DIM)
    assert await db.fetchval("SELECT count(*) FROM tier1.records") == 1


async def test_drop_all_leaves_nothing_and_init_rebuilds(db: asyncpg.Connection) -> None:
    await insert_record(db, "tier2", 1)

    await migrations.drop_all(db)

    assert await relations(db) == set()
    assert await db.fetch("SELECT 1 FROM pg_namespace WHERE nspname LIKE 'tier%'") == []
    assert await migrations.schema_version(db) is None
    assert await migrations.read_meta(db) is None
    await migrations.drop_all(db)  # nothing to drop is not an error

    await migrations.init(db, model_id=MODEL_ID, dim=DIM)
    assert await relations(db) == EXPECTED_RELATIONS
    assert await db.fetchval("SELECT count(*) FROM tier2.records") == 0


async def test_a_failed_init_leaves_nothing_behind(empty: asyncpg.Connection) -> None:
    with pytest.raises(ValueError, match="dim"):
        await migrations.init(empty, model_id=MODEL_ID, dim=4001)
    with pytest.raises(ValueError, match="model_id"):
        await migrations.init(empty, model_id="", dim=DIM)
    assert await relations(empty) == set()


async def test_an_edited_migration_is_detected(db: asyncpg.Connection) -> None:
    await db.execute("UPDATE public.schema_migrations SET checksum = 'edited' WHERE version = 1")
    with pytest.raises(migrations.MigrationError, match="0001"):
        await migrations.init(db, model_id=MODEL_ID, dim=DIM)


async def test_a_database_newer_than_the_code_is_refused(db: asyncpg.Connection) -> None:
    await db.execute(
        "INSERT INTO public.schema_migrations (version, name, checksum) VALUES (9999, 'x', 'x')"
    )
    with pytest.raises(migrations.MigrationError, match="9999"):
        await migrations.init(db, model_id=MODEL_ID, dim=DIM)


# --- One model and one dimension per index ------------------------------------------------


@pytest.mark.parametrize(
    ("model_id", "dim"), [(MODEL_ID, 8), ("another/model", DIM)], ids=["dimension", "model"]
)
async def test_init_refuses_another_model_or_dimension(
    db: asyncpg.Connection, model_id: str, dim: int
) -> None:
    with pytest.raises(migrations.IndexConfigMismatchError, match="rebuild"):
        await migrations.init(db, model_id=model_id, dim=dim)
    meta = await migrations.read_meta(db)
    assert meta is not None
    assert (meta.embedding_model_id, meta.embedding_dim) == (MODEL_ID, DIM)


async def test_another_dimension_needs_a_rebuild(db: asyncpg.Connection) -> None:
    await migrations.drop_all(db)
    await migrations.init(db, model_id="another/model", dim=8)
    meta = await migrations.read_meta(db)
    assert meta is not None
    assert (meta.embedding_model_id, meta.embedding_dim) == ("another/model", 8)
    await insert_record(db, "tier1", 1, embedding=vector_text([1.0] * 8))


@pytest.mark.parametrize("tier", TIERS)
@pytest.mark.parametrize("length", [DIM - 1, DIM + 1])
async def test_the_database_refuses_a_vector_of_another_dimension(
    db: asyncpg.Connection, tier: str, length: int
) -> None:
    with pytest.raises(asyncpg.DataError, match=f"expected {DIM} dimensions"):
        await insert_record(db, tier, 1, embedding=vector_text([1.0] * length))


async def test_the_database_refuses_a_zero_vector(db: asyncpg.Connection) -> None:
    # Cosine distance to a zero vector is NaN, which would poison the ordering.
    with pytest.raises(asyncpg.CheckViolationError):
        await insert_record(db, "tier1", 1, embedding=vector_text([0.0] * DIM))


async def test_a_record_without_an_embedding_is_refused(db: asyncpg.Connection) -> None:
    with pytest.raises(asyncpg.NotNullViolationError):
        await insert_record(db, "tier1", 1, embedding=...)


async def test_above_2000_dimensions_the_column_is_halfvec(empty: asyncpg.Connection) -> None:
    # Verified against pgvector 1.0.0: HNSW indexes "vector" up to 2,000
    # dimensions and "halfvec" up to 4,000.
    await migrations.init(empty, model_id="test/wide", dim=2001)
    meta = await migrations.read_meta(empty)
    assert meta is not None
    assert (meta.embedding_dim, meta.embedding_type) == (2001, "halfvec")
    column = await empty.fetchval(
        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
        "WHERE attrelid = 'tier0.records'::regclass AND attname = 'embedding'"
    )
    assert column == "halfvec(2001)"
    opclasses = await empty.fetch(
        "SELECT opc.opcname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "JOIN pg_am am ON am.oid = c.relam JOIN pg_opclass opc ON opc.oid = i.indclass[0] "
        "WHERE am.amname = 'hnsw'"
    )
    assert [row["opcname"] for row in opclasses] == ["halfvec_cosine_ops"] * 3
    await insert_record(empty, "tier1", 1, embedding=vector_text([1.0] * 2001))
    with pytest.raises(asyncpg.CheckViolationError):
        await insert_record(empty, "tier1", 2, embedding=vector_text([0.0] * 2001))


async def test_pgvector_limits_are_the_ones_the_migration_assumes(
    empty: asyncpg.Connection,
) -> None:
    # If a later pgvector moves these limits, embedding_type() must follow.
    await empty.execute("CREATE EXTENSION IF NOT EXISTS vector")
    await empty.execute("CREATE TABLE v_ok (e vector(2000)); CREATE TABLE v_over (e vector(2001))")
    await empty.execute(
        "CREATE TABLE h_ok (e halfvec(4000)); CREATE TABLE h_over (e halfvec(4001))"
    )
    await empty.execute("CREATE INDEX ON v_ok USING hnsw (e vector_cosine_ops)")
    await empty.execute("CREATE INDEX ON h_ok USING hnsw (e halfvec_cosine_ops)")
    with pytest.raises(asyncpg.PostgresError, match="more than 2000 dimensions"):
        await empty.execute("CREATE INDEX ON v_over USING hnsw (e vector_cosine_ops)")
    with pytest.raises(asyncpg.PostgresError, match="more than 4000 dimensions"):
        await empty.execute("CREATE INDEX ON h_over USING hnsw (e halfvec_cosine_ops)")
    # ADR-0003: iterative scans are on by default in 1.0.0.
    assert await empty.fetchval("SHOW hnsw.iterative_scan") == "strict_order"


# --- Criterion 2: Tier 2 is closed to strata_reader -----------------------------------------


async def tier2_objects(connection: asyncpg.Connection) -> list[tuple[str, str]]:
    rows = await connection.fetch(
        "SELECT c.relname, c.relkind::text FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'tier2'"
    )
    return [(row["relname"], row["relkind"]) for row in rows]


async def test_reader_is_denied_every_object_in_tier2(db: asyncpg.Connection) -> None:
    await insert_record(db, "tier2", 1)
    objects = await tier2_objects(db)
    tables = sorted(name for name, kind in objects if kind == "r")
    assert tables == ["codes", "edges", "quantities", "records"]

    assert not await db.fetchval("SELECT has_schema_privilege('strata_reader', 'tier2', 'USAGE')")
    assert not await db.fetchval("SELECT has_schema_privilege('strata_reader', 'tier2', 'CREATE')")
    for name, kind in objects:
        if kind not in ("r", "v", "m", "S"):
            continue
        granted = await db.fetchval(
            "SELECT has_table_privilege('strata_reader', $1::regclass, "
            "'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')",
            f"tier2.{name}",
        )
        assert not granted, f"strata_reader holds a privilege on tier2.{name}"

    await db.execute("SET ROLE strata_reader")
    try:
        for table in tables:
            # An error, not an empty result.
            with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
                await db.fetch(f"SELECT * FROM tier2.{table}")
            with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
                await db.fetchval(f"SELECT count(*) FROM tier2.{table}")
    finally:
        await db.execute("RESET ROLE")


async def test_reader_reads_the_lower_tiers_and_public(db: asyncpg.Connection) -> None:
    await insert_record(db, "tier0", 1)
    await insert_record(db, "tier1", 2)
    await db.execute("SET ROLE strata_reader")
    try:
        assert await db.fetchval("SELECT count(*) FROM tier0.records") == 1
        assert await db.fetchval("SELECT count(*) FROM tier1.records") == 1
        for table in ("tier0.codes", "tier0.quantities", "tier1.codes", "tier1.quantities"):
            assert await db.fetchval(f"SELECT count(*) FROM {table}") == 0
        assert await db.fetchval("SELECT count(*) FROM public.edges") == 0
        assert await db.fetchval("SELECT embedding_dim FROM public.meta") == DIM
    finally:
        await db.execute("RESET ROLE")


async def test_reader_t2_reads_tier2_and_everything_the_reader_reads(
    db: asyncpg.Connection,
) -> None:
    await insert_record(db, "tier2", 1)
    await insert_record(db, "tier1", 2)
    await db.execute("SET ROLE strata_reader_t2")
    try:
        assert await db.fetchval("SELECT count(*) FROM tier2.records") == 1
        for table in ("tier2.codes", "tier2.quantities", "tier2.edges"):
            assert await db.fetchval(f"SELECT count(*) FROM {table}") == 0
        assert await db.fetchval("SELECT count(*) FROM tier1.records") == 1
        assert await db.fetchval("SELECT count(*) FROM tier0.records") == 0
        assert await db.fetchval("SELECT count(*) FROM public.edges") == 0
    finally:
        await db.execute("RESET ROLE")


@pytest.mark.parametrize("role", ["strata_reader", "strata_reader_t2"])
async def test_readers_cannot_write(db: asyncpg.Connection, role: str) -> None:
    await insert_record(db, "tier1", 1)
    await db.execute(f"SET ROLE {role}")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await insert_record(db, "tier1", 2)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.execute("DELETE FROM tier1.records")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.execute("UPDATE public.meta SET rules_version = 'x'")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.execute("TRUNCATE public.edges")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.execute("CREATE TABLE tier1.copy_of_tier2 (x int)")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.execute("CREATE TABLE public.copy_of_tier2 (x int)")
    finally:
        await db.execute("RESET ROLE")
    assert await db.fetchval("SELECT count(*) FROM tier1.records") == 1


async def test_writer_writes_every_tier_but_cannot_change_the_schema(
    db: asyncpg.Connection,
) -> None:
    await db.execute("SET ROLE strata_writer")
    try:
        for n, tier in enumerate(TIERS, start=1):
            record_id = await insert_record(db, tier, n)
            await insert(db, f"{tier}.quantities", quantity_row(record_id, 7.5))
            await db.execute(f"UPDATE {tier}.records SET text = 'changed'")
        await insert(db, "public.edges", edge_row(0, 1))
        await insert(db, "tier2.edges", edge_row(1, 2))
        await db.execute(
            "UPDATE public.meta SET rules_version = 'v0.1', as_of = now(), "
            "ingestion_watermark = now()"
        )
        # What the index was built with is not the writer's to change.
        for forbidden in (
            "UPDATE public.meta SET embedding_dim = 8",
            "UPDATE public.meta SET embedding_model_id = 'other'",
            "UPDATE public.meta SET embedding_type = 'halfvec'",
            "UPDATE public.meta SET fts_config = 'simple'",
            "DELETE FROM public.meta",
            "INSERT INTO public.meta (singleton, embedding_model_id, embedding_dim, "
            "embedding_type, fts_config) VALUES (false, 'x', 8, 'vector', 'english')",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await db.execute(forbidden)
        assert await db.fetchval("SELECT count(*) FROM tier2.records") == 1
        await db.execute("DELETE FROM tier2.records")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.execute("DROP TABLE tier2.records")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.execute("CREATE TABLE tier0.extra (x int)")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.execute("DELETE FROM public.schema_migrations")
    finally:
        await db.execute("RESET ROLE")


async def test_the_roles_are_separate_groups_without_login(db: asyncpg.Connection) -> None:
    rows = await db.fetch(
        "SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls "
        "FROM pg_roles WHERE rolname LIKE 'strata\\_%' AND rolname NOT LIKE 'strata\\_test\\_%'"
    )
    assert {row["rolname"] for row in rows} == {
        "strata_writer",
        "strata_reader",
        "strata_reader_t2",
    }
    for row in rows:
        assert list(row.values())[1:] == [False] * 5, row["rolname"]

    async def member(role: str, of: str) -> bool:
        return bool(await db.fetchval("SELECT pg_has_role($1, $2, 'MEMBER')", role, of))

    # The Tier 2 reader is a reader with one more schema; nothing flows the other way.
    assert await member("strata_reader_t2", "strata_reader")
    assert not await member("strata_reader", "strata_reader_t2")
    assert not await member("strata_reader", "strata_writer")
    assert not await member("strata_reader_t2", "strata_writer")
    assert not await member("strata_writer", "strata_reader_t2")


async def test_a_login_with_only_the_reader_role_cannot_see_tier2(
    db: asyncpg.Connection, empty_dsn: str
) -> None:
    """The same check over a real connection, the way a service would connect."""
    await insert_record(db, "tier2", 1)
    await insert_record(db, "tier1", 2)
    database = urllib.parse.urlsplit(empty_dsn).path.lstrip("/")
    logins = {
        "strata_reader": f"strata_test_r_{secrets.token_hex(6)}",
        "strata_reader_t2": f"strata_test_r2_{secrets.token_hex(6)}",
    }
    password = secrets.token_urlsafe(18)
    try:
        for group, login in logins.items():
            # Local test login, dropped below; the password never leaves this test.
            await db.execute(f"CREATE ROLE {login} LOGIN PASSWORD '{password}' IN ROLE {group}")

        reader = await asyncpg.connect(
            _with_database(empty_dsn, database, user=logins["strata_reader"], password=password)
        )
        try:
            assert await reader.fetchval("SELECT current_user") == logins["strata_reader"]
            assert await reader.fetchval("SELECT count(*) FROM tier1.records") == 1
            with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
                await reader.fetch("SELECT record_id FROM tier2.records")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await reader.execute("SET ROLE strata_reader_t2")
        finally:
            await reader.close()

        reader_t2 = await asyncpg.connect(
            _with_database(empty_dsn, database, user=logins["strata_reader_t2"], password=password)
        )
        try:
            rows = await reader_t2.fetch("SELECT record_id FROM tier2.records")
            assert [row["record_id"] for row in rows] == [f"{1:064x}"]
        finally:
            await reader_t2.close()
    finally:
        for login in logins.values():
            await db.execute(f"DROP ROLE IF EXISTS {login}")


# --- Criterion 3: numbers are numbers --------------------------------------------------------


async def test_magnitude_is_double_precision_with_units_in_every_tier(
    db: asyncpg.Connection,
) -> None:
    rows = await db.fetch(
        "SELECT table_schema, column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'quantities' AND column_name IN ('magnitude', 'units')"
    )
    found = {
        (r["table_schema"], r["column_name"]): (r["data_type"], r["is_nullable"]) for r in rows
    }
    assert found == {
        (tier, column): (kind, "NO")
        for tier in TIERS
        for column, kind in (("magnitude", "double precision"), ("units", "text"))
    }


async def test_no_numeric_value_is_stored_only_as_text(db: asyncpg.Connection) -> None:
    # The magnitude has one home, a double precision column that cannot be
    # null: a quantity row cannot exist with its number only in a text column.
    record_id = await insert_record(db, "tier1", 1)
    with pytest.raises(asyncpg.NotNullViolationError):
        await insert(db, "tier1.quantities", quantity_row(record_id, ...))
    with pytest.raises(asyncpg.NotNullViolationError):
        await insert(db, "tier1.quantities", quantity_row(record_id, 1.0, units=...))
    with pytest.raises(asyncpg.DataError):
        await insert(db, "tier1.quantities", quantity_row(record_id, "seven"))
    # Edge weights are numbers too.
    kind = await db.fetchval(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'edges' AND column_name = 'weight'"
    )
    assert kind == "double precision"


@pytest.mark.parametrize("magnitude", ["NaN", "Infinity", "-Infinity"])
async def test_a_magnitude_is_finite(db: asyncpg.Connection, magnitude: str) -> None:
    record_id = await insert_record(db, "tier1", 1)
    with pytest.raises(asyncpg.CheckViolationError):
        await insert(db, "tier1.quantities", quantity_row(record_id, magnitude))


async def test_magnitudes_are_compared_as_numbers(db: asyncpg.Connection) -> None:
    for n, magnitude in ((1, 9.0), (2, 10.0), (3, 100.0), (4, 7.0)):
        record_id = await insert_record(db, "tier1", n)
        await insert(db, "tier1.quantities", quantity_row(record_id, magnitude))
    other_units = await insert_record(db, "tier1", 5)
    await insert(db, "tier1.quantities", quantity_row(other_units, 180.0, "mg/dL"))

    async def matching(comparison: str, bound: float) -> list[float]:
        rows = await db.fetch(
            f"SELECT magnitude FROM tier1.quantities "
            f"WHERE magnitude {comparison} $1 AND units = $2 ORDER BY magnitude",
            bound,
            "mmol/L",
        )
        return [row["magnitude"] for row in rows]

    # As text, "10" and "100" sort before "9".
    assert await matching(">", 9.0) == [10.0, 100.0]
    assert await matching(">=", 10.0) == [10.0, 100.0]
    assert await matching(">=", 7.0) == [7.0, 9.0, 10.0, 100.0]
    assert await matching("<", 10.0) == [7.0, 9.0]
    # The value travels as a float in both directions.
    assert all(isinstance(m, float) for m in await matching(">=", 7.0))


SQL_OPERATORS = {"<": "<", "<=": "<=", "=": "=", ">=": ">=", ">": ">"}
MAGNITUDES = st.floats(allow_nan=False, allow_infinity=False, width=64)


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    magnitudes=st.lists(MAGNITUDES, min_size=1, max_size=8),
    bound=MAGNITUDES,
    operator=st.sampled_from(sorted(SQL_OPERATORS)),
    units=st.lists(st.sampled_from(["mmol/L", "mg/dL"]), min_size=8, max_size=8),
)
def test_sql_comparison_agrees_with_the_contract(
    index_dsn: str,
    magnitudes: list[float],
    bound: float,
    operator: str,
    units: list[str],
) -> None:
    """A numeric filter in SQL selects exactly what ``QuantityPredicate.matches`` selects."""
    predicate = QuantityPredicate(name="Result", operator=operator, magnitude=bound, units="mmol/L")  # type: ignore[arg-type]
    quantities = [
        Quantity(name="Result", code=None, magnitude=m, units=u, path=f"/q[{i}]")
        for i, (m, u) in enumerate(zip(magnitudes, units, strict=False))
    ]
    expected = sorted(i for i, q in enumerate(quantities) if predicate.matches(q))

    async def run() -> list[int]:
        name = await _create_database(index_dsn)
        try:
            connection = await asyncpg.connect(_with_database(index_dsn, name))
            try:
                await migrations.init(connection, model_id=MODEL_ID, dim=DIM)
                record_id = await insert_record(connection, "tier1", 1)
                for i, q in enumerate(quantities):
                    await connection.execute(
                        "INSERT INTO tier1.quantities "
                        "(record_id, ordinal, name, magnitude, units, path) "
                        "VALUES ($1, $2, $3, $4, $5, $6)",
                        record_id,
                        i,
                        q.name,
                        q.magnitude,
                        q.units,
                        q.path,
                    )
                rows = await connection.fetch(
                    f"SELECT ordinal FROM tier1.quantities WHERE name = $1 AND units = $2 "
                    f"AND magnitude {SQL_OPERATORS[operator]} $3 ORDER BY ordinal",
                    predicate.name,
                    predicate.units,
                    predicate.magnitude,
                )
                return [row["ordinal"] for row in rows]
            finally:
                await connection.close()
        finally:
            await _drop_database(index_dsn, name)

    assert asyncio.run(run()) == expected


async def test_a_quantity_round_trips_bit_for_bit(db: asyncpg.Connection) -> None:
    record_id = await insert_record(db, "tier1", 1)
    values = [0.1 + 0.2, 1e-310, -0.0, 1.7976931348623157e308, 5e-324]
    for i, value in enumerate(values):
        await db.execute(
            "INSERT INTO tier1.quantities (record_id, ordinal, name, magnitude, units, path)"
            " VALUES ($1, $2, 'Result', $3, '', $4)",
            record_id,
            i,
            value,
            f"/q[{i}]",
        )
    rows = await db.fetch("SELECT magnitude FROM tier1.quantities ORDER BY ordinal")
    assert [row["magnitude"].hex() for row in rows] == [value.hex() for value in values]


async def test_a_quantity_code_is_whole_or_absent(db: asyncpg.Connection) -> None:
    record_id = await insert_record(db, "tier1", 1)
    await insert(
        db,
        "tier1.quantities",
        quantity_row(
            record_id, 7.5, terminology="local", code="q1", code_display="Q one", code_path="/n"
        ),
    )
    for ordinal, partial in enumerate(
        ({"terminology": "local"}, {"code": "q1"}, {"code_path": "/n"}, {"code_display": "Q"}),
        start=1,
    ):
        with pytest.raises(asyncpg.CheckViolationError):
            await insert(
                db, "tier1.quantities", quantity_row(record_id, 7.5, ordinal=ordinal, **partial)
            )


# --- Provenance on every stored item (invariant I2) ----------------------------------------------

PROVENANCE_COLUMNS = (
    "record",
    "ehr_id",
    "composition_uid",
    "entry_path",
    "template_id",
    "archetype_node_id",
    "time_committed",
)


@pytest.mark.parametrize("tier", TIERS)
@pytest.mark.parametrize("column", PROVENANCE_COLUMNS)
async def test_a_record_without_provenance_is_refused(
    db: asyncpg.Connection, tier: str, column: str
) -> None:
    with pytest.raises(asyncpg.NotNullViolationError, match=column):
        await insert_record(db, tier, 1, **{column: ...})
    with pytest.raises(asyncpg.NotNullViolationError, match=column):
        await insert_record(db, tier, 1, **{column: None})
    assert await db.fetchval(f"SELECT count(*) FROM {tier}.records") == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"composition_uid": ""},
        {"composition_uid": "c0000000-0000-4000-8000-000000000001"},
        {"composition_uid": "not-a-uuid::local.ehrbase.org::1"},
        {"entry_path": ""},
        {"template_id": ""},
        {"archetype_node_id": ""},
        {"record_id": ""},
    ],
    ids=str,
)
async def test_empty_or_malformed_provenance_is_refused(
    db: asyncpg.Connection, changes: dict[str, Any]
) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await insert_record(db, "tier1", 1, **changes)


async def test_the_versioned_object_id_is_derived_from_the_uid(db: asyncpg.Connection) -> None:
    await insert_record(db, "tier1", 1)
    row = await db.fetchrow("SELECT composition_uid, versioned_object_id FROM tier1.records")
    assert row is not None
    assert row["versioned_object_id"] == OBJECT_ID.format(n=1)
    assert row["composition_uid"].startswith(row["versioned_object_id"] + "::")


@pytest.mark.parametrize("table", ["codes", "quantities"])
async def test_child_rows_belong_to_a_record_and_go_with_it(
    db: asyncpg.Connection, table: str
) -> None:
    rows = {
        "codes": {
            "ordinal": 0,
            "terminology": "local",
            "code": "x1",
            "display": None,
            "path": "/c",
        },
        "quantities": quantity_row("", 7.5),
    }
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await insert(db, f"tier1.{table}", rows[table] | {"record_id": f"{9:064x}"})
    # A row of another tier is not a parent.
    await insert_record(db, "tier0", 1)
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await insert(db, f"tier1.{table}", rows[table] | {"record_id": f"{1:064x}"})

    record_id = await insert_record(db, "tier1", 2)
    await insert(db, f"tier1.{table}", rows[table] | {"record_id": record_id})
    await db.execute("DELETE FROM tier1.records WHERE record_id = $1", record_id)
    assert await db.fetchval(f"SELECT count(*) FROM tier1.{table}") == 0


# --- Bands and membership in more than one tier (ADR-0013) ---------------------------------------


async def test_a_record_in_two_tiers_has_a_row_in_each(db: asyncpg.Connection) -> None:
    await insert_record(db, "tier0", 1, band="past")
    await insert_record(db, "tier1", 1)
    await insert_record(db, "tier2", 1)
    counts = [await db.fetchval(f"SELECT count(*) FROM {tier}.records") for tier in TIERS]
    assert counts == [1, 1, 1]
    with pytest.raises(asyncpg.UniqueViolationError):
        await insert_record(db, "tier1", 1)


@pytest.mark.parametrize("band", ["current", "past"])
async def test_tier0_rows_carry_a_band(db: asyncpg.Connection, band: str) -> None:
    await insert_record(db, "tier0", 1, band=band)
    assert await db.fetchval("SELECT band FROM tier0.records") == band


@pytest.mark.parametrize("band", [None, "future", ""])
async def test_tier0_refuses_a_missing_or_unknown_band(
    db: asyncpg.Connection, band: str | None
) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await insert(db, "tier0.records", record_row(1, band=band))


@pytest.mark.parametrize("tier", ["tier1", "tier2"])
async def test_only_tier0_has_bands(db: asyncpg.Connection, tier: str) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await insert_record(db, tier, 1, band="current")


# --- Edges ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("src", "dst"), [(0, 0), (0, 1), (1, 0), (1, 1)])
async def test_edges_between_lower_tiers_live_in_public(
    db: asyncpg.Connection, src: int, dst: int
) -> None:
    await insert(db, "public.edges", edge_row(src, dst))
    with pytest.raises(asyncpg.CheckViolationError):
        await insert(db, "tier2.edges", edge_row(src, dst))


@pytest.mark.parametrize(("src", "dst"), [(0, 2), (1, 2), (2, 2), (2, 1), (2, 0)])
async def test_edges_that_touch_tier2_live_in_tier2(
    db: asyncpg.Connection, src: int, dst: int
) -> None:
    await insert(db, "tier2.edges", edge_row(src, dst))
    # public.edges is readable without the Tier 2 scope, so the database
    # refuses to put a Tier 2 endpoint there.
    with pytest.raises(asyncpg.CheckViolationError):
        await insert(db, "public.edges", edge_row(src, dst))


@pytest.mark.parametrize("table", ["public.edges", "tier2.edges"])
async def test_edge_tables_have_the_same_columns(db: asyncpg.Connection, table: str) -> None:
    schema, name = table.split(".")
    rows = await db.fetch(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_schema = $1 AND table_name = $2 ORDER BY ordinal_position",
        schema,
        name,
    )
    assert [tuple(row.values()) for row in rows] == [
        ("ehr_id", "uuid", "NO"),
        ("src_record_id", "text", "NO"),
        ("dst_record_id", "text", "NO"),
        ("src_tier", "smallint", "NO"),
        ("dst_tier", "smallint", "NO"),
        ("edge_type", "text", "NO"),
        ("source", "text", "NO"),
        ("evidence", "jsonb", "NO"),
        ("weight", "double precision", "NO"),
    ]


async def test_every_contract_edge_type_is_accepted_and_no_other(db: asyncpg.Connection) -> None:
    for edge_type in get_args(EdgeType):
        await insert(db, "public.edges", edge_row(0, 1, edge_type=edge_type))
        await insert(db, "tier2.edges", edge_row(1, 2, edge_type=edge_type))
    for table, tiers in (("public.edges", (0, 1)), ("tier2.edges", (1, 2))):
        with pytest.raises(asyncpg.CheckViolationError):
            await insert(db, table, edge_row(*tiers, edge_type="made_up"))


@pytest.mark.parametrize(
    "changes",
    [
        {"evidence": "{}"},
        {"evidence": "[]"},
        {"evidence": '"text"'},
        {"source": ""},
        {"weight": "NaN"},
        {"weight": "Infinity"},
        {"src_tier": 3},
        {"dst_tier": -1},
    ],
    ids=str,
)
async def test_an_edge_names_its_source_and_carries_evidence(
    db: asyncpg.Connection, changes: dict[str, Any]
) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await insert(db, "public.edges", edge_row(**({"src_tier": 0, "dst_tier": 1} | changes)))


@pytest.mark.parametrize("column", ["ehr_id", "source", "evidence", "weight", "edge_type"])
async def test_edge_columns_are_required(db: asyncpg.Connection, column: str) -> None:
    with pytest.raises(asyncpg.NotNullViolationError):
        await insert(db, "tier2.edges", edge_row(1, 2, **{column: ...}))


# --- Review of pull request 70 --------------------


@pytest.mark.parametrize("tier", TIERS)
async def test_every_row_carries_the_whole_record(db: asyncpg.Connection, tier: str) -> None:
    # ADR-0013: retier recomputes membership from the index alone, so the row
    # holds everything assign() and the link sources read.
    await insert_record(db, tier, 1)
    stored = json.loads(await db.fetchval(f"SELECT record::text FROM {tier}.records"))
    assert stored["record_id"] == f"{1:064x}"
    assert stored["rm_type"] == "EVALUATION"
    assert stored["qualifiers"] == {"course_label": "at0094"}


async def test_numbers_inside_the_record_stay_numbers(db: asyncpg.Connection) -> None:
    record = {
        "record_id": f"{1:064x}",
        "provenance": {
            "composition_uid": f"{OBJECT_ID.format(n=1)}::local.ehrbase.org::1",
            "entry_path": "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]",
        },
        "quantities": [{"name": "Result", "magnitude": 10.5, "units": "mmol/L"}],
    }
    await insert_record(db, "tier1", 1, record=json.dumps(record))
    kind = await db.fetchval(
        "SELECT jsonb_typeof(record #> '{quantities,0,magnitude}') FROM tier1.records"
    )
    assert kind == "number"
    assert await db.fetchval(
        "SELECT (record #>> '{quantities,0,magnitude}')::double precision > 9 FROM tier1.records"
    )


@pytest.mark.parametrize(
    "record",
    [
        "[]",
        '"text"',
        "{}",
        {"record_id": "f" * 64},
        {"provenance": {"composition_uid": "c0000000-0000-4000-8000-000000000009::x::1"}},
        {"provenance": {"entry_path": "/content[other]"}},
        {"provenance": None},
    ],
    ids=str,
)
async def test_the_record_must_agree_with_its_columns(
    db: asyncpg.Connection, record: str | dict[str, Any]
) -> None:
    if isinstance(record, dict):
        good = json.loads(record_row(1)["record"])
        provenance = record.get("provenance", good["provenance"])
        if isinstance(provenance, dict):
            provenance = good["provenance"] | provenance
        record = json.dumps(good | record | {"provenance": provenance})
    with pytest.raises(asyncpg.CheckViolationError):
        await insert_record(db, "tier1", 1, record=record)


async def test_meta_records_the_text_search_configuration(empty: asyncpg.Connection) -> None:
    await migrations.init(empty, model_id=MODEL_ID, dim=DIM, fts_config="simple")
    meta = await migrations.read_meta(empty)
    assert meta is not None
    assert meta.fts_config == "simple"
    # "simple" does not stem: the generated column really uses the configuration.
    await insert_record(empty, "tier1", 1, text="Fracture of the left radius")
    fts = await empty.fetchval("SELECT fts::text FROM tier1.records")
    assert "'fracture'" in fts
    assert "'the'" in fts

    await migrations.init(empty, model_id=MODEL_ID, dim=DIM, fts_config="simple")
    with pytest.raises(migrations.IndexConfigMismatchError, match="rebuild"):
        await migrations.init(empty, model_id=MODEL_ID, dim=DIM)
    with pytest.raises(migrations.IndexConfigMismatchError, match="rebuild"):
        await migrations.init(empty, model_id=MODEL_ID, dim=DIM, fts_config="english")


@pytest.mark.parametrize("fts_config", ["", "klingon", "english'; DROP TABLE x; --", "ENGLISH "])
async def test_an_unknown_text_search_configuration_is_refused(
    empty: asyncpg.Connection, fts_config: str
) -> None:
    with pytest.raises((ValueError, migrations.MigrationError), match="fts_config"):
        await migrations.init(empty, model_id=MODEL_ID, dim=DIM, fts_config=fts_config)
    assert await relations(empty) == set()


async def test_init_builds_an_index_at_the_largest_dimension(empty: asyncpg.Connection) -> None:
    await migrations.init(empty, model_id="test/widest", dim=4000)
    meta = await migrations.read_meta(empty)
    assert meta is not None
    assert (meta.embedding_dim, meta.embedding_type) == (4000, "halfvec")
    await insert_record(empty, "tier0", 1, embedding=vector_text([1.0] * 4000))
    assert await empty.fetchval("SELECT count(*) FROM pg_indexes WHERE indexdef LIKE '%hnsw%'") == 3


async def test_two_inits_at_once_apply_each_migration_once(empty_dsn: str) -> None:
    first, second = await asyncpg.connect(empty_dsn), await asyncpg.connect(empty_dsn)
    try:
        applied = await asyncio.gather(
            migrations.init(first, model_id=MODEL_ID, dim=DIM),
            migrations.init(second, model_id=MODEL_ID, dim=DIM),
        )
        known = tuple(m.version for m in migrations.load_migrations())
        assert sorted(applied) == [(), known]
        assert await first.fetchval("SELECT count(*) FROM public.schema_migrations") == len(known)
    finally:
        await first.close()
        await second.close()


async def test_init_waits_for_the_lock_another_init_holds(empty_dsn: str) -> None:
    holder, waiter = await asyncpg.connect(empty_dsn), await asyncpg.connect(empty_dsn)
    try:
        transaction = holder.transaction()
        await transaction.start()
        await holder.execute("SELECT pg_advisory_xact_lock($1)", migrations.ADVISORY_LOCK_KEY)
        task = asyncio.ensure_future(migrations.init(waiter, model_id=MODEL_ID, dim=DIM))
        await asyncio.sleep(0.5)
        assert not task.done(), "init did not wait for the advisory lock"
        await transaction.rollback()
        assert await asyncio.wait_for(task, timeout=30) != ()
    finally:
        await holder.close()
        await waiter.close()


# --- Functions and default privileges --------------------


@pytest.mark.parametrize("role", ["strata_reader", "strata_writer"])
async def test_a_later_function_is_closed_until_it_is_granted(
    db: asyncpg.Connection, role: str
) -> None:
    # A SECURITY DEFINER function runs as its owner and could hand Tier 2 to
    # anyone allowed to call it. New functions are therefore executable by
    # nobody but their owner until a migration grants them.
    await insert_record(db, "tier2", 1)
    await db.execute(
        "CREATE FUNCTION public.tier2_count() RETURNS bigint LANGUAGE sql SECURITY DEFINER "
        "AS 'SELECT count(*) FROM tier2.records'"
    )
    assert await db.fetchval("SELECT public.tier2_count()") == 1
    assert not await db.fetchval(
        "SELECT has_function_privilege($1, 'public.tier2_count()', 'EXECUTE')", role
    )
    await db.execute(f"SET ROLE {role}")
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
            await db.fetchval("SELECT public.tier2_count()")
    finally:
        await db.execute("RESET ROLE")


async def test_no_function_of_the_index_is_open_to_public(db: asyncpg.Connection) -> None:
    rows = await db.fetch(
        """
        SELECT p.oid::regprocedure::text AS name
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname IN ('tier0', 'tier1', 'tier2')
          AND has_function_privilege('public', p.oid, 'EXECUTE')
        """
    )
    assert [row["name"] for row in rows] == []
    # pgvector's own functions stay callable: without them nobody could search.
    await db.execute("SET ROLE strata_reader")
    try:
        assert await db.fetchval("SELECT '[1,0]'::vector <=> '[1,0]'::vector") == 0
    finally:
        await db.execute("RESET ROLE")


async def test_drop_all_restores_the_default_function_privileges(db: asyncpg.Connection) -> None:
    assert await db.fetchval("SELECT count(*) FROM pg_default_acl") == 1
    await migrations.drop_all(db)
    assert await db.fetchval("SELECT count(*) FROM pg_default_acl") == 0


# --- Roles that already exist on the server --------------------

ROLE_DEFECTS = {
    "login": ("ALTER ROLE strata_reader LOGIN", "ALTER ROLE strata_reader NOLOGIN"),
    "createrole": ("ALTER ROLE strata_writer CREATEROLE", "ALTER ROLE strata_writer NOCREATEROLE"),
    "bypassrls": (
        "ALTER ROLE strata_reader_t2 BYPASSRLS",
        "ALTER ROLE strata_reader_t2 NOBYPASSRLS",
    ),
    "t2 is no reader": (
        "REVOKE strata_reader FROM strata_reader_t2",
        "GRANT strata_reader TO strata_reader_t2",
    ),
    "reader is t2": (
        "GRANT strata_reader_t2 TO strata_reader",
        "REVOKE strata_reader_t2 FROM strata_reader",
    ),
    "reader is writer": (
        "GRANT strata_writer TO strata_reader",
        "REVOKE strata_writer FROM strata_reader",
    ),
}


@pytest.mark.parametrize("defect", sorted(ROLE_DEFECTS))
async def test_init_refuses_roles_that_are_not_what_it_would_create(
    db: asyncpg.Connection, index_dsn: str, defect: str
) -> None:
    """The roles belong to the server; one that exists already may have been made differently."""
    spoil, repair = ROLE_DEFECTS[defect]
    other = await _create_database(index_dsn)
    try:
        fresh = await asyncpg.connect(_with_database(index_dsn, other))
        try:
            if defect == "reader is t2":
                # PostgreSQL refuses a membership loop, so the legitimate one goes first.
                await db.execute("REVOKE strata_reader FROM strata_reader_t2")
            await db.execute(spoil)
            try:
                # On a database that has no index yet ...
                with pytest.raises(migrations.MigrationError, match="strata_"):
                    await migrations.init(fresh, model_id=MODEL_ID, dim=DIM)
                assert await relations(fresh) == set()
                # ... and on one that is already up to date.
                with pytest.raises(migrations.MigrationError, match="strata_"):
                    await migrations.init(db, model_id=MODEL_ID, dim=DIM)
            finally:
                await db.execute(repair)
                await db.execute("GRANT strata_reader TO strata_reader_t2")
            assert await migrations.init(fresh, model_id=MODEL_ID, dim=DIM) != ()
            assert await migrations.init(db, model_id=MODEL_ID, dim=DIM) == ()
        finally:
            await fresh.close()
    finally:
        await _drop_database(index_dsn, other)


# --- Edge identity and edges of rows that go away --------------------


@pytest.mark.parametrize("table", ["public.edges", "tier2.edges"])
async def test_edges_may_differ_only_in_their_evidence(db: asyncpg.Connection, table: str) -> None:
    tiers = (0, 1) if table == "public.edges" else (1, 2)
    await insert(db, table, edge_row(*tiers, evidence=json.dumps({"code": "local:x1"})))
    await insert(db, table, edge_row(*tiers, evidence=json.dumps({"code": "local:x2"})))
    # The same edge again, whatever its weight and however its evidence is written.
    with pytest.raises(asyncpg.UniqueViolationError):
        await insert(db, table, edge_row(*tiers, evidence='{ "code" : "local:x1" }', weight=0.5))
    two_keys = edge_row(*tiers, evidence=json.dumps({"a": "1", "b": "2"}))
    await insert(db, table, two_keys)
    with pytest.raises(asyncpg.UniqueViolationError):
        await insert(db, table, two_keys | {"evidence": json.dumps({"b": "2", "a": "1"})})
    key = await db.fetch(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a "
        "ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey) "
        "WHERE i.indrelid = $1::regclass AND i.indisprimary",
        table,
    )
    # Everything but the weight.
    assert {row["attname"] for row in key} == {
        "src_record_id",
        "src_tier",
        "dst_record_id",
        "dst_tier",
        "edge_type",
        "source",
        "evidence",
    }


async def test_deleting_a_row_deletes_its_edges_in_that_tier(db: asyncpg.Connection) -> None:
    one, two, three = f"{1:064x}", f"{2:064x}", f"{3:064x}"
    await insert_record(db, "tier1", 1)
    await insert_record(db, "tier0", 1)  # record 1 is in tiers 0 and 1
    await insert_record(db, "tier1", 2)
    await insert_record(db, "tier2", 3)

    def row(src: str, src_tier: int, dst: str, dst_tier: int) -> dict[str, Any]:
        return edge_row(src_tier, dst_tier, src_record_id=src, dst_record_id=dst)

    await insert(db, "public.edges", row(one, 1, two, 1))
    await insert(db, "public.edges", row(one, 0, two, 1))
    await insert(db, "public.edges", row(two, 1, one, 0))
    await insert(db, "tier2.edges", row(one, 1, three, 2))
    await insert(db, "tier2.edges", row(one, 0, three, 2))
    await insert(db, "tier2.edges", row(three, 2, two, 1))

    async def edges() -> set[tuple[str, str, int, int]]:
        rows = await db.fetch(
            "SELECT src_record_id, dst_record_id, src_tier, dst_tier FROM public.edges "
            "UNION ALL SELECT src_record_id, dst_record_id, src_tier, dst_tier FROM tier2.edges"
        )
        return {(r[0][-1], r[1][-1], r[2], r[3]) for r in rows}

    # Record 1 leaves Tier 1 (for example because it moved to Tier 2).
    await db.execute("SET ROLE strata_writer")
    try:
        await db.execute("DELETE FROM tier1.records WHERE record_id = $1", one)
    finally:
        await db.execute("RESET ROLE")
    assert await edges() == {("1", "2", 0, 1), ("2", "1", 1, 0), ("1", "3", 0, 2), ("3", "2", 2, 1)}

    # An update keeps the edges.
    await db.execute("UPDATE tier1.records SET text = 'changed' WHERE record_id = $1", two)
    assert len(await edges()) == 4

    await db.execute("DELETE FROM tier2.records WHERE record_id = $1", three)
    assert await edges() == {("1", "2", 0, 1), ("2", "1", 1, 0)}
    await db.execute("DELETE FROM tier0.records")
    assert await edges() == set()
