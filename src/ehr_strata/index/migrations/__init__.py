"""Schema of the index database, as numbered SQL files, and the code that applies them.

The files next to this module are the schema (SPEC section 8, ADR-0003,
ADR-0017). They are plain SQL, are packaged in the wheel and are read through
``importlib.resources``:

``NNNN_<name>.sql``
    One migration each, applied in order, each exactly once.
``schema_migrations.sql``
    The table that records which migrations have run.
``drop_all.sql``
    Removes the whole index.

Everything in the index is derived from EHRbase, so ``drop_all`` followed by
``init`` and a rebuild loses nothing (invariant I1).

One index holds the vectors of one embedding model in one dimension. Both are
given to ``init`` when the index is created and are written to
``public.meta``; the embedding column is typed with the dimension, so the
database itself refuses a vector of any other length. ``init`` on an existing
index with another model or dimension raises ``IndexConfigMismatchError``:
changing either means dropping the index and rebuilding it.

The functions take an open ``asyncpg`` connection. ``init`` and ``drop_all``
need a role that may create schemas and roles (the database owner or a
superuser); the three ``strata_*`` roles cannot run them.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from importlib import resources
from typing import Any, Literal

# asyncpg ships no type information, so a connection is Any here.
import asyncpg  # type: ignore[import-untyped]

TIER_SCHEMAS = ("tier0", "tier1", "tier2")
"""Schema of each tier, indexed by tier number."""

ROLE_WRITER = "strata_writer"
"""Group role of the ingestion side: reads and writes rows in every tier."""
ROLE_READER = "strata_reader"
"""Group role that reads Tier 0, Tier 1 and ``public``, and nothing in Tier 2."""
ROLE_READER_T2 = "strata_reader_t2"
"""Group role that reads everything ``strata_reader`` reads, and Tier 2."""

MAX_VECTOR_DIM = 2000
"""Largest dimension pgvector 1.0.0 indexes with HNSW for the ``vector`` type."""
MAX_HALFVEC_DIM = 4000
"""Largest dimension pgvector 1.0.0 indexes with HNSW for the ``halfvec`` type."""

EmbeddingType = Literal["vector", "halfvec"]

_MIGRATION_FILE = re.compile(r"^(?P<version>[0-9]{4})_(?P<name>[a-z0-9_]+)\.sql$")
# Any fixed number; taken for the duration of init so that two processes do
# not apply the same migration at once. Advisory locks are per database.
_ADVISORY_LOCK_KEY = 0x5354_5241_5441  # "STRATA"


class MigrationError(RuntimeError):
    """The database and the migration files do not fit together."""


class IndexConfigMismatchError(MigrationError):
    """The index exists and was built with another embedding model or dimension."""


@dataclass(frozen=True)
class Migration:
    """One numbered SQL file."""

    version: int
    name: str
    sql: str
    checksum: str
    """sha256 of the file, hex. Recorded when applied, compared ever after."""

    @property
    def filename(self) -> str:
        """Name of the file the migration was read from."""
        return f"{self.version:04d}_{self.name}.sql"


@dataclass(frozen=True)
class IndexMeta:
    """The single row of ``public.meta``: what the index was built with."""

    embedding_model_id: str
    embedding_dim: int
    embedding_type: EmbeddingType
    """pgvector type of the embedding column; queries must cast to it."""
    rules_version: str | None
    as_of: datetime | None
    ingestion_watermark: datetime | None


def _read(filename: str) -> str:
    return resources.files(__name__).joinpath(filename).read_text(encoding="utf-8")


@cache
def load_migrations() -> tuple[Migration, ...]:
    """Return the migrations packaged with this module, in the order they apply.

    Raises:
        MigrationError: if the files are not numbered 1, 2, 3, ... without a gap.
    """
    found = []
    for entry in resources.files(__name__).iterdir():
        match = _MIGRATION_FILE.match(entry.name)
        if match is None:
            continue
        sql = entry.read_text(encoding="utf-8")
        found.append(
            Migration(
                version=int(match["version"]),
                name=match["name"],
                sql=sql,
                checksum=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
            )
        )
    found.sort(key=lambda migration: migration.version)
    versions = [migration.version for migration in found]
    if versions != list(range(1, len(found) + 1)):
        raise MigrationError(f"migration files are not numbered 1..n without gaps: {versions}")
    return tuple(found)


def embedding_type(dim: int) -> EmbeddingType:
    """Return the pgvector type that holds, and can index, vectors of ``dim`` dimensions.

    Raises:
        ValueError: if ``dim`` is not a whole number from 1 to ``MAX_HALFVEC_DIM``.
    """
    if isinstance(dim, bool) or not isinstance(dim, int):
        raise ValueError(f"dim must be an integer, not {dim!r}")
    if not 1 <= dim <= MAX_HALFVEC_DIM:
        raise ValueError(
            f"dim must be between 1 and {MAX_HALFVEC_DIM}, not {dim}: "
            "pgvector cannot build an HNSW index above that"
        )
    return "vector" if dim <= MAX_VECTOR_DIM else "halfvec"


async def _table_exists(connection: Any, name: str) -> bool:
    return bool(await connection.fetchval("SELECT to_regclass($1) IS NOT NULL", name))


async def schema_version(connection: Any) -> int | None:
    """Return the highest migration applied, or ``None`` if there is no index."""
    if not await _table_exists(connection, "public.schema_migrations"):
        return None
    version: int | None = await connection.fetchval(
        "SELECT max(version) FROM public.schema_migrations"
    )
    return version


async def read_meta(connection: Any) -> IndexMeta | None:
    """Return what the index was built with, or ``None`` if there is no index."""
    if not await _table_exists(connection, "public.meta"):
        return None
    row = await connection.fetchrow(
        "SELECT embedding_model_id, embedding_dim, embedding_type, rules_version, as_of, "
        "ingestion_watermark FROM public.meta"
    )
    return None if row is None else IndexMeta(**dict(row))


async def init(connection: Any, *, model_id: str, dim: int) -> tuple[int, ...]:
    """Bring the index schema up to date and return the versions applied by this call.

    On an empty database this creates the whole index for vectors of
    ``model_id`` with ``dim`` dimensions. On an index that is already current
    it changes nothing and returns an empty tuple, so it is safe to call at
    every start. All migrations of one call run in one transaction: either
    all of them are applied or none.

    Raises:
        ValueError: if ``model_id`` is empty or ``dim`` cannot be indexed.
        IndexConfigMismatchError: if the index was built with another model
            or dimension.
        MigrationError: if an applied migration differs from its file, or the
            database is newer than this code.
    """
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("model_id must be a non-empty string")
    embedding_type(dim)
    migrations = load_migrations()
    known = {migration.version: migration for migration in migrations}
    applied_now: list[int] = []

    async with connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock($1)", _ADVISORY_LOCK_KEY)
        await connection.execute(_read("schema_migrations.sql"))
        rows = await connection.fetch(
            "SELECT version, checksum FROM public.schema_migrations ORDER BY version"
        )
        applied = {row["version"]: row["checksum"] for row in rows}

        for version, checksum in applied.items():
            migration = known.get(version)
            if migration is None:
                raise MigrationError(
                    f"the database has migration {version}, which this version of "
                    "ehr-strata does not know; it was created by a newer one"
                )
            if migration.checksum != checksum:
                raise MigrationError(
                    f"{migration.filename} was changed after it was applied; "
                    "an applied migration is never edited, add a new one"
                )

        if applied:
            meta = await read_meta(connection)
            if meta is None:
                raise MigrationError("public.meta is missing or empty; drop the index and rebuild")
            if (meta.embedding_model_id, meta.embedding_dim) != (model_id, dim):
                raise IndexConfigMismatchError(
                    f"the index was built for {meta.embedding_model_id!r} with "
                    f"{meta.embedding_dim} dimensions, not {model_id!r} with {dim}; "
                    "one index holds one model, so drop it and rebuild"
                )

        # The files read these two settings; they last until the transaction ends.
        await connection.execute(
            "SELECT set_config('strata.embedding_model_id', $1, true), "
            "set_config('strata.embedding_dim', $2, true)",
            model_id,
            str(dim),
        )
        for migration in migrations:
            if migration.version in applied:
                continue
            try:
                await connection.execute(migration.sql)
            except asyncpg.PostgresError as exc:
                raise MigrationError(f"{migration.filename} failed: {exc}") from exc
            await connection.execute(
                "INSERT INTO public.schema_migrations (version, name, checksum) "
                "VALUES ($1, $2, $3)",
                migration.version,
                migration.name,
                migration.checksum,
            )
            applied_now.append(migration.version)
    return tuple(applied_now)


async def drop_all(connection: Any) -> None:
    """Remove the whole index: the tier schemas, the edges, ``meta`` and the migration record.

    Nothing is lost that a rebuild from EHRbase does not bring back. The
    pgvector extension and the three server-wide roles stay. Dropping an
    index that does not exist is not an error.
    """
    async with connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock($1)", _ADVISORY_LOCK_KEY)
        await connection.execute(_read("drop_all.sql"))


__all__ = [
    "MAX_HALFVEC_DIM",
    "MAX_VECTOR_DIM",
    "ROLE_READER",
    "ROLE_READER_T2",
    "ROLE_WRITER",
    "TIER_SCHEMAS",
    "EmbeddingType",
    "IndexConfigMismatchError",
    "IndexMeta",
    "Migration",
    "MigrationError",
    "drop_all",
    "embedding_type",
    "init",
    "load_migrations",
    "read_meta",
    "schema_version",
]
