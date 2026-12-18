"""The index store on PostgreSQL with pgvector, through asyncpg (ADR-0003, ADR-0017).

:class:`PostgresIndexStore` implements the ``IndexStore`` contract of
``ehr_strata.contracts.index`` on the schema of ``ehr_strata.index.migrations``.
It is bound to the credentials of its connection pool, and what it may read
is decided by the database, not by a setting of its own: when it opens, it
asks the server whether its role may read the ``tier2`` schema. A store whose
role is a member of ``strata_writer`` or ``strata_reader_t2`` has the Tier 2
scope; one that is only a member of ``strata_reader`` does not, raises
``TierAccessError`` whenever Tier 2 is named and never reads ``tier2.edges``.
Should the store ever get that wrong, the database still refuses, and the
refusal is raised as ``TierAccessError`` too.

Writing needs the Tier 2 scope: an upsert decides about every tier, and
``replace_edges`` and ``delete_composition`` touch the Tier 2 tables. In a
deployment only the ingestion side, as a member of ``strata_writer``, writes.

Beyond the six methods of the contract the store offers what ingestion,
retier and the provenance endpoint need. They are methods of this class only,
not of the ``IndexStore`` protocol, which changes only with an ADR:

- :meth:`PostgresIndexStore.meta` reads ``public.meta``: the embedding model,
  dimension and type and the text search configuration the index was built
  with (written once, by ``migrations.init``), and the ingestion state;
- :meth:`PostgresIndexStore.update_meta` writes the ingestion state
  (``rules_version``, ``as_of``, ``ingestion_watermark``), the only columns of
  ``meta`` the writer role may change;
- :meth:`PostgresIndexStore.get_record` looks a record up by ``record_id`` in
  every tier the store may read;
- :meth:`PostgresIndexStore.iter_records` enumerates the stored records, of
  one EHR or all, in one tier or all, with what an upsert needs to store them
  again;
- :meth:`PostgresIndexStore.iter_edges` enumerates the stored edge rows, of
  one EHR or all, with the tiers of both ends, so the link builder (#31) can
  tell whether ``replace_edges`` would change anything (ADR-0017, amendment
  for #31).

SQL text is fixed. The only things ever placed into it are the names of the
three tier schemas, the pgvector type recorded in ``meta`` (``vector`` or
``halfvec``) and fragments chosen from constants; every value is a bound
parameter. A vector is passed in pgvector's text form and cast on the server.

Input is checked before any SQL is built or any connection is used (issue
94, ADR-0017). A tier is one of the ``int`` values 0, 1 and 2 and nothing
else: ``-1``, ``3``, ``True``, ``1.0`` or ``"1"`` is a ``ValueError``,
whatever the scope and whatever is stored, so a tier can never pick a schema
by Python's negative indexing. A store without the Tier 2 scope then raises
``TierAccessError`` for Tier 2 before it looks at anything else in the
request. A string the store sends to be compared (every field
``ehr_strata.retrieval.filters.compared_fields`` lists, the record IDs
``neighbours`` and ``get_record`` look up and the edge types ``neighbours``
follows) that holds NUL or does not encode as UTF-8 is a ``ValueError``:
PostgreSQL text holds neither, so no stored value can match it. On the write
paths, the record ID and text of ``upsert``, the composition ID of
``delete_composition`` and the rules version of ``update_meta`` are refused
the same way; a record ID passed to ``neighbours`` that is not a string is a
``TypeError`` (issue 101).
"""

from __future__ import annotations

import contextlib
import enum
import hashlib
import json
import math
import re
import struct
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType, TracebackType
from typing import Any, Final, Self
from uuid import UUID

# asyncpg ships no type information, so a pool and a connection are Any here.
import asyncpg  # type: ignore[import-untyped]

from ehr_strata.contracts import (
    CanonicalRecord,
    Edge,
    EdgeHit,
    EdgeType,
    Hit,
    IndexDimensionError,
    StructuredFilter,
    Tier,
    TierAccessError,
    TierAssignment,
    TierQuery,
)
from ehr_strata.contracts.records import ensure_aware
from ehr_strata.index.migrations import TIER_SCHEMAS, IndexMeta, MigrationError, read_meta
from ehr_strata.retrieval.filters import check_filters

TIERS: Final[tuple[Tier, ...]] = (0, 1, 2)

_EMBEDDING_TYPES: Final = frozenset({"vector", "halfvec"})

# Whether the role of the session may read Tier 2. The table checks run only
# when the schema is usable: naming a table in a schema without USAGE is
# itself an error.
_SCOPE_SQL: Final = """
SELECT CASE WHEN has_schema_privilege('tier2', 'USAGE') THEN
    has_table_privilege('tier2.records', 'SELECT')
    AND has_table_privilege('tier2.codes', 'SELECT')
    AND has_table_privilege('tier2.quantities', 'SELECT')
    AND has_table_privilege('tier2.edges', 'SELECT')
ELSE false END
"""

# A row of a records table as a Hit needs it.
_HIT_COLUMNS: Final = (
    "r.record_id, r.band, r.text, r.record::text AS record, r.rules_fired, r.as_of"
)

# struct format of one component of each pgvector type.
_STORAGE_FORMAT: Final[Mapping[str, str]] = MappingProxyType({"vector": "<f", "halfvec": "<e"})

# The words of a lexical query or text, as the in-memory reference reads them.
_WORD: Final = re.compile(r"[a-z0-9]+")

