"""The tiered mode: enter at Tier 0, then follow explicit links down (issue 37, ADR-0022).

The project's own retrieval mode (SPEC sections 5 and 7). A request enters
at Tier 0, band ``current``, by fusing a dense and a lexical search of the
question under the request's structured filters, then follows the stored
edges of the index into Tier 1 and then Tier 2, as far as the caller's scope
allows. Every item is the stored record with its provenance; an item
reached by an edge lists the edges that reached it, with their evidence.

What it does, for a request ``req`` and a scope ``scope``:

1. The mode, then the scope (``plan_tiers``: ``EhrAccessError`` for an EHR
   outside it) are checked before anything is read. ``public.meta`` is read;
   an index never ingested raises ``IndexNotReadyError``, an embedder other
   than the index's raises ``EmbedderMismatchError``. A request that
   searches Tier 2 on a retriever without a store with the Tier 2 scope
   raises ``TierAccessError`` before anything else is read.
2. **Entry.** Only when Tier 0 is searched. Tier 0 is searched twice for
   the requested EHR through ``filters.filtered_query`` and the store
   without the Tier 2 scope: by the question's vector and by its text, each
   for ``entry_depth`` records, a depth fixed by configuration and not by
   the request, so that the candidate set does not depend on
   ``k_per_tier``. Neither search sees the ``past`` band (issue 37:
   "entry candidates come only from Tier 0, band current"; stricter than
   the band rule of ADR-0022). The two lists are fused
   (:mod:`ehr_strata.retrieval.fusion`, reciprocal rank fusion by default)
   into a relevance; every candidate is time weighted within that one set
   (``scoring.time_weighted_scores``); the first ``k_per_tier`` by score,
   then record ID, are the entry items.
3. **Expansion**, unless ``no_links``: Tier 1, then Tier 2, each only if
   searched. A tier's candidates are the records of that tier reached
   through ``IndexStore.neighbours`` (one batched call per hop) from the
   items already listed in lower tiers, then from the candidates of the
   previous hop, for at most ``max_hops`` hops; at most ``fan_out`` edges
   per source record and edge type are followed (heaviest first, then by
   destination), and at most ``max_expanded`` candidates are kept per tier.
   An edge to a record of another EHR is never followed, except a
   ``patient_to_relative`` edge, which is followed only with
   ``follow_relative_edges`` (closed by default) and only into an EHR of
   ``scope.ehr_ids``; nothing is followed from a relative's record. An
   edge into a record already listed is not followed. Tier 1 is read
   through the store without the Tier 2 scope, Tier 2 through its own.
4. **Scores of expanded items.** The relevance of a candidate first found
   at a hop is the largest, over the edges of that hop that reach it, of
   ``source relevance * edge weight * link_decay``, with the weight clipped
   to ``[0, 1]`` (a non-finite weight counts as 0) and the source's
   relevance its own (fused, for an entry item; propagated, for an
   expanded one), before time weighting. One relation counts once
   (ADR-0020): edges are combined by the maximum, never summed. Each
   expanded tier's candidates are then time weighted within that tier's
   own set, as entry candidates are within Tier 0's, so every score in the
   result is ``relevance * time factor`` in the units of the fused entry
   relevance, comparable across the three lists.
5. **Selection.** A tier's items are taken in score order, then record ID,
   up to ``k_per_tier``, each only once an edge from an item already listed
   reaches it; its ``reached_by`` holds every such edge. So every reached
   item leads back to an entry item, and no edge starts at a later item.
6. Each item's ``tiers`` are its tiers within the scope: a record listed
   under Tier 0 or 1 is looked up in the other of the two when both are in
   the scope (one ``get_record`` per listed item, concurrently; see #103),
   and a record of Tier 2 is in Tier 2 only.

Ablations: ``no_links`` stops after step 2; ``no_time`` weights every set
with both time weights zero, so scores are the relevances
(``TimeWeighting`` ADR amendment, point 5); ``no_tier2`` leaves Tier 2
unsearched through ``plan_tiers``. Tier 1 never depends on Tier 2, so
``no_tier2`` changes the Tier 2 list and nothing else. The result echoes the
request's ablations. Every score is a ranking signal and nothing else
(project rule 4); numbers are compared only by the store, through the
filters (project rule 5).
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, get_args
from uuid import UUID

from ehr_strata.contracts import (
    ContextItem,
    Edge,
    EdgeHit,
    EdgeType,
    Embedder,
    Hit,
    IndexNotReadyError,
    IndexVersion,
    LayeredContext,
    RetrievalMode,
    RetrievalRequest,
    Scope,
    Tier,
    TierAccessError,
    TierQuery,
    TimeWeighting,
    plan_tiers,
)
from ehr_strata.retrieval.filters import filtered_query
from ehr_strata.retrieval.flat_vector import EmbedderMismatchError
from ehr_strata.retrieval.fusion import FusionConfig, fuse
from ehr_strata.retrieval.scoring import time_weighted_scores

if TYPE_CHECKING:
    from ehr_strata.index.migrations import IndexMeta
    from ehr_strata.index.store import StoredRecord

__all__ = ["TieredConfig", "TieredReader", "TieredRetriever"]

ALL_EDGE_TYPES: frozenset[EdgeType] = frozenset(get_args(EdgeType))
RELATIVE_EDGE: EdgeType = "patient_to_relative"
NO_TIME = TimeWeighting(recency=0.0, primacy=0.0)


class TieredReader(Protocol):
    """What the tiered mode reads from an index store; ``PostgresIndexStore`` has it all."""

    @property
    def tier2_scope(self) -> bool:
        """Whether the store's credentials may read Tier 2."""
        ...

    async def search(self, tier: Tier, q: TierQuery) -> list[Hit]:
        """Return at most ``q.k`` records of one tier, as ``IndexStore.search``."""
        ...

    async def neighbours(
        self, record_ids: Sequence[str], to_tier: Tier, edge_types: Collection[EdgeType] | None
    ) -> list[EdgeHit]:
        """Follow edges from ``record_ids`` into ``to_tier``, as ``IndexStore.neighbours``."""
        ...

    async def get_record(self, record_id: str) -> StoredRecord | None:
        """Return the record in every tier the store may read, or ``None``."""
        ...

    async def meta(self) -> IndexMeta:
        """Return ``public.meta`` as it is now."""
        ...


