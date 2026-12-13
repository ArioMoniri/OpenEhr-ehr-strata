"""Loading a ``RetrievalCorpus`` into an index store, for the retrievers that read the index.

The conformance suite (``support.retriever_suite``) builds the retriever under
test over a corpus. A retriever over the index gets its data the way the
system does: every record is embedded and upserted through the store's own
write path, the edges are written with ``replace_edges``, and the ingestion
state goes into the index's meta. This module holds those steps once, for the
in-memory reference store of the unit tests and the PostgreSQL store of the
integration tests alike.

:class:`MemoryIndexReader` adds to ``MemoryIndexStore`` the three members of
``PostgresIndexStore`` beyond the contract that a retriever reads
(``tier2_scope``, ``meta`` and ``get_record``), so that a retriever can run
over the in-memory reference without a database.

Nothing here is patient data: the corpus is the synthetic standard corpus of
``support.fake_retriever`` and the texts are placeholder phrases.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from ehr_strata.contracts import (
    Edge,
    Embedder,
    Hit,
    IndexStore,
    IndexVersion,
    RetrievalRequest,
    Tier,
    TierQuery,
)
from ehr_strata.index.migrations import IndexMeta, embedding_type
from ehr_strata.index.store import StoredRecord
from support.fake_retriever import TROPONIN, standard_corpus
from support.index_examples import make_assignment, make_record, quantity
from support.memory_index_store import MemoryIndexStore
from support.retriever_suite import RetrievalCorpus

DEFAULT_FTS_CONFIG = "simple"
"""Text search configuration of an index built for a corpus that names none."""


def extended_corpus() -> RetrievalCorpus:
    """The standard corpus and two records of EHR A in Tiers 0 and 1.

    Record 16 is of the ``past`` band of Tier 0 and in Tier 1, with a
    troponin of 60 ng/L, so the standard filtered request (troponin above
    40 ng/L) matches it; record 17 is current. Both match "chest pain" by
    their words, so the per-tier budget and the band rule have something to
    decide about.
    """
    base = standard_corpus()
    troponin = quantity(60.0, "ng/L", name="Troponin", code=TROPONIN)
    past = make_record(16, quantities=[troponin])
    current = make_record(17)
    return RetrievalCorpus(
        records=(*base.records, past, current),
        assignments={
            **base.assignments,
            past.record_id: make_assignment(past, {0, 1}, band="past"),
            current.record_id: make_assignment(current, {0, 1}),
        },
        texts={
            **base.texts,
            past.record_id: "chest pain recurring, earlier episode",
            current.record_id: "chest pain follow-up visit",
        },
        edges=base.edges,
        index_version=base.index_version,
    )


def past_allowed(req: RetrievalRequest) -> bool:
    """Whether a ``past`` record of Tier 0 may be an entry item: the fake's rule, ADR-0013.

    The same condition as ``FakeTieredRetriever.past_allowed``, which
    ``is_entry_candidate`` reads: a filter, or a primacy weight above zero
    without the ``no_time`` ablation.
    """
    primacy = req.time.primacy > 0 and "no_time" not in req.ablations
    return bool(req.filters) or primacy


def corpus_for(corpus: RetrievalCorpus, embedder: Embedder) -> RetrievalCorpus:
    """Return ``corpus`` with an index version that names ``embedder``'s model.

    The standard corpus names a placeholder model; a retriever that embeds
    the question must be given the model the index was built with, so the
    corpus says which one it is. Nothing else changes.
    """
    version = corpus.index_version
    if version is None:
        return corpus
    named = IndexVersion.model_validate(
        version.model_dump() | {"embedding_model_id": embedder.model_id}
    )
    return replace(corpus, index_version=named)


def meta_for(corpus: RetrievalCorpus, embedder: Embedder) -> IndexMeta:
    """Return the ``public.meta`` row an index built from ``corpus`` with ``embedder`` holds.

    An index never ingested (``index_version`` of ``None``) has its model and
    configuration but no rules version, ``as_of`` or watermark.
    """
    version = corpus.index_version
    return IndexMeta(
        embedding_model_id=embedder.model_id,
        embedding_dim=embedder.dim,
        embedding_type=embedding_type(embedder.dim),
        fts_config=DEFAULT_FTS_CONFIG
        if version is None
        else version.fts_config or DEFAULT_FTS_CONFIG,
        rules_version=None if version is None else version.rules_version,
        as_of=None if version is None else version.as_of,
        ingestion_watermark=None if version is None else version.ingestion_watermark,
    )


def _edges_by_ehr(corpus: RetrievalCorpus) -> dict[object, list[Edge]]:
    """Group the edges by the EHR of their source record, the way ingestion writes them."""
    grouped: dict[object, list[Edge]] = {}
    for edge in corpus.edges:
        ehr_id = corpus.record(edge.src_record_id).provenance.ehr_id
        grouped.setdefault(ehr_id, []).append(edge)
    return grouped


async def upsert_corpus(store: IndexStore, corpus: RetrievalCorpus, embedder: Embedder) -> None:
    """Embed every record's text and write the corpus through the store's own write path."""
    for record in corpus.records:
        text = corpus.texts[record.record_id]
        (vector,) = embedder.embed([text])
        await store.upsert(record, corpus.assignments[record.record_id], text, vector)
    for ehr_id, edges in sorted(_edges_by_ehr(corpus).items(), key=lambda item: str(item[0])):
        await store.replace_edges(ehr_id, edges)  # type: ignore[arg-type]


class MemoryIndexReader:
    """A view of a ``MemoryIndexStore`` with the reading members of ``PostgresIndexStore``.

    ``get_record`` looks in the tiers the view may read, as the PostgreSQL
    store does: a view without the Tier 2 scope never looks in Tier 2. Every
    call is recorded in ``calls`` as ``(method, tier or record ID)``, so a
    test can see what was read.
    """

    def __init__(self, store: MemoryIndexStore, meta: IndexMeta, *, tier2: bool) -> None:
        """Wrap ``store`` (a view with or without the Tier 2 scope) and its ``meta``."""
        self._store = store if tier2 else store.without_tier2()
        self._full = store
        self._meta = meta
        self._tier2 = tier2
        self.calls: list[tuple[str, object]] = []

    @property
    def tier2_scope(self) -> bool:
        """Whether this view may read Tier 2."""
        return self._tier2

    async def meta(self) -> IndexMeta:
        """Return the index's meta row."""
        self.calls.append(("meta", None))
        return self._meta

    async def search(self, tier: Tier, q: TierQuery) -> list[Hit]:
        """Search one tier, as ``IndexStore.search``."""
        self.calls.append(("search", tier))
        return await self._store.search(tier, q)

    async def get_record(self, record_id: str) -> StoredRecord | None:
        """Return the record in the tiers this view may read, or ``None``."""
        self.calls.append(("get_record", record_id))
        tiers: Iterable[Tier] = (0, 1, 2) if self._tier2 else (0, 1)
        state = self._full._state
        hits: dict[Tier, Hit] = {}
        found = None
        for tier in tiers:
            row = state.tiers[tier].get(record_id)
            if row is not None:
                found = row
                hits[tier] = row.hit(tier)
        if found is None:
            return None
        return StoredRecord(record=found.record, text=found.text, vector=found.vector, hits=hits)


async def memory_readers(
    corpus: RetrievalCorpus, embedder: Embedder
) -> tuple[MemoryIndexReader, MemoryIndexReader]:
    """Load ``corpus`` into a fresh in-memory index; return a reader without and one with Tier 2."""
    store = MemoryIndexStore(embedder.dim)
    await upsert_corpus(store, corpus, embedder)
    meta = meta_for(corpus, embedder)
    return MemoryIndexReader(store, meta, tier2=False), MemoryIndexReader(store, meta, tier2=True)


__all__ = [
    "DEFAULT_FTS_CONFIG",
    "MemoryIndexReader",
    "corpus_for",
    "extended_corpus",
    "memory_readers",
    "meta_for",
    "past_allowed",
    "upsert_corpus",
]