# The indexed side of a lexical match, written in SQL with the same meaning as
# _WORD: lower-case with full Unicode case mapping (as Python's str.lower),
# then everything that is not a-z or 0-9 becomes a space.
_DOCUMENT: Final = "regexp_replace(lower(r.text COLLATE pg_unicode_fast), '[^a-z0-9]+', ' ', 'g')"

_OPERATORS: Final[Mapping[str, str]] = MappingProxyType(
    {"<": "<", "<=": "<=", "=": "=", ">=": ">=", ">": ">"}
)

_EDGE_COLUMNS: Final = (
    "ehr_id, src_record_id, dst_record_id, src_tier, dst_tier, edge_type, source, evidence, weight"
)


class _Keep(enum.Enum):
    KEEP = enum.auto()


KEEP: Final = _Keep.KEEP
"""Default of :meth:`PostgresIndexStore.update_meta`: leave the value as it is."""


@dataclass(frozen=True)
class StoredRecord:
    """One record as the index holds it, in every tier the store may read.

    ``text`` and ``vector`` are what was embedded and the embedding, so that a
    caller such as retier can store the record again with a new assignment
    without the CDR and without embedding it again. The vector is read back
    from the database, at the precision of the column type.
    """

    record: CanonicalRecord
    text: str
    vector: tuple[float, ...]
    hits: Mapping[Tier, Hit]
    """The record's row in each tier it is in, as far as the store may see."""

    @property
    def tiers(self) -> frozenset[Tier]:
        """The tiers the record is in, as far as the store may see."""
        return frozenset(self.hits)


@dataclass(frozen=True, slots=True)
class StoredEdge:
    """One edge row as the index holds it: the edge, the EHR whose call wrote it, both tiers.

    An edge between records in several tiers has one row per pair of tiers
    (ADR-0017); each row is one ``StoredEdge``.
    """

    ehr_id: UUID
    """The EHR of the ``replace_edges`` call that wrote the row."""
    edge: Edge
    src_tier: Tier
    dst_tier: Tier


def _check_tier(tier: object) -> None:
    """Refuse anything but the ``int`` values of the fixed tier set.

    ``bool`` is a subclass of ``int`` and ``1.0 == 1``, so a membership test
    alone would let ``True`` and ``1.0`` through; the type is compared exactly.
    """
    if type(tier) is not int or tier not in TIERS:
        raise ValueError(f"tier must be one of the ints 0, 1 and 2, not {tier!r}")


def _check_storable(what: str, value: object) -> None:
    """Refuse a string PostgreSQL text cannot hold: one with NUL or a lone surrogate."""
    if not isinstance(value, str):
        return
    if "\x00" in value:
        raise ValueError(f"{what} contains NUL, which PostgreSQL text cannot hold")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{what} cannot be encoded as UTF-8 (it holds a lone surrogate)") from None


def check_edge_query(
    ehr_id: object, edge_types: Collection[object] | None, batch_size: object
) -> None:
    """Refuse arguments of ``iter_edges`` that the store cannot use (#31).

    Shared by every store with ``iter_edges``, so that they refuse the same.
    ``bool`` is an int and ``"x"`` a collection of strings: both are refused.

    Raises:
        ValueError: see ``PostgresIndexStore.iter_edges``.
    """
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError(f"batch_size must be an int of at least 1, not {batch_size!r}")
    if ehr_id is not None and not isinstance(ehr_id, UUID):
        raise ValueError(f"ehr_id must be a UUID or None, not a {type(ehr_id).__name__}")
    if edge_types is None:
        return
    if isinstance(edge_types, str | bytes | bytearray):
        raise ValueError("edge_types must be a collection of edge types, not a bare string")
    for edge_type in edge_types:
        if not isinstance(edge_type, str):
            raise ValueError(f"edge_types: an edge type must be a string, not {edge_type!r}")
        _check_storable("edge_types: an edge type", edge_type)


def _vector_from_text(text: str) -> tuple[float, ...]:
    """Parse pgvector's text form, ``[1,0.5,0]``."""
    inner = text.strip().removeprefix("[").removesuffix("]")
    return tuple(float(part) for part in inner.split(",")) if inner else ()


def _hit(tier: Tier, row: Any, *, distance: float | None = None, rank: float | None = None) -> Hit:
    record = CanonicalRecord.model_validate_json(row["record"])
    return Hit(
        record_id=row["record_id"],
        tier=tier,
        band=row["band"],
        text=row["text"],
        codes=record.codes,
        quantities=record.quantities,
        entry_time=record.entry_time,
        rules_fired=tuple(row["rules_fired"]),
        as_of=row["as_of"],
        provenance=record.provenance,
        distance=distance,
        rank=rank,
    )


def _identity(edge: Edge) -> str:
    """Everything that makes an edge what it is: all of it but the weight."""
    return json.dumps(edge.model_dump(mode="json", exclude={"weight"}), sort_keys=True)


def _edge_from_row(row: Any) -> Edge:
    return Edge(
        src_record_id=row["src_record_id"],
        dst_record_id=row["dst_record_id"],
        edge_type=row["edge_type"],
        source=row["source"],
        evidence=json.loads(row["evidence"]),
        weight=float(row["weight"]),
    )