def _positive_int(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an int of at least 1, not {value!r}")


@dataclass(frozen=True)
class TieredConfig:
    """The settings of the tiered mode; data, not code.

    ``fusion``: how the two entry searches are fused (RRF by default).
    ``entry_depth``: records taken from each entry search, independent of the
    request, at least ``K_PER_TIER_MAX`` by default so that ``k_per_tier``
    never cuts the candidate set. ``link_decay`` in ``(0, 1]``: the factor
    by which a relevance falls per edge followed. ``max_hops``: hops within
    one tier. ``fan_out``: edges followed per source record and edge type
    and hop. ``max_expanded``: candidates kept per expanded tier.
    ``follow_relative_edges``: whether ``patient_to_relative`` edges are
    followed at all (closed by default, ADR-0012).

    Raises:
        ValueError: for a bound below 1 or a decay outside ``(0, 1]``.
    """

    fusion: FusionConfig = field(default_factory=FusionConfig)
    entry_depth: int = 100
    link_decay: float = 0.5
    max_hops: int = 2
    fan_out: int = 20
    max_expanded: int = 200
    follow_relative_edges: bool = False

    def __post_init__(self) -> None:
        """Refuse settings without meaning."""
        for name in ("entry_depth", "max_hops", "fan_out", "max_expanded"):
            _positive_int(name, getattr(self, name))
        decay = self.link_decay
        if isinstance(decay, bool) or not isinstance(decay, int | float):
            raise ValueError(f"link_decay must be a number, not {decay!r}")
        if not (math.isfinite(decay) and 0.0 < decay <= 1.0):
            raise ValueError(f"link_decay must be in (0, 1], not {decay!r}")
        if not isinstance(self.follow_relative_edges, bool):
            raise ValueError("follow_relative_edges must be a bool")

    @property
    def edge_types(self) -> frozenset[EdgeType]:
        """The edge types the mode follows."""
        if self.follow_relative_edges:
            return ALL_EDGE_TYPES
        return ALL_EDGE_TYPES - {RELATIVE_EDGE}


@dataclass
class _Candidate:
    """A record reached in one tier: its row, its relevance and the edges into it."""

    hit: Hit
    relevance: float
    edges: list[Edge]


@dataclass(frozen=True)
class _Listed:
    """A record listed in the result so far."""

    hit: Hit
    tier: Tier
    relevance: float
    score: float
    reached_by: tuple[Edge, ...]


def _weight(edge: Edge) -> float:
    w = edge.weight
    if not math.isfinite(w):
        return 0.0
    return min(1.0, max(0.0, w))


def _edge_key(edge: Edge) -> tuple[str, str, str, str]:
    evidence = json.dumps(dict(edge.evidence), sort_keys=True)
    return (edge.src_record_id, edge.edge_type, edge.source, evidence)


class TieredRetriever:
    """The ``tiered`` mode over the index; implements ``Retriever``.

    ``reader`` is a store without the Tier 2 scope (``strata_reader``): it
    searches Tier 0, expands into Tier 1 and looks records up.
    ``tier2_reader`` has the scope (``strata_reader_t2``) and is used only
    to expand into Tier 2 for callers whose scope has it. ``embedder``
    embeds the question and must be the index's model.
    """

    mode: RetrievalMode = "tiered"

    def __init__(
        self,
        reader: TieredReader,
        embedder: Embedder,
        *,
        tier2_reader: TieredReader | None = None,
        config: TieredConfig | None = None,
    ) -> None:
        """Serve the index that ``reader`` (and ``tier2_reader``) read.

        Raises:
            ValueError: if ``reader`` has the Tier 2 scope or ``tier2_reader``
                has not.
        """
        if reader.tier2_scope:
            raise ValueError(
                "reader must be a store without the Tier 2 scope; "
                "Tier 2 is read only through tier2_reader"
            )
        if tier2_reader is not None and not tier2_reader.tier2_scope:
            raise ValueError("tier2_reader must be a store with the Tier 2 scope")
        self._reader = reader
        self._tier2_reader = tier2_reader
        self._embedder = embedder
        self._config = config if config is not None else TieredConfig()

    @property
    def config(self) -> TieredConfig:
        """The mode's settings."""
        return self._config

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        """Enter at Tier 0 and follow edges into Tiers 1 and 2, as far as ``scope`` allows.

        Raises:
            ValueError: if ``req.mode`` is not ``tiered``.
            EhrAccessError: if ``req.ehr_id`` is not in ``scope.ehr_ids``.
            IndexNotReadyError: if the index was never ingested.
            EmbedderMismatchError: if the embedder is not the index's.
            TierAccessError: if Tier 2 is searched and there is no store
                with the Tier 2 scope.
            FilterValueError: if a filter compares a value no record can hold.
        """
        if req.mode != self.mode:
            raise ValueError(f"this retriever implements mode {self.mode!r}, not {req.mode!r}")
        plan = plan_tiers(req, scope)
        meta = await self._reader.meta()
        version = _index_version(meta)
        self._check_embedder(meta)
        tier2_store = await self._tier2_store() if 2 in plan.searched else None
        as_of = req.as_of or version.as_of
        weighting = NO_TIME if "no_time" in req.ablations else req.time
        listed: dict[str, _Listed] = {}
        if 0 in plan.searched:
            for item in await self._entries(req, weighting, as_of):
                listed[item.hit.record_id] = item
            if "no_links" not in req.ablations:
                for tier in (1, 2):
                    if tier not in plan.searched:
                        continue
                    store = self._reader if tier == 1 else tier2_store
                    if store is None:  # pragma: no cover - refused above
                        raise TierAccessError("no store may read Tier 2")
                    expanded = await self._expand(req, scope, tier, store, listed, weighting, as_of)
                    for item in expanded:
                        listed[item.hit.record_id] = item
        lists = await self._items(listed, scope)
        return LayeredContext(
            ehr_id=req.ehr_id,
            mode=req.mode,
            as_of=as_of,
            tier0=lists[0],
            tier1=lists[1],
            tier2=lists[2],
            searched_tiers=plan.searched,
            withheld_tiers=plan.withheld,
            not_requested_tiers=plan.not_requested,
            ablations=req.ablations,
            index_version=version,
        )

    # --- steps ---------------------------------------------------------------------------------

    def _check_embedder(self, meta: IndexMeta) -> None:
        built = (meta.embedding_model_id, meta.embedding_dim)
        configured = (self._embedder.model_id, self._embedder.dim)
        if built != configured:
            raise EmbedderMismatchError(
                f"the index was embedded with {built[0]!r} in {built[1]} dimensions; "
                f"the configured embedder is {configured[0]!r} in {configured[1]}"
            )

    async def _tier2_store(self) -> TieredReader:
        if self._tier2_reader is None:
            raise TierAccessError(
                "the caller's scope has Tier 2, but this retriever has no store that may read it"
            )
        self._check_embedder(await self._tier2_reader.meta())
        return self._tier2_reader

    async def _entries(
        self, req: RetrievalRequest, weighting: TimeWeighting, as_of: datetime
    ) -> list[_Listed]:
        """Search Tier 0's current band twice, fuse, time weight, keep ``k_per_tier``."""
        depth = self._config.entry_depth
        (vector,) = self._embedder.embed([req.question])
        dense = await self._reader.search(
            0, filtered_query(req.ehr_id, req.filters, k=depth, vector=vector)
        )
        lexical = await self._reader.search(
            0, filtered_query(req.ehr_id, req.filters, k=depth, text=req.question)
        )
        hits: dict[str, Hit] = {}
        distances: dict[str, float] = {}
        ranks: dict[str, float] = {}
        for hit in dense:
            if hit.distance is None:  # pragma: no cover - a vector query always has one
                raise RuntimeError("the store returned a vector hit without a distance")
            hits[hit.record_id] = hit
            distances[hit.record_id] = hit.distance
        for hit in lexical:
            hits.setdefault(hit.record_id, hit)
            ranks[hit.record_id] = hit.rank if hit.rank is not None else 0.0
        relevance = fuse(distances, ranks, self._config.fusion)
        keys = sorted(hits)
        scores = time_weighted_scores(
            [relevance[key] for key in keys],
            [hits[key].entry_time for key in keys],
            as_of,
            weighting,
        )
        ordered = sorted(zip(keys, scores, strict=True), key=lambda pair: (-pair[1], pair[0]))
        return [
            _Listed(hit=hits[key], tier=0, relevance=relevance[key], score=score, reached_by=())
            for key, score in ordered[: req.k_per_tier]
        ]

    def _may_follow(self, req: RetrievalRequest, scope: Scope, edge_hit: EdgeHit) -> bool:
        """Whether an edge's destination may be shown: the requested EHR, or a relative's."""
        ehr: UUID = edge_hit.hit.provenance.ehr_id
        if ehr == req.ehr_id:
            return True
        return (
            edge_hit.edge.edge_type == RELATIVE_EDGE
            and self._config.follow_relative_edges
            and ehr in scope.ehr_ids
        )

    async def _expand(
        self,
        req: RetrievalRequest,
        scope: Scope,
        tier: Tier,
        store: TieredReader,
        listed: Mapping[str, _Listed],
        weighting: TimeWeighting,
        as_of: datetime,
    ) -> list[_Listed]:
        """Reach the candidates of ``tier`` from the listed items, score and select them."""
        config = self._config
        relevance_of: dict[str, float] = {
            key: item.relevance
            for key, item in listed.items()
            if item.hit.provenance.ehr_id == req.ehr_id
        }
        frontier = dict(relevance_of)
        candidates: dict[str, _Candidate] = {}
        for _ in range(config.max_hops):
            if not frontier:
                break
            found = await store.neighbours(sorted(frontier), tier, config.edge_types)
            by_source_and_type: dict[tuple[str, str], list[EdgeHit]] = {}
            for edge_hit in found:
                edge = edge_hit.edge
                dst = edge.dst_record_id
                if edge.src_record_id not in frontier or dst in listed or dst == edge.src_record_id:
                    continue
                if not self._may_follow(req, scope, edge_hit):
                    continue
                by_source_and_type.setdefault((edge.src_record_id, edge.edge_type), []).append(
                    edge_hit
                )
            reached: dict[str, list[tuple[float, EdgeHit]]] = {}
            for (src, _type), group in sorted(by_source_and_type.items()):
                group.sort(
                    key=lambda h: (-_weight(h.edge), h.edge.dst_record_id, _edge_key(h.edge))
                )
                for edge_hit in group[: config.fan_out]:
                    value = frontier[src] * _weight(edge_hit.edge) * config.link_decay
                    reached.setdefault(edge_hit.edge.dst_record_id, []).append((value, edge_hit))
            new: list[str] = []
            for dst, arrivals in sorted(reached.items()):
                edges = [edge_hit.edge for _, edge_hit in arrivals]
                if dst in candidates:
                    candidates[dst].edges.extend(edges)
                    continue
                candidates[dst] = _Candidate(
                    hit=arrivals[0][1].hit, relevance=max(v for v, _ in arrivals), edges=edges
                )
                new.append(dst)
            if len(candidates) > config.max_expanded:
                keep = sorted(candidates, key=lambda key: (-candidates[key].relevance, key))
                for key in keep[config.max_expanded :]:
                    del candidates[key]
            frontier = {
                key: candidates[key].relevance
                for key in new
                if key in candidates and candidates[key].hit.provenance.ehr_id == req.ehr_id
            }
        return self._select(req, candidates, listed, weighting, as_of, tier)

    def _select(
        self,
        req: RetrievalRequest,
        candidates: Mapping[str, _Candidate],
        listed: Mapping[str, _Listed],
        weighting: TimeWeighting,
        as_of: datetime,
        tier: Tier,
    ) -> list[_Listed]:
        """Time weight one tier's candidates and take them in order, each once reachable."""
        keys = sorted(candidates)
        scores = time_weighted_scores(
            [candidates[key].relevance for key in keys],
            [candidates[key].hit.entry_time for key in keys],
            as_of,
            weighting,
        )
        score_of = dict(zip(keys, scores, strict=True))
        order = sorted(keys, key=lambda key: (-score_of[key], key))
        present = set(listed)
        chosen: list[_Listed] = []
        taken: set[str] = set()
        while len(chosen) < req.k_per_tier:
            for key in order:
                if key in taken:
                    continue
                edges = [e for e in candidates[key].edges if e.src_record_id in present]
                if edges:
                    unique = {_edge_key(e): e for e in edges}
                    chosen.append(
                        _Listed(
                            hit=candidates[key].hit,
                            tier=tier,
                            relevance=candidates[key].relevance,
                            score=score_of[key],
                            reached_by=tuple(unique[k] for k in sorted(unique)),
                        )
                    )
                    taken.add(key)
                    present.add(key)
                    break
            else:
                break
        return chosen

    async def _items(
        self, listed: Mapping[str, _Listed], scope: Scope
    ) -> dict[Tier, tuple[ContextItem, ...]]:
        """Build the items, with their tiers within the scope, per tier in ranking order."""
        both = 0 in scope.tiers and 1 in scope.tiers
        lookup = [key for key, item in listed.items() if both and item.tier in (0, 1)]
        found = await asyncio.gather(*(self._reader.get_record(key) for key in lookup))
        stored = dict(zip(lookup, found, strict=True))
        lists: dict[Tier, list[ContextItem]] = {0: [], 1: [], 2: []}
        for key, item in listed.items():
            tiers: set[Tier] = {item.tier}
            band = item.hit.band
            record = stored.get(key)
            if record is not None:
                other: Tier = 1 if item.tier == 0 else 0
                if other in record.hits:
                    tiers.add(other)
                    if other == 0:
                        band = record.hits[0].band
            hit = item.hit
            lists[item.tier].append(
                ContextItem(
                    record_id=hit.record_id,
                    tiers=frozenset(tiers),
                    band=band if 0 in tiers else None,
                    text=hit.text,
                    codes=hit.codes,
                    quantities=hit.quantities,
                    entry_time=hit.entry_time,
                    score=item.score,
                    reached_by=item.reached_by,
                    rules_fired=hit.rules_fired,
                    provenance=hit.provenance,
                )
            )
        return {
            tier: tuple(sorted(items, key=lambda i: (-i.score, i.record_id)))
            for tier, items in lists.items()
        }


def _index_version(meta: IndexMeta) -> IndexVersion:
    """Return the version the index's meta names; refuse an index never ingested."""
    if meta.rules_version is None or meta.as_of is None or meta.ingestion_watermark is None:
        raise IndexNotReadyError(
            "the index has never been ingested: it has no rules version, as_of or watermark"
        )
    return IndexVersion(
        rules_version=meta.rules_version,
        as_of=meta.as_of,
        embedding_model_id=meta.embedding_model_id,
        fts_config=meta.fts_config,
        ingestion_watermark=meta.ingestion_watermark,
    )
