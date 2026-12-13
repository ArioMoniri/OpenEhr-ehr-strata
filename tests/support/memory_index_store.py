"""An in-memory ``IndexStore``: the reference the conformance suite is checked against.

It keeps the same separation as the database: one dictionary per tier, edges
that touch Tier 2 apart from the others, and a view without the Tier 2 scope
that raises instead of answering. It is test support, not a product backend.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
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

_TOKEN = re.compile(r"[a-z0-9]+")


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


@dataclass
class _State:
    dim: int
    tiers: dict[Tier, dict[str, _Row]] = field(default_factory=lambda: {0: {}, 1: {}, 2: {}})
    edges: dict[UUID, list[Edge]] = field(default_factory=dict)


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

    def without_tier2(self) -> MemoryIndexStore:
        """Return a view of the same index that may not read Tier 2."""
        return MemoryIndexStore(self._state.dim, _state=self._state, tier2=False)

    def _check_scope(self, tier: Tier) -> None:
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
        self._check_dim(vector)
        for tier, rows in self._state.tiers.items():
            if tier in asg.tiers:
                rows[rec.record_id] = _Row(
                    record=rec,
                    band=asg.band if tier == 0 else None,
                    text=text,
                    vector=tuple(vector),
                    rules_fired=asg.rules_fired,
                    as_of=asg.as_of,
                )
            else:
                rows.pop(rec.record_id, None)

    async def delete_composition(self, versioned_object_id: str) -> int:
        gone: set[str] = set()
        for rows in self._state.tiers.values():
            for record_id, row in list(rows.items()):
                if row.record.provenance.composition_uid.split("::")[0] == versioned_object_id:
                    del rows[record_id]
                    gone.add(record_id)
        for ehr_id, edges in self._state.edges.items():
            self._state.edges[ehr_id] = [
                e for e in edges if e.src_record_id not in gone and e.dst_record_id not in gone
            ]
        return len(gone)

    async def replace_edges(self, ehr_id: UUID, edges: Iterable[Edge]) -> None:
        self._state.edges[ehr_id] = list(edges)

    async def search(self, tier: Tier, q: TierQuery) -> list[Hit]:
        self._check_scope(tier)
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
        sources = set(record_ids)
        targets = self._state.tiers[to_tier]
        found = [
            EdgeHit(edge=e, hit=targets[e.dst_record_id].hit(to_tier))
            for edges in self._state.edges.values()
            for e in edges
            if e.src_record_id in sources
            and e.dst_record_id in targets
            and (edge_types is None or e.edge_type in edge_types)
        ]
        found.sort(key=lambda n: (n.edge.src_record_id, n.edge.dst_record_id, n.edge.edge_type))
        return found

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
            json.dumps([str(ehr_id), e.model_dump(mode="json")], sort_keys=True)
            for ehr_id, ehr_edges in self._state.edges.items()
            for e in ehr_edges
        )
        return hashlib.sha256(json.dumps([self._state.dim, rows, edges]).encode()).hexdigest()