def _filter_conditions(schema: str, f: StructuredFilter, bind: Callable[[Any], str]) -> list[str]:
    """Translate one filter into SQL conditions on ``r``, a row of ``schema.records``.

    The meaning is that of ``StructuredFilter.matches``: codes by terminology
    and code only, magnitudes compared as double precision and only within
    the same units string, ``time_from`` inclusive, ``time_to`` exclusive.
    """
    conditions: list[str] = []
    if f.code is not None:
        terminology, code = bind(f.code.terminology), bind(f.code.code)
        conditions.append(
            f"(EXISTS (SELECT 1 FROM {schema}.codes c WHERE c.record_id = r.record_id"
            f" AND c.terminology = {terminology} AND c.code = {code})"
            f" OR EXISTS (SELECT 1 FROM {schema}.quantities q WHERE q.record_id = r.record_id"
            f" AND q.terminology = {terminology} AND q.code = {code}))"
        )
    if f.archetype_node_id is not None:
        conditions.append(f"r.archetype_node_id = {bind(f.archetype_node_id)}")
    if f.quantity is not None:
        p = f.quantity
        on_quantity = ["q.record_id = r.record_id", f"q.units = {bind(p.units)}"]
        if p.name is not None:
            on_quantity.append(f"q.name = {bind(p.name)}")
        if p.code is not None:
            on_quantity.append(f"q.terminology = {bind(p.code.terminology)}")
            on_quantity.append(f"q.code = {bind(p.code.code)}")
        if p.operator == "between":
            on_quantity.append(
                f"q.magnitude BETWEEN {bind(p.magnitude)}::float8"
                f" AND {bind(p.magnitude_to)}::float8"
            )
        else:
            on_quantity.append(f"q.magnitude {_OPERATORS[p.operator]} {bind(p.magnitude)}::float8")
        conditions.append(
            f"EXISTS (SELECT 1 FROM {schema}.quantities q WHERE {' AND '.join(on_quantity)})"
        )
    if f.time_from is not None:
        conditions.append(f"r.entry_time >= {bind(f.time_from)}::timestamptz")
    if f.time_to is not None:
        conditions.append(f"r.entry_time < {bind(f.time_to)}::timestamptz")
    return conditions


