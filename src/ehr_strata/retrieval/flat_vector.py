"""The flat vector mode: one nearest-neighbour search over what the caller may see (issue 35).

The baseline of the evaluation for semantic search without tiers doing any
work (SPEC section 1, ADR-0022). The question is embedded once, with the
embedder the index was built with, and every searched tier is searched with
that vector, each in its own tables; the result is those searches merged by
distance. No edge is followed and time is not weighted: the order is the
distance and nothing else.

What it does, for a request ``req`` and a scope ``scope``:

1. The mode, then the scope (``plan_tiers``: ``EhrAccessError`` for an EHR
   outside it) are checked before anything is read.
2. ``public.meta`` is read. An index never ingested (no rules version,
   ``as_of`` or watermark) is refused with ``IndexNotReadyError``; an
   embedder whose ``model_id`` or ``dim`` is not the index's is refused with
   :class:`EmbedderMismatchError`, because a question embedded by another
   model is compared with vectors it has nothing in common with. The
   result's ``index_version`` is the meta's.
3. Each searched tier, in ascending order, is searched with the question's
   vector and the request's filters (``filters.filtered_query``) for the
   requested EHR only, through ``IndexStore.search``. Tiers 0 and 1 are
   searched through a store without the Tier 2 scope, Tier 2 only through a
   store of its own that has it, and only when the caller's scope has it
   too. So Tier 2 stays in its own tables (never copied into a shared index;
   ``index.merge_tier2`` is not implemented, SPEC section 8) and a caller
   without the scope causes no read of Tier 2 at all; the database refuses
   one in any case (ADR-0017).
4. A tier's list holds its ``k_per_tier`` nearest records, after leaving
   out the records already listed under a lower tier (an item appears once
   in a result, and a record of Tiers 0 and 1 found in Tier 0 does not take
   the budget of Tier 1) and, unless the request has a filter or a primacy
   weight above zero, the records of the ``past`` band of Tier 0 (ADR-0013;
   the condition is that of the contract's reference fake). Tier 0's own
   search never sees the past band (``TierQuery`` refuses ``include_past``
   with a vector); a record of Tier 1 that is ``past`` in Tier 0 is left
   out of Tier 1 under that condition whenever Tier 0 is in the scope. The
   store is asked for more until the list is full or the tier has no more.
5. Each item is the stored record as the store returns it, with
   provenance, text, codes, quantities (structured, project rule 5), entry
   time and rule trace; its ``tiers`` are its tiers within the scope. A
   record found in Tier 0 or 1 is looked up in the other of the two only
   when both are in the scope, through the store without the Tier 2 scope.
   Its score is the negative cosine distance, exactly: the ranking of the
   result (``LayeredContext.ranked``) is then the merge of the per-tier
   searches by distance, ties broken by record ID as the store breaks them.

The time weighting of the request is not read: the flat baselines have fixed
orders of their own (ADR-0022), and a flat request that names ``no_time`` or
``no_links`` is refused by ``RetrievalRequest`` itself. ``no_tier2`` leaves
Tier 2 unsearched, through ``plan_tiers``. The result's ``ablations`` are the
request's. The score is a ranking signal and nothing else (project rule 4).
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from ehr_strata.contracts import (
    ContextItem,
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
    plan_tiers,
)
from ehr_strata.retrieval.filters import filtered_query

if TYPE_CHECKING:
    from ehr_strata.index.migrations import IndexMeta
    from ehr_strata.index.store import StoredRecord

__all__ = ["EmbedderMismatchError", "FlatVectorRetriever", "IndexReader"]


class EmbedderMismatchError(RuntimeError):
    """The configured embedder is not the one the index was built with.

    The index records its embedding model and dimension (``public.meta``,
    ADR-0003); a question embedded with another model or dimension cannot be
    compared with the stored vectors. A configuration error, not a bad
    request, so not a ``ValueError``.
    """


class IndexReader(Protocol):
    """What the flat vector mode reads from an index store.

    ``PostgresIndexStore`` has all four; ``search`` is the ``IndexStore``
    contract's, the others are the store's own reading members (ADR-0017,
    amendment).
    """

    @property
    def tier2_scope(self) -> bool:
        """Whether the store's credentials may read Tier 2."""
        ...

    async def search(self, tier: Tier, q: TierQuery) -> list[Hit]:
        """Return at most ``q.k`` records of one tier, as ``IndexStore.search``."""
        ...

    async def get_record(self, record_id: str) -> StoredRecord | None:
        """Return the record in every tier the store may read, or ``None``."""
        ...

    async def meta(self) -> IndexMeta:
        """Return ``public.meta`` as it is now."""
        ...


