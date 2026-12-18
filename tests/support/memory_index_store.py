"""An in-memory ``IndexStore``: the reference the conformance suite is checked against.

It is shaped like the database: one dictionary of rows per tier, and one edge
row per pair of tiers its two records are in. A view without the Tier 2 scope
raises when Tier 2 is named and does not see an edge row with either end in
Tier 2. It is test support, not a product backend.

It refuses what the database store refuses before it reads anything (issues
94 and 101): a tier that is not one of the ints 0, 1 and 2, and a string it
would compare or write that PostgreSQL text could not hold (NUL, a lone
surrogate); ``neighbours`` raises ``TypeError`` for a record ID that is not a
string. The checks are written again here rather than imported from the
store, so that the conformance suite compares two implementations, not one.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import AsyncIterator, Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from uuid import UUID

from ehr_strata.contracts import (
    Band,
    CanonicalRecord,
    Edge,
    EdgeHit,
    EdgeType,
    Hit,
    IndexDimensionError,
    Tier,
    TierAccessError,
    TierAssignment,
    TierQuery,
)
from ehr_strata.contracts.records import ensure_aware
from ehr_strata.index.migrations import IndexMeta
from ehr_strata.index.store import KEEP, StoredEdge
from ehr_strata.retrieval.filters import check_filters

_TOKEN = re.compile(r"[a-z0-9]+")

_TIERS: tuple[Tier, ...] = (0, 1, 2)


def _check_tier(tier: object) -> None:
    # bool is an int and 1.0 == 1: compare the type exactly.
    if type(tier) is not int or tier not in _TIERS:
        raise ValueError(f"tier must be one of the ints 0, 1 and 2, not {tier!r}")


def _check_storable(what: str, value: str) -> None:
    if "\x00" in value:
        raise ValueError(f"{what} contains NUL, which PostgreSQL text cannot hold")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{what} cannot be encoded as UTF-8") from None


@dataclass(frozen=True)
class _Row:
    record: CanonicalRecord
    band: Band | None
    text: str
    vector: tuple[float, ...]
    rules_fired: tuple[str, ...]
    as_of: datetime

    def hit(self, tier: Tier, distance: float | None = None, rank: float | None = None) -> Hit:
        return Hit(
            record_id=self.record.record_id,
            tier=tier,
            band=self.band,
            text=self.text,
            codes=self.record.codes,
            quantities=self.record.quantities,
            entry_time=self.record.entry_time,
            rules_fired=self.rules_fired,
            as_of=self.as_of,
            provenance=self.record.provenance,
            distance=distance,
            rank=rank,
        )


@dataclass(frozen=True)
class _EdgeRow:
    ehr_id: UUID
    edge: Edge
    src_tier: Tier
    dst_tier: Tier

    def touches(self, record_id: str, tier: Tier) -> bool:
        return (self.edge.src_record_id == record_id and self.src_tier == tier) or (
            self.edge.dst_record_id == record_id and self.dst_tier == tier
        )


@dataclass
class _State:
    dim: int
    tiers: dict[Tier, dict[str, _Row]] = field(default_factory=lambda: {0: {}, 1: {}, 2: {}})
    edges: list[_EdgeRow] = field(default_factory=list)


def _identity(edge: Edge) -> str:
    """Everything that makes an edge what it is: all of it but the weight."""
    return json.dumps(edge.model_dump(mode="json", exclude={"weight"}), sort_keys=True)


def _cosine_distance(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return 1.0 - dot / (math.hypot(*a) * math.hypot(*b))


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


class MemoryIndexStore:
    """Reference implementation of ``IndexStore`` over plain dictionaries."""

    def __init__(self, dim: int, *, _state: _State | None = None, tier2: bool = True) -> None:
        self._state = _state if _state is not None else _State(dim)
        self._tier2 = tier2
        self._meta = IndexMeta(
            embedding_model_id="memory",
            embedding_dim=dim,
            embedding_type="vector",
            fts_config="simple",
            rules_version=None,
            as_of=None,
            ingestion_watermark=None,
        )

    def without_tier2(self) -> MemoryIndexStore:
        """Return a view of the same index that may not read Tier 2."""
        return MemoryIndexStore(self._state.dim, _state=self._state, tier2=False)

    def _check_scope(self, tier: Tier) -> None:
        _check_tier(tier)
        if tier == 2 and not self._tier2:
            raise TierAccessError("this store was opened without the Tier 2 scope")

    def _check_dim(self, vector: Sequence[float]) -> None:
        if len(vector) != self._state.dim:
            raise IndexDimensionError(
                f"vector has {len(vector)} dimensions, the index has {self._state.dim}"
            )

    async def upsert(
        self, rec: CanonicalRecord, asg: TierAssignment, text: str, vector: Sequence[float]
    ) -> None:
        if asg.record_id != rec.record_id:
            raise ValueError("assignment record_id does not match the record")
        _check_storable("record_id", rec.record_id)
        _check_storable("text", text)
        self._check_dim(vector)
        # In a row below Tier 2, the rule names would give Tier 2 membership away.
        hidden = 2 in asg.tiers
        for tier, rows in self._state.tiers.items():
            if tier in asg.tiers:
                rows[rec.record_id] = _Row(
                    record=rec,
                    band=asg.band if tier == 0 else None,
                    text=text,
                    vector=tuple(vector),
                    rules_fired=() if hidden and tier != 2 else asg.rules_fired,
                    as_of=asg.as_of,
                )
            elif rows.pop(rec.record_id, None) is not None:
                self._drop_edges_of(rec.record_id, tier)

    def _drop_edges_of(self, record_id: str, tier: Tier) -> None:
        self._state.edges = [e for e in self._state.edges if not e.touches(record_id, tier)]

    def _tiers_of(self, record_id: str) -> list[Tier]:
        return [tier for tier, rows in self._state.tiers.items() if record_id in rows]

    async def delete_composition(self, versioned_object_id: str) -> int:
        _check_storable("versioned_object_id", versioned_object_id)
        gone: set[str] = set()
        for tier, rows in self._state.tiers.items():
            for record_id, row in list(rows.items()):
                if row.record.provenance.composition_uid.split("::")[0] == versioned_object_id:
                    del rows[record_id]
                    self._drop_edges_of(record_id, tier)
                    gone.add(record_id)
        return len(gone)

    async def replace_edges(self, ehr_id: UUID, edges: Iterable[Edge]) -> None:
        new_rows: list[_EdgeRow] = []
        seen: set[str] = set()
        for edge in edges:
            identity = _identity(edge)
            if identity in seen:
                raise ValueError(f"the same edge is given twice: {identity}")
            seen.add(identity)
            src_tiers = self._tiers_of(edge.src_record_id)
            dst_tiers = self._tiers_of(edge.dst_record_id)
            if not src_tiers or not dst_tiers:
                raise ValueError(f"an end of the edge is not stored in any tier: {identity}")
            new_rows.extend(
                _EdgeRow(ehr_id, edge, src_tier, dst_tier)
                for src_tier in src_tiers
                for dst_tier in dst_tiers
            )
        self._state.edges = [e for e in self._state.edges if e.ehr_id != ehr_id] + new_rows

    async def search(self, tier: Tier, q: TierQuery) -> list[Hit]:
        self._check_scope(tier)
        check_filters(q.filters)
        if q.vector is not None:
            self._check_dim(q.vector)
        candidates = [
            row
            for row in self._state.tiers[tier].values()
            if row.record.provenance.ehr_id == q.ehr_id
            and all(f.matches(row.record) for f in q.filters)
            and (tier != 0 or q.include_past or row.band == "current")
        ]
        hits: list[Hit]
        if q.vector is not None:
            hits = [
                row.hit(tier, distance=_cosine_distance(q.vector, row.vector)) for row in candidates
            ]
            hits.sort(key=lambda h: (h.distance, h.record_id))
        elif q.text is not None:
            wanted = _tokens(q.text)
            hits = [
                row.hit(tier, rank=float(len(wanted)))
                for row in candidates
                if wanted and wanted <= _tokens(row.text)
            ]
            hits.sort(key=lambda h: h.record_id)
        else:
            hits = [row.hit(tier) for row in candidates]
            hits.sort(
                key=lambda h: (
                    h.entry_time is None,
                    -(h.entry_time.timestamp() if h.entry_time else 0.0),
                    h.record_id,
                )
            )
        return hits[: q.k]

    async def neighbours(
        self,
        record_ids: Sequence[str],
        to_tier: Tier,
        edge_types: Collection[EdgeType] | None,
    ) -> list[EdgeHit]:
        self._check_scope(to_tier)
        for record_id in record_ids:
            if not isinstance(record_id, str):
                raise TypeError(
                    f"record_ids: a record ID must be a string, not {type(record_id).__name__}"
                )
            _check_storable("record_ids: a record ID", record_id)
        for edge_type in edge_types or ():
            _check_storable("edge_types: an edge type", edge_type)
        sources = set(record_ids)
        targets = self._state.tiers[to_tier]
        followed: dict[str, Edge] = {}
        for row in self._state.edges:
            if (
                row.edge.src_record_id in sources
                and row.dst_tier == to_tier
                and (edge_types is None or row.edge.edge_type in edge_types)
                # Without the scope, an edge with either end in Tier 2 does not exist.
                and (self._tier2 or 2 not in (row.src_tier, row.dst_tier))
            ):
                # A source in several tiers has several rows for one edge.
                followed[_identity(row.edge)] = row.edge
        found = [
            EdgeHit(edge=e, hit=targets[e.dst_record_id].hit(to_tier)) for e in followed.values()
        ]
        found.sort(
            key=lambda n: (
                n.edge.src_record_id,
                n.edge.dst_record_id,
                n.edge.edge_type,
                _identity(n.edge),
            )
        )
        return found

    async def iter_edges(
        self,
        *,
        ehr_id: UUID | None = None,
        edge_types: Collection[EdgeType] | None = None,
        batch_size: int = 1000,
    ) -> AsyncIterator[StoredEdge]:
        """Yield every edge row, as ``PostgresIndexStore.iter_edges`` does.

        Rows with no end in Tier 2 first, then the others, each in key order.
        Refuses what that store refuses, the scope first.
        """
        if not self._tier2:
            raise TierAccessError("iter_edges needs every tier, and this view has no Tier 2 scope")
        if type(batch_size) is not int or batch_size < 1:
            raise ValueError(f"batch_size must be an int of at least 1, not {batch_size!r}")
        if ehr_id is not None and not isinstance(ehr_id, UUID):
            raise ValueError("ehr_id must be a UUID or None")
        if edge_types is not None:
            if isinstance(edge_types, str | bytes | bytearray):
                raise ValueError("edge_types must be a collection of edge types, not a string")
            for edge_type in edge_types:
                if not isinstance(edge_type, str):
                    raise ValueError("edge_types: an edge type must be a string")
                _check_storable("edge_types: an edge type", edge_type)

        def key(row: _EdgeRow) -> tuple[object, ...]:
            e = row.edge
            evidence = json.dumps(dict(e.evidence), sort_keys=True)
            return (
                e.src_record_id,
                row.src_tier,
                e.dst_record_id,
                row.dst_tier,
                e.edge_type,
                e.source,
                evidence,
            )

        for in_tier2 in (False, True):
            for row in sorted(self._state.edges, key=key):
                if (2 in (row.src_tier, row.dst_tier)) != in_tier2:
                    continue
                if ehr_id is not None and row.ehr_id != ehr_id:
                    continue
                if edge_types is not None and row.edge.edge_type not in edge_types:
                    continue
                yield StoredEdge(row.ehr_id, row.edge, row.src_tier, row.dst_tier)

    async def meta(self) -> IndexMeta:
        return self._meta

    async def update_meta(
        self,
        *,
        rules_version: object = KEEP,
        as_of: object = KEEP,
        ingestion_watermark: object = KEEP,
    ) -> None:
        if rules_version is not KEEP and rules_version is not None:
            _check_storable("rules_version", rules_version)
        if as_of is not KEEP and as_of is not None:
            as_of = ensure_aware(as_of)
        if ingestion_watermark is not KEEP and ingestion_watermark is not None:
            ingestion_watermark = ensure_aware(ingestion_watermark)
        self._meta = replace(
            self._meta,
            rules_version=self._meta.rules_version if rules_version is KEEP else rules_version,
            as_of=self._meta.as_of if as_of is KEEP else as_of,
            ingestion_watermark=(
                self._meta.ingestion_watermark
                if ingestion_watermark is KEEP
                else ingestion_watermark
            ),
        )

    async def fingerprint(self) -> str:
        rows = sorted(
            json.dumps(
                [
                    tier,
                    row.record.model_dump(mode="json"),
                    row.band,
                    row.text,
                    list(row.vector),
                    list(row.rules_fired),
                    row.as_of.isoformat(),
                ],
                sort_keys=True,
            )
            for tier, tier_rows in self._state.tiers.items()
            for row in tier_rows.values()
        )
        edges = sorted(
            json.dumps(
                [str(e.ehr_id), e.edge.model_dump(mode="json"), e.src_tier, e.dst_tier],
                sort_keys=True,
            )
            for e in self._state.edges
        )
        return hashlib.sha256(json.dumps([self._state.dim, rows, edges]).encode()).hexdigest()