class PostgresIndexStore:
    """``IndexStore`` on the PostgreSQL index database.

    Open one with :meth:`connect` (the store owns the pool and closes it) or
    :meth:`from_pool` (the caller owns the pool). Both read ``public.meta`` and
    ask the database for the Tier 2 scope of the pool's role once.
    """

    def __init__(self, pool: Any, meta: IndexMeta, tier2_scope: bool, *, owns_pool: bool) -> None:
        """Wrap ``pool``; use :meth:`connect` or :meth:`from_pool` rather than this."""
        if meta.embedding_type not in _EMBEDDING_TYPES:
            raise MigrationError(f"unknown embedding type in meta: {meta.embedding_type!r}")
        self._pool = pool
        self._meta = meta
        self._tier2 = tier2_scope
        self._owns_pool = owns_pool
        self._embedding_type: str = meta.embedding_type

    @classmethod
    async def connect(cls, dsn: str, *, min_size: int = 1, max_size: int = 10) -> Self:
        """Open a pool on ``dsn`` and return a store that owns it.

        Raises:
            MigrationError: if the database holds no index (run ``migrations.init``).
        """
        pool = await asyncpg.create_pool(dsn, min_size=min_size, max_size=max_size)
        try:
            return await cls.from_pool(pool, _owns_pool=True)
        except BaseException:
            await pool.close()
            raise

    @classmethod
    async def from_pool(cls, pool: Any, *, _owns_pool: bool = False) -> Self:
        """Return a store over an asyncpg pool the caller keeps and closes.

        Raises:
            MigrationError: if the database holds no index (run ``migrations.init``).
        """
        async with pool.acquire() as connection:
            meta = await read_meta(connection)
            if meta is None:
                raise MigrationError("the database holds no index; run migrations.init first")
            scope = bool(await connection.fetchval(_SCOPE_SQL))
        return cls(pool, meta, scope, owns_pool=_owns_pool)

    async def close(self) -> None:
        """Close the pool if the store opened it; otherwise do nothing."""
        if self._owns_pool:
            await self._pool.close()

    async def __aenter__(self) -> Self:
        """Return the store; it is closed when the block ends."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the store."""
        await self.close()

    @property
    def tier2_scope(self) -> bool:
        """Whether the database lets this store's role read Tier 2."""
        return self._tier2

    @property
    def dim(self) -> int:
        """The dimension of the index's vectors."""
        return self._meta.embedding_dim

    # --- helpers -----------------------------------------------------------------

    def _check_scope(self, tier: Tier) -> None:
        """Refuse a tier outside the set, then Tier 2 without the scope."""
        _check_tier(tier)
        if tier == 2 and not self._tier2:
            raise TierAccessError("this store's database role may not read Tier 2")

    def _require_every_tier(self, what: str) -> None:
        if not self._tier2:
            raise TierAccessError(
                f"{what} needs every tier, and this store's database role may not read Tier 2"
            )

    def _visible_tiers(self) -> tuple[Tier, ...]:
        return TIERS if self._tier2 else (0, 1)

    def _vector_text(self, vector: Sequence[float]) -> str:
        if len(vector) != self.dim:
            raise IndexDimensionError(
                f"vector has {len(vector)} dimensions, the index has {self.dim}"
            )
        values = [float(x) for x in vector]
        if not all(math.isfinite(x) for x in values):
            raise ValueError("vector has a component that is not finite")
        # The column stores 4-byte floats (vector) or 2-byte floats (halfvec).
        # Round each component the same way, so that a value the column cannot
        # hold, or a vector that would become all zeros there, is refused here
        # with a ValueError rather than by the database.
        storage = _STORAGE_FORMAT[self._embedding_type]
        try:
            stored = [struct.unpack(storage, struct.pack(storage, x))[0] for x in values]
        except OverflowError:
            raise ValueError(
                f"vector has a component out of the range of {self._embedding_type}"
            ) from None
        if not any(stored):
            raise ValueError(
                f"vector is all zeros as {self._embedding_type}; its cosine distance is undefined"
            )
        return "[" + ",".join(repr(x) for x in values) + "]"

    @contextlib.asynccontextmanager
    async def _acquire(
        self, what: str, refusal: type[PermissionError] = PermissionError
    ) -> AsyncIterator[Any]:
        """Yield a connection; a privilege error of the database is raised as ``refusal``."""
        try:
            async with self._pool.acquire() as connection:
                yield connection
        except asyncpg.InsufficientPrivilegeError as exc:
            raise refusal(f"{what}: the database refused: {exc}") from exc

    # --- IndexStore -----------------------------------------------------------------

    async def upsert(
        self, rec: CanonicalRecord, asg: TierAssignment, text: str, vector: Sequence[float]
    ) -> None:
        """Store ``rec`` in exactly the tiers of ``asg``; see ``IndexStore.upsert``.

        A membership that is kept is updated in place (``INSERT ... ON
        CONFLICT DO UPDATE``), so its edges stay; a membership that is removed
        is deleted, and the trigger of its table removes its edges. Everything
        happens in one transaction.

        Raises:
            ValueError: if ``asg`` is for another record, ``rec.record_id`` or
                ``text`` holds NUL or a lone surrogate, or ``vector`` has a
                component that is not finite or is all zeros.
            IndexDimensionError: if ``vector`` has another dimension than the index.
            TierAccessError: if the store may not read Tier 2.
            PermissionError: if the database role may not write.
        """
        if asg.record_id != rec.record_id:
            raise ValueError("assignment record_id does not match the record")
        _check_storable("record_id", rec.record_id)
        _check_storable("text", text)
        embedding = self._vector_text(vector)
        self._require_every_tier("upsert")
        provenance = rec.provenance
        record_json = rec.model_dump_json()
        # Below Tier 2 the rule names would give Tier 2 membership away.
        hidden = 2 in asg.tiers
        code_columns = (
            [i for i, _ in enumerate(rec.codes)],
            [c.terminology for c in rec.codes],
            [c.code for c in rec.codes],
            [c.display for c in rec.codes],
            [c.path for c in rec.codes],
        )
        quantity_columns = (
            [i for i, _ in enumerate(rec.quantities)],
            [q.name for q in rec.quantities],
            [q.code.terminology if q.code else None for q in rec.quantities],
            [q.code.code if q.code else None for q in rec.quantities],
            [q.code.display if q.code else None for q in rec.quantities],
            [q.code.path if q.code else None for q in rec.quantities],
            [q.magnitude for q in rec.quantities],
            [q.units for q in rec.quantities],
            [q.path for q in rec.quantities],
        )
        async with self._acquire("upsert") as connection, connection.transaction():
            for tier in TIERS:
                schema = TIER_SCHEMAS[tier]
                if tier not in asg.tiers:
                    await connection.execute(
                        f"DELETE FROM {schema}.records WHERE record_id = $1", rec.record_id
                    )
                    continue
                await connection.execute(
                    f"""
                    INSERT INTO {schema}.records (
                        record_id, ehr_id, composition_uid, entry_path, template_id,
                        archetype_node_id, time_committed, entry_time, band, text, record,
                        embedding, rules_fired, as_of)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::text::jsonb,
                        $12::text::{self._embedding_type}, $13::text[], $14)
                    ON CONFLICT (record_id) DO UPDATE SET
                        ehr_id = EXCLUDED.ehr_id,
                        composition_uid = EXCLUDED.composition_uid,
                        entry_path = EXCLUDED.entry_path,
                        template_id = EXCLUDED.template_id,
                        archetype_node_id = EXCLUDED.archetype_node_id,
                        time_committed = EXCLUDED.time_committed,
                        entry_time = EXCLUDED.entry_time,
                        band = EXCLUDED.band,
                        text = EXCLUDED.text,
                        record = EXCLUDED.record,
                        embedding = EXCLUDED.embedding,
                        rules_fired = EXCLUDED.rules_fired,
                        as_of = EXCLUDED.as_of
                    """,
                    rec.record_id,
                    provenance.ehr_id,
                    provenance.composition_uid,
                    provenance.entry_path,
                    provenance.template_id,
                    provenance.archetype_node_id,
                    provenance.time_committed,
                    rec.entry_time,
                    asg.band if tier == 0 else None,
                    text,
                    record_json,
                    embedding,
                    [] if hidden and tier != 2 else list(asg.rules_fired),
                    asg.as_of,
                )
                await connection.execute(
                    f"""
                    INSERT INTO {schema}.codes
                        (record_id, ordinal, terminology, code, display, path)
                    SELECT $1, t.* FROM unnest($2::integer[], $3::text[], $4::text[], $5::text[],
                        $6::text[]) AS t
                    ON CONFLICT (record_id, ordinal) DO UPDATE SET
                        terminology = EXCLUDED.terminology,
                        code = EXCLUDED.code,
                        display = EXCLUDED.display,
                        path = EXCLUDED.path
                    """,
                    rec.record_id,
                    *code_columns,
                )
                await connection.execute(
                    f"DELETE FROM {schema}.codes WHERE record_id = $1 AND ordinal >= $2",
                    rec.record_id,
                    len(rec.codes),
                )
                await connection.execute(
                    f"""
                    INSERT INTO {schema}.quantities (record_id, ordinal, name, terminology, code,
                        code_display, code_path, magnitude, units, path)
                    SELECT $1, t.* FROM unnest($2::integer[], $3::text[], $4::text[], $5::text[],
                        $6::text[], $7::text[], $8::float8[], $9::text[], $10::text[]) AS t
                    ON CONFLICT (record_id, ordinal) DO UPDATE SET
                        name = EXCLUDED.name,
                        terminology = EXCLUDED.terminology,
                        code = EXCLUDED.code,
                        code_display = EXCLUDED.code_display,
                        code_path = EXCLUDED.code_path,
                        magnitude = EXCLUDED.magnitude,
                        units = EXCLUDED.units,
                        path = EXCLUDED.path
                    """,
                    rec.record_id,
                    *quantity_columns,
                )
                await connection.execute(
                    f"DELETE FROM {schema}.quantities WHERE record_id = $1 AND ordinal >= $2",
                    rec.record_id,
                    len(rec.quantities),
                )

    async def delete_composition(self, versioned_object_id: str) -> int:
        """Remove every record of a composition, in every tier; see ``IndexStore``.

        Child rows go by ``ON DELETE CASCADE`` and edges by the trigger of each
        records table, in one transaction.

        Raises:
            ValueError: if ``versioned_object_id`` holds NUL or a lone surrogate.
            TierAccessError: if the store may not read Tier 2.
            PermissionError: if the database role may not write.
        """
        self._require_every_tier("delete_composition")
        _check_storable("versioned_object_id", versioned_object_id)
        removed: set[str] = set()
        async with self._acquire("delete_composition") as connection, connection.transaction():
            for schema in TIER_SCHEMAS:
                rows = await connection.fetch(
                    f"DELETE FROM {schema}.records WHERE versioned_object_id = $1 "
                    "RETURNING record_id",
                    versioned_object_id,
                )
                removed.update(row["record_id"] for row in rows)
        return len(removed)

    async def replace_edges(self, ehr_id: UUID, edges: Iterable[Edge]) -> None:
        """Replace all edges of one EHR; see ``IndexStore.replace_edges``.

        The records at both ends are locked (``FOR SHARE``) until the
        transaction ends, so none of them can leave a tier between the check
        and the insert. An edge with an end in Tier 2 goes to ``tier2.edges``,
        every other one to ``public.edges``.

        Raises:
            ValueError: if the same edge is given twice, or an end of an edge
                is not stored in any tier. Nothing is changed then.
            TierAccessError: if the store may not read Tier 2.
            PermissionError: if the database role may not write.
        """
        given = list(edges)
        seen: set[str] = set()
        for edge in given:
            identity = _identity(edge)
            if identity in seen:
                raise ValueError(f"the same edge is given twice: {identity}")
            seen.add(identity)
        self._require_every_tier("replace_edges")
        ends = sorted({e.src_record_id for e in given} | {e.dst_record_id for e in given})
        async with self._acquire("replace_edges") as connection, connection.transaction():
            tiers_of: dict[str, list[Tier]] = {}
            for tier in TIERS:
                rows = await connection.fetch(
                    f"SELECT record_id FROM {TIER_SCHEMAS[tier]}.records "
                    "WHERE record_id = ANY($1::text[]) ORDER BY record_id FOR SHARE",
                    ends,
                )
                for row in rows:
                    tiers_of.setdefault(row["record_id"], []).append(tier)
            rows_by_table: dict[str, list[tuple[Any, ...]]] = {"public": [], "tier2": []}
            for edge in given:
                src_tiers = tiers_of.get(edge.src_record_id, [])
                dst_tiers = tiers_of.get(edge.dst_record_id, [])
                if not src_tiers or not dst_tiers:
                    raise ValueError(
                        f"an end of the edge is not stored in any tier: {_identity(edge)}"
                    )
                evidence = json.dumps(dict(edge.evidence), sort_keys=True)
                for src_tier in src_tiers:
                    for dst_tier in dst_tiers:
                        table = "tier2" if 2 in (src_tier, dst_tier) else "public"
                        rows_by_table[table].append(
                            (
                                edge.src_record_id,
                                edge.dst_record_id,
                                src_tier,
                                dst_tier,
                                edge.edge_type,
                                edge.source,
                                evidence,
                                edge.weight,
                            )
                        )
            for table, rows in rows_by_table.items():
                await connection.execute(f"DELETE FROM {table}.edges WHERE ehr_id = $1", ehr_id)
                if not rows:
                    continue
                columns = [list(column) for column in zip(*rows, strict=True)]
                await connection.execute(
                    f"""
                    INSERT INTO {table}.edges ({_EDGE_COLUMNS})
                    SELECT $1, t.src, t.dst, t.src_tier, t.dst_tier, t.edge_type, t.source,
                        t.evidence::jsonb, t.weight
                    FROM unnest($2::text[], $3::text[], $4::smallint[], $5::smallint[],
                        $6::text[], $7::text[], $8::text[], $9::float8[])
                        AS t(src, dst, src_tier, dst_tier, edge_type, source, evidence, weight)
                    """,
                    ehr_id,
                    *columns,
                )

    def search_sql(self, tier: Tier, q: TierQuery) -> tuple[str, list[Any]]:
        """Return the statement and the arguments :meth:`search` runs for ``q``.

        Public so that a test can ``EXPLAIN`` it. In Tier 0, unless
        ``q.include_past`` is set, the statement says ``band = 'current'`` as
        a literal: the HNSW index of Tier 0 is partial on exactly that
        condition, and the planner can match it only against a literal.

        It does not check the Tier 2 scope, because it reads nothing; it
        checks everything else :meth:`search` checks.

        Raises:
            ValueError: if ``tier`` is not one of 0, 1 and 2, or a compared
                string of ``q.filters`` holds NUL or a lone surrogate
                (``ehr_strata.retrieval.filters.FilterValueError``).
            IndexDimensionError: if ``q.vector`` has another dimension than the index.
        """
        _check_tier(tier)
        check_filters(q.filters)
        schema = TIER_SCHEMAS[tier]
        args: list[Any] = []

        def bind(value: Any) -> str:
            args.append(value)
            return f"${len(args)}"

        where = [f"r.ehr_id = {bind(q.ehr_id)}"]
        lateral = ""
        if tier == 0 and not q.include_past:
            where.append("r.band = 'current'")
        for f in q.filters:
            where.extend(_filter_conditions(schema, f, bind))
        if q.vector is not None:
            vector = bind(self._vector_text(q.vector))
            scores = f"r.embedding <=> {vector}::text::{self._embedding_type} AS distance"
            order = "distance, r.record_id"
        elif q.text is not None:
            # A question is words, never operators: the query is split into
            # words here and joined with AND by plainto_tsquery, and the text
            # is split the same way on the server. The stored fts column
            # splits differently ("mmol/L" is one token there), so it is not
            # used; the scan is bounded by ehr_id.
            words = " ".join(_WORD.findall(q.text.lower()))
            config = bind(self._meta.fts_config)
            query = f"plainto_tsquery({config}::regconfig, {bind(words)})"
            lateral = (
                f" CROSS JOIN LATERAL (SELECT to_tsvector({config}::regconfig, {_DOCUMENT})"
                " AS document) d"
            )
            where.append(f"d.document @@ {query}" if words else "false")
            scores = f"ts_rank_cd(d.document, {query})::float8 AS rank"
            order = "rank DESC, r.record_id"
        else:
            scores = "NULL::float8 AS distance"
            order = "r.entry_time DESC NULLS LAST, r.record_id"
        sql = (
            f"SELECT {_HIT_COLUMNS}, {scores} FROM {schema}.records r{lateral} "
            f"WHERE {' AND '.join(where)} ORDER BY {order} LIMIT {bind(q.k)}"
        )
        return sql, args

    async def search(self, tier: Tier, q: TierQuery) -> list[Hit]:
        """Return at most ``q.k`` records of one tier; see ``IndexStore.search``.

        Raises:
            ValueError: if ``tier`` is not one of 0, 1 and 2, or a compared
                string of ``q.filters`` holds NUL or a lone surrogate.
            TierAccessError: if this store may not read ``tier``.
            IndexDimensionError: if ``q.vector`` has another dimension than the index.
        """
        self._check_scope(tier)
        sql, args = self.search_sql(tier, q)
        refusal = TierAccessError if tier == 2 else PermissionError
        async with self._acquire("search", refusal) as connection:
            rows = await connection.fetch(sql, *args)
        if q.vector is not None:
            return [_hit(tier, row, distance=float(row["distance"])) for row in rows]
        if q.text is not None:
            return [_hit(tier, row, rank=float(row["rank"])) for row in rows]
        return [_hit(tier, row) for row in rows]

    async def neighbours(
        self,
        record_ids: Sequence[str],
        to_tier: Tier,
        edge_types: Collection[EdgeType] | None,
    ) -> list[EdgeHit]:
        """Follow edges from ``record_ids`` into ``to_tier``; see ``IndexStore.neighbours``.

        Without the Tier 2 scope only ``public.edges`` is read, which holds no
        edge with an end in Tier 2.

        Raises:
            TypeError: if a record ID is not a string.
            ValueError: if ``to_tier`` is not one of 0, 1 and 2, or a record
                ID or edge type holds NUL or a lone surrogate.
            TierAccessError: if this store may not read ``to_tier``.
        """
        self._check_scope(to_tier)
        for record_id in record_ids:
            if not isinstance(record_id, str):
                raise TypeError(
                    f"record_ids: a record ID must be a string, not {type(record_id).__name__}"
                )
            _check_storable("record_ids: a record ID", record_id)
        for edge_type in edge_types or ():
            _check_storable("edge_types: an edge type", edge_type)
        if edge_types is not None and not edge_types:
            return []
        args: list[Any] = [list(record_ids), to_tier]
        by_type = ""
        if edge_types is not None:
            args.append(sorted(edge_types))
            by_type = " AND e.edge_type = ANY($3::text[])"
        tables = ["public.edges", "tier2.edges"] if self._tier2 else ["public.edges"]
        # UNION: an edge whose source is in several tiers has a row for each.
        followed = " UNION ".join(
            "SELECT e.src_record_id, e.dst_record_id, e.edge_type, e.source, e.evidence, e.weight "
            f"FROM {table} e WHERE e.src_record_id = ANY($1::text[]) "
            f"AND e.dst_tier = $2::smallint{by_type}"
            for table in tables
        )
        sql = (
            "SELECT e.src_record_id, e.dst_record_id, e.edge_type, e.source, "
            f"e.evidence::text AS evidence, e.weight, {_HIT_COLUMNS} "
            f"FROM ({followed}) e JOIN {TIER_SCHEMAS[to_tier]}.records r "
            "ON r.record_id = e.dst_record_id"
        )
        async with self._acquire("neighbours", TierAccessError) as connection:
            rows = await connection.fetch(sql, *args)
        found = [EdgeHit(edge=_edge_from_row(row), hit=_hit(to_tier, row)) for row in rows]
        found.sort(
            key=lambda n: (
                n.edge.src_record_id,
                n.edge.dst_record_id,
                n.edge.edge_type,
                _identity(n.edge),
            )
        )
        return found

    async def fingerprint(self) -> str:
        """Return a hash of the whole content that does not depend on insertion order.

        It covers what the index was built with (model, dimension, type, text
        search configuration), every row of every tier with its child rows,
        and every edge row with its weight. Rows are read in key order from
        one snapshot and hashed as they stream, so the index need not fit in
        memory. Text is ordered with the ``C`` collation, so that two servers
        with different default collations agree.

        Raises:
            TierAccessError: if the store may not read Tier 2.
        """
        self._require_every_tier("fingerprint")
        digest = hashlib.sha256()

        def add(*values: Any) -> None:
            digest.update(json.dumps(values, default=str, ensure_ascii=False).encode() + b"\n")

        statements: list[tuple[str, str]] = [
            (
                "meta",
                "SELECT embedding_model_id, embedding_dim, embedding_type, fts_config "
                "FROM public.meta",
            )
        ]
        for tier, schema in enumerate(TIER_SCHEMAS):
            statements += [
                (
                    f"records {tier}",
                    "SELECT record_id, record::text, band, text, embedding::text, rules_fired, "
                    f'as_of FROM {schema}.records ORDER BY record_id COLLATE "C"',
                ),
                (
                    f"codes {tier}",
                    "SELECT record_id, ordinal, terminology, code, display, path "
                    f'FROM {schema}.codes ORDER BY record_id COLLATE "C", ordinal',
                ),
                (
                    f"quantities {tier}",
                    "SELECT record_id, ordinal, name, terminology, code, code_display, code_path, "
                    f"magnitude, units, path FROM {schema}.quantities "
                    'ORDER BY record_id COLLATE "C", ordinal',
                ),
            ]
        for table in ("public.edges", "tier2.edges"):
            statements.append(
                (
                    table,
                    "SELECT ehr_id, src_record_id, dst_record_id, src_tier, dst_tier, edge_type, "
                    f"source, evidence::text, weight FROM {table} "
                    'ORDER BY src_record_id COLLATE "C", src_tier, dst_record_id COLLATE "C", '
                    'dst_tier, edge_type COLLATE "C", source COLLATE "C", '
                    'evidence::text COLLATE "C"',
                )
            )
        async with (
            self._acquire("fingerprint", TierAccessError) as connection,
            connection.transaction(isolation="repeatable_read", readonly=True),
        ):
            for section, sql in statements:
                add(section)
                async for row in connection.cursor(sql):
                    add(*(v.isoformat() if isinstance(v, datetime) else v for v in row.values()))
        return digest.hexdigest()

    # --- beyond the contract ---------------------------------------------------------

    async def meta(self) -> IndexMeta:
        """Return ``public.meta`` as it is now.

        The embedding model, dimension and type and the text search
        configuration are written once, by ``migrations.init``, and never
        change; ``rules_version``, ``as_of`` and ``ingestion_watermark`` are
        written by :meth:`update_meta`.

        Raises:
            MigrationError: if the index has been dropped.
        """
        async with self._acquire("meta") as connection:
            meta = await read_meta(connection)
        if meta is None:
            raise MigrationError("the database holds no index any more")
        return meta

    async def update_meta(
        self,
        *,
        rules_version: str | _Keep | None = KEEP,
        as_of: datetime | _Keep | None = KEEP,
        ingestion_watermark: datetime | _Keep | None = KEEP,
    ) -> None:
        """Write the ingestion state in ``public.meta``; a value left at ``KEEP`` is not changed.

        ``rules_version`` is the version of the rule file the memberships
        were computed with, ``as_of`` their reference instant and
        ``ingestion_watermark`` the newest ``time_committed`` ingested.

        Raises:
            ValueError: if a datetime is naive, or ``rules_version`` holds NUL
                or a lone surrogate.
            PermissionError: if the database role may not write them.
        """
        if rules_version is not KEEP and rules_version is not None:
            _check_storable("rules_version", rules_version)
        values: list[Any] = []
        for value in (rules_version, as_of, ingestion_watermark):
            keep = value is KEEP
            if isinstance(value, datetime):
                value = ensure_aware(value)
            values += [not keep, None if keep else value]
        async with self._acquire("update_meta") as connection:
            await connection.execute(
                """
                UPDATE public.meta SET
                    rules_version = CASE WHEN $1 THEN $2::text ELSE rules_version END,
                    as_of = CASE WHEN $3 THEN $4::timestamptz ELSE as_of END,
                    ingestion_watermark = CASE WHEN $5 THEN $6::timestamptz
                        ELSE ingestion_watermark END
                """,
                *values,
            )

    async def _load(self, connection: Any, record_ids: Sequence[str]) -> dict[str, StoredRecord]:
        """Read ``record_ids`` from every tier the store may see."""
        found: dict[str, tuple[Any, dict[Tier, Hit]]] = {}
        for tier in self._visible_tiers():
            rows = await connection.fetch(
                f"SELECT {_HIT_COLUMNS}, r.embedding::text AS embedding "
                f"FROM {TIER_SCHEMAS[tier]}.records r WHERE r.record_id = ANY($1::text[])",
                list(record_ids),
            )
            for row in rows:
                _, hits = found.setdefault(row["record_id"], (row, {}))
                hits[tier] = _hit(tier, row)
        return {
            record_id: StoredRecord(
                record=CanonicalRecord.model_validate_json(row["record"]),
                text=row["text"],
                vector=_vector_from_text(row["embedding"]),
                hits=MappingProxyType(hits),
            )
            for record_id, (row, hits) in found.items()
        }

    async def get_record(self, record_id: str) -> StoredRecord | None:
        """Return the record with ``record_id`` in the tiers the store may see, or ``None``.

        A store without the Tier 2 scope does not look in Tier 2: a record that
        is only there is ``None``, and one that is also there lists only its
        other tiers.

        Raises:
            ValueError: if ``record_id`` holds NUL or a lone surrogate.
        """
        _check_storable("record_id", record_id)
        async with (
            self._acquire("get_record", TierAccessError) as connection,
            connection.transaction(isolation="repeatable_read", readonly=True),
        ):
            loaded = await self._load(connection, [record_id])
        return loaded.get(record_id)

    async def iter_records(
        self, *, ehr_id: UUID | None = None, tier: Tier | None = None, batch_size: int = 500
    ) -> AsyncIterator[StoredRecord]:
        """Yield the stored records in ``record_id`` order, a batch at a time.

        With ``tier`` only records in that tier are yielded, with ``ehr_id``
        only records of that EHR. Each record lists every tier it is in that
        the store may see, not only ``tier``. A store without the Tier 2 scope
        does not look in Tier 2. Each batch is read in a snapshot of its own,
        so a record that changes while the iteration runs is seen once,
        before or after the change.

        Raises:
            ValueError: if ``tier`` is neither ``None`` nor one of 0, 1 and 2,
                or ``batch_size`` is below 1.
            TierAccessError: if ``tier`` is 2 and the store may not read it.
        """
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        if tier is not None:
            self._check_scope(tier)
        tiers = (tier,) if tier is not None else self._visible_tiers()
        page = " UNION ".join(
            f"SELECT record_id FROM {TIER_SCHEMAS[t]}.records "
            'WHERE record_id COLLATE "C" > $1 AND ($2::uuid IS NULL OR ehr_id = $2::uuid)'
            for t in tiers
        )
        sql = f'SELECT record_id FROM ({page}) p ORDER BY record_id COLLATE "C" LIMIT $3'
        after = ""
        while True:
            async with (
                self._acquire("iter_records", TierAccessError) as connection,
                connection.transaction(isolation="repeatable_read", readonly=True),
            ):
                ids = [
                    row["record_id"]
                    for row in await connection.fetch(sql, after, ehr_id, batch_size)
                ]
                loaded = await self._load(connection, ids)
            for record_id in ids:
                if record_id in loaded:
                    yield loaded[record_id]
            if len(ids) < batch_size:
                return
            after = ids[-1]

    async def iter_edges(
        self,
        *,
        ehr_id: UUID | None = None,
        edge_types: Collection[EdgeType] | None = None,
        batch_size: int = 1000,
    ) -> AsyncIterator[StoredEdge]:
        """Yield the stored edge rows of both edge tables, a batch at a time.

        With ``ehr_id`` only the rows written by ``replace_edges`` for that
        EHR, with ``edge_types`` only rows of those types (an empty collection
        yields nothing). Rows come in key order, ``public.edges`` first. Each
        batch is read in a snapshot of its own; with one writer (the
        ingestion worker) nothing changes while the worker iterates.

        It needs every tier, as writing does: the rows of ``tier2.edges`` are
        Tier 2 data.

        Raises:
            TierAccessError: if the store may not read Tier 2; checked before
                anything else, so no other argument changes the answer.
            ValueError: if ``batch_size`` is not an int of at least 1,
                ``ehr_id`` is not a ``UUID``, ``edge_types`` is a bare string
                or bytes, or an edge type is not a string or holds NUL or a
                lone surrogate.
        """
        self._require_every_tier("iter_edges")
        check_edge_query(ehr_id, edge_types, batch_size)
        if edge_types is not None and not edge_types:
            return
        types = None if edge_types is None else sorted(edge_types)
        key = (
            'src_record_id COLLATE "C", src_tier, dst_record_id COLLATE "C", dst_tier, '
            'edge_type COLLATE "C", source COLLATE "C", evidence::text COLLATE "C"'
        )
        for table in ("public.edges", "tier2.edges"):
            after: tuple[Any, ...] | None = None
            while True:
                where = [
                    "($1::uuid IS NULL OR ehr_id = $1::uuid)",
                    "($2::text[] IS NULL OR edge_type = ANY($2::text[]))",
                ]
                args: list[Any] = [ehr_id, types, batch_size]
                if after is not None:
                    where.append(
                        f'({key}) > ($4 COLLATE "C", $5::smallint, $6 COLLATE "C", '
                        '$7::smallint, $8 COLLATE "C", $9 COLLATE "C", $10 COLLATE "C")'
                    )
                    args.extend(after)
                sql = (
                    f"SELECT {_EDGE_COLUMNS.replace('evidence', 'evidence::text AS evidence')} "
                    f"FROM {table} WHERE {' AND '.join(where)} ORDER BY {key} LIMIT $3"
                )
                async with (
                    self._acquire("iter_edges", TierAccessError) as connection,
                    connection.transaction(isolation="repeatable_read", readonly=True),
                ):
                    rows = await connection.fetch(sql, *args)
                for row in rows:
                    yield StoredEdge(
                        ehr_id=row["ehr_id"],
                        edge=_edge_from_row(row),
                        src_tier=row["src_tier"],
                        dst_tier=row["dst_tier"],
                    )
                if len(rows) < batch_size:
                    break
                last = rows[-1]
                after = (
                    last["src_record_id"],
                    last["src_tier"],
                    last["dst_record_id"],
                    last["dst_tier"],
                    last["edge_type"],
                    last["source"],
                    last["evidence"],
                )


__all__ = [
    "KEEP",
    "TIERS",
    "PostgresIndexStore",
    "StoredEdge",
    "StoredRecord",
    "check_edge_query",
]