class FlatVectorRetriever:
    """The ``flat_vector`` mode over the index; implements ``Retriever``.

    ``reader`` is a store without the Tier 2 scope (a member of
    ``strata_reader``); it searches Tiers 0 and 1 and looks records up.
    ``tier2_reader`` is a store with it (``strata_reader_t2``) and is used
    for nothing but searching Tier 2, for callers whose scope has Tier 2.
    Without one, such a caller's request raises ``TierAccessError`` rather
    than come back without Tier 2. ``embedder`` embeds the question; it must
    be the model the index was built with.
    """

    mode: RetrievalMode = "flat_vector"

    def __init__(
        self,
        reader: IndexReader,
        embedder: Embedder,
        *,
        tier2_reader: IndexReader | None = None,
    ) -> None:
        """Serve the index that ``reader`` (and ``tier2_reader``) read.

        Raises:
            ValueError: if ``reader`` has the Tier 2 scope, or
                ``tier2_reader`` has not: each store is used for the tiers
                its credentials are meant for, and the database enforces it.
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

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        """Return the per-tier nearest neighbours of the question, as far as ``scope`` allows.

        Raises:
            ValueError: if ``req.mode`` is not ``flat_vector``.
            EhrAccessError: if ``req.ehr_id`` is not in ``scope.ehr_ids``.
            IndexNotReadyError: if the index was never ingested.
            EmbedderMismatchError: if the embedder is not the index's.
            TierAccessError: if Tier 2 is to be searched and there is no
                store with the Tier 2 scope.
            FilterValueError: if a filter compares a value no record can hold.
        """
        if req.mode != self.mode:
            raise ValueError(f"this retriever implements mode {self.mode!r}, not {req.mode!r}")
        plan = plan_tiers(req, scope)
        meta = await self._reader.meta()
        version = _index_version(meta)
        self._check_embedder(meta)
        lists: dict[Tier, tuple[ContextItem, ...]] = {0: (), 1: (), 2: ()}
        if plan.searched:
            stores = {tier: await self._store_for(tier) for tier in plan.searched}
            (vector,) = self._embedder.embed([req.question])
            search = _Search(self._reader, req, scope, vector)
            listed: set[str] = set()
            for tier in plan.searched:
                items = await search.tier(tier, stores[tier], listed)
                lists[tier] = tuple(sorted(items, key=lambda i: (-i.score, i.record_id)))
                listed |= {item.record_id for item in items}
        return LayeredContext(
            ehr_id=req.ehr_id,
            mode=req.mode,
            as_of=req.as_of or version.as_of,
            tier0=lists[0],
            tier1=lists[1],
            tier2=lists[2],
            searched_tiers=plan.searched,
            withheld_tiers=plan.withheld,
            not_requested_tiers=plan.not_requested,
            ablations=req.ablations,
            index_version=version,
        )

    def _check_embedder(self, meta: IndexMeta) -> None:
        built = (meta.embedding_model_id, meta.embedding_dim)
        configured = (self._embedder.model_id, self._embedder.dim)
        if built != configured:
            raise EmbedderMismatchError(
                f"the index was embedded with {built[0]!r} in {built[1]} dimensions; "
                f"the configured embedder is {configured[0]!r} in {configured[1]}"
            )

    async def _store_for(self, tier: Tier) -> IndexReader:
        """Return the store that searches ``tier``; Tier 2 only through its own."""
        if tier != 2:
            return self._reader
        if self._tier2_reader is None:
            raise TierAccessError(
                "the caller's scope has Tier 2, but this retriever has no store that may read it"
            )
        self._check_embedder(await self._tier2_reader.meta())
        return self._tier2_reader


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


def past_allowed(req: RetrievalRequest) -> bool:
    """Whether a record of the ``past`` band of Tier 0 may be an entry item of ``req``.

    ADR-0013 and ADR-0022: only with a filter, or with a primacy weight above
    zero (and without the ``no_time`` ablation, which a flat request cannot
    carry). The same condition as the contract's reference fake.
    """
    primacy = req.time.primacy > 0 and "no_time" not in req.ablations
    return bool(req.filters) or primacy


class _Search:
    """The searches of one retrieval: one tier at a time, with the lookups they need."""

    def __init__(
        self, reader: IndexReader, req: RetrievalRequest, scope: Scope, vector: Sequence[float]
    ) -> None:
        self._reader = reader
        self._req = req
        self._scope = scope
        self._vector = tuple(vector)
        self._past_allowed = past_allowed(req)
        self._looked_up: dict[str, StoredRecord | None] = {}

    async def tier(self, tier: Tier, store: IndexReader, listed: set[str]) -> list[ContextItem]:
        """Return the ``k_per_tier`` nearest records of ``tier`` that may be listed there.

        ``store`` searches the tier. A record in ``listed`` (listed under a
        lower tier) is passed over and so, through :meth:`_item`, is one of
        the past band of Tier 0; the store is asked for twice as many hits
        until the list is full or the tier has no more.
        """
        want = self._req.k_per_tier
        fetch = want + len(listed)
        while True:
            q = filtered_query(self._req.ehr_id, self._req.filters, k=fetch, vector=self._vector)
            hits = await store.search(tier, q)
            await self._look_up_page(tier, [h.record_id for h in hits if h.record_id not in listed])
            items: list[ContextItem] = []
            for hit in hits:
                if hit.record_id in listed:
                    continue
                item = await self._item(tier, hit)
                if item is not None:
                    items.append(item)
                    if len(items) == want:
                        return items
            if len(hits) < fetch:
                return items
            fetch *= 2

    async def _item(self, tier: Tier, hit: Hit) -> ContextItem | None:
        """Return ``hit`` as an item, or ``None`` if it is past in Tier 0 and may not enter."""
        if hit.distance is None:  # pragma: no cover - a vector query always has one
            raise RuntimeError("the store returned a vector hit without a distance")
        tiers: set[Tier] = {tier}
        band = hit.band
        other: Tier | None = 1 if tier == 0 else 0 if tier == 1 else None
        if other is not None and other in self._scope.tiers:
            stored = self._lookup(hit.record_id)
            if stored is not None and other in stored.hits:
                tiers.add(other)
                if other == 0:
                    band = stored.hits[0].band
        if 0 in tiers and band == "past" and not self._past_allowed:
            return None
        return ContextItem(
            record_id=hit.record_id,
            tiers=frozenset(tiers),
            band=band if 0 in tiers else None,
            text=hit.text,
            codes=hit.codes,
            quantities=hit.quantities,
            entry_time=hit.entry_time,
            score=-hit.distance,
            reached_by=(),
            rules_fired=hit.rules_fired,
            provenance=hit.provenance,
        )

    async def _look_up_page(self, tier: Tier, record_ids: Sequence[str]) -> None:
        """Look up, concurrently, the records of one page that :meth:`_item` will need.

        Only when the other of Tiers 0 and 1 is in the scope, as in
        :meth:`_item`, and only records not looked up yet. Each look-up takes
        a connection of its own from the store's pool; the results go into
        the cache by record ID, so their order of arrival changes nothing.
        """
        other: Tier | None = 1 if tier == 0 else 0 if tier == 1 else None
        if other is None or other not in self._scope.tiers:
            return
        missing = [key for key in dict.fromkeys(record_ids) if key not in self._looked_up]
        found = await asyncio.gather(*(self._reader.get_record(key) for key in missing))
        self._looked_up.update(zip(missing, found, strict=True))

    def _lookup(self, record_id: str) -> StoredRecord | None:
        """Return ``record_id`` as looked up in Tiers 0 and 1 by :meth:`_look_up_page`."""
        return self._looked_up[record_id]
