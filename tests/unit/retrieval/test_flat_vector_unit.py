"""Unit tests for the flat vector mode (issue 35; ADR-0022, ADR-0013, ADR-0017).

Criterion 1: the result equals the top ``k_per_tier`` of the per-tier
searches merged by distance; Tier 2 is searched in its own tables, through a
store of its own, never through a shared one.
Criterion 2: without the Tier 2 scope no Tier 2 item is returned, nothing is
read from Tier 2, and ``withheld_tiers`` says so.
Criterion 3: every item carries its provenance.

The retriever runs here over the in-memory reference store
(``support.memory_index_store``) through ``support.vector_corpus``; the same
retriever runs over PostgreSQL in ``tests/integration/test_flat_vector.py``.
Both pass the whole conformance suite of ``support.retriever_suite``.
"""

from __future__ import annotations

import itertools
from dataclasses import replace

import pytest

from ehr_strata.contracts import (
    EhrAccessError,
    IndexNotReadyError,
    RetrievalRequest,
    Retriever,
    Scope,
    Tier,
    TierAccessError,
    TierQuery,
    plan_tiers,
)
from ehr_strata.embed import HashingEmbedder
from ehr_strata.retrieval.flat_vector import EmbedderMismatchError, FlatVectorRetriever
from support.fake_retriever import (
    EHR_A,
    EHR_B,
    EHR_C,
    standard_corpus,
    standard_filtered_request,
    standard_request,
)
from support.index_examples import make_record
from support.memory_index_store import MemoryIndexStore
from support.retriever_suite import RetrievalCorpus, RetrieverCase, RetrieverSuite, with_changes
from support.vector_corpus import (
    MemoryIndexReader,
    corpus_for,
    extended_corpus,
    memory_readers,
    meta_for,
    past_allowed,
    upsert_corpus,
)

pytestmark = pytest.mark.anyio

EMBEDDER = HashingEmbedder(dim=64)
ALL: frozenset[Tier] = frozenset({0, 1, 2})
EVERY_EHR = frozenset({EHR_A, EHR_B, EHR_C})


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def build(corpus: RetrievalCorpus) -> FlatVectorRetriever:
    """The flat vector retriever over ``corpus`` loaded into the in-memory store."""
    reader, reader_t2 = await memory_readers(corpus, EMBEDDER)
    return FlatVectorRetriever(reader, EMBEDDER, tier2_reader=reader_t2)


class TestFlatVectorRetrieverInMemory(RetrieverSuite):
    """The whole conformance suite, over the in-memory reference store."""

    @pytest.fixture
    def case(self) -> RetrieverCase:
        return RetrieverCase(
            build=build,
            corpus=corpus_for(standard_corpus(), EMBEDDER),
            request=standard_request("flat_vector"),
            filtered=standard_filtered_request("flat_vector"),
        )


# --- criterion 1: the per-tier searches merged by distance -----------------------------------


async def reference(
    corpus: RetrievalCorpus, req: RetrievalRequest, scope: Scope
) -> dict[Tier, list[tuple[str, float]]]:
    """Per-tier nearest neighbours, written out from the corpus, not from the retriever.

    Each searched tier, ascending: the records of the requested EHR in that
    tier that match the filters, by cosine distance then record ID, without
    the ones already listed under a lower tier and, when Tier 0 is in the
    scope, without the ``past`` band of Tier 0 unless the request has a filter
    or primacy (ADR-0013, the fake's ``is_entry_candidate``); the first
    ``k_per_tier`` of them, scored by negative distance.
    """
    store = MemoryIndexStore(EMBEDDER.dim)
    await upsert_corpus(store, corpus, EMBEDDER)
    (vector,) = EMBEDDER.embed([req.question])
    listed: set[str] = set()
    expected: dict[Tier, list[tuple[str, float]]] = {0: [], 1: [], 2: []}
    for tier in plan_tiers(req, scope).searched:
        q = TierQuery(ehr_id=req.ehr_id, vector=tuple(vector), filters=req.filters, k=10_000)
        kept = []
        for hit in await store.search(tier, q):
            assignment = corpus.assignments[hit.record_id]
            past = (
                0 in scope.tiers
                and 0 in assignment.tiers
                and assignment.band == "past"
                and not past_allowed(req)
            )
            if hit.record_id not in listed and not past:
                assert hit.distance is not None
                kept.append((hit.record_id, -hit.distance))
        expected[tier] = kept[: req.k_per_tier]
        listed |= {key for key, _ in expected[tier]}
    return expected


@pytest.mark.parametrize("corpus_name", ["standard", "extended"])
async def test_result_is_the_per_tier_searches_merged_by_distance(corpus_name: str) -> None:
    corpus = corpus_for(
        standard_corpus() if corpus_name == "standard" else extended_corpus(), EMBEDDER
    )
    retriever = await build(corpus)
    requests = [
        standard_request("flat_vector"),
        standard_filtered_request("flat_vector"),
        with_changes(standard_request("flat_vector"), time={"primacy": 1.0}),
    ]
    scopes = [
        frozenset(tiers) for size in range(4) for tiers in itertools.combinations((0, 1, 2), size)
    ]
    for base, tiers, max_tier, k in itertools.product(requests, scopes, (0, 1, 2), (1, 2, 3, 10)):
        req = with_changes(base, max_tier=max_tier, k_per_tier=k)
        scope = Scope(tiers=tiers, ehr_ids=EVERY_EHR)
        ctx = await retriever.retrieve(req, scope)
        got = {t: [(i.record_id, i.score) for i in ctx.in_tier(t)] for t in (0, 1, 2)}
        assert got == await reference(corpus, req, scope), (sorted(tiers), max_tier, k)
        merged = sorted((-score, key) for lst in got.values() for key, score in lst)
        assert [key for _, key in merged] == [i.record_id for i in ctx.ranked()]


async def test_a_record_listed_under_a_lower_tier_does_not_take_the_budget_of_a_higher() -> None:
    corpus = corpus_for(extended_corpus(), EMBEDDER)
    retriever = await build(corpus)
    current = make_record(17).record_id
    for k in (1, 2, 3):
        req = with_changes(standard_request("flat_vector"), k_per_tier=k)
        ctx = await retriever.retrieve(req, Scope(tiers=ALL, ehr_ids=EVERY_EHR))
        assert len(ctx.tier1) == k, f"k {k}: tier 1 holds {len(ctx.tier1)} items"
        ids0 = {i.record_id for i in ctx.tier0}
        assert not ids0 & {i.record_id for i in ctx.tier1}
        for item in ctx.ranked():
            if item.record_id == current:
                assert item.tiers == {0, 1}, "a record in Tiers 0 and 1 names both"


async def test_the_past_band_is_an_entry_point_only_with_a_filter_or_primacy() -> None:
    corpus = corpus_for(extended_corpus(), EMBEDDER)
    retriever = await build(corpus)
    past = make_record(16).record_id
    plain = with_changes(standard_request("flat_vector"), k_per_tier=100)
    for tiers in (ALL, frozenset({0, 1}), frozenset({0})):
        ctx = await retriever.retrieve(plain, Scope(tiers=tiers, ehr_ids=EVERY_EHR))
        assert past not in {i.record_id for i in ctx.ranked()}
        assert all(i.band != "past" for i in ctx.ranked())
    # With a filter, or with primacy, as the contract's fake allows: kept, as
    # the Tier 1 record it is found as, naming its Tier 0 band.
    filtered = with_changes(standard_filtered_request("flat_vector"), k_per_tier=100)
    primacy = with_changes(plain, time={"primacy": 1.0})
    for req in (filtered, primacy):
        for tiers in (ALL, frozenset({0, 1})):
            ctx = await retriever.retrieve(req, Scope(tiers=tiers, ehr_ids=EVERY_EHR))
            found = {i.record_id: i for i in ctx.tier1}
            assert past in found, (req.filters, sorted(tiers))
            assert found[past].tiers == {0, 1} and found[past].band == "past"
            for f in req.filters:
                assert f.matches(corpus.record(past))
    # Only Tier 1 in the scope: Tier 0 does not exist for the caller.
    ctx = await retriever.retrieve(plain, Scope(tiers=frozenset({1}), ehr_ids=EVERY_EHR))
    found = {i.record_id: i for i in ctx.tier1}
    assert found[past].tiers == {1} and found[past].band is None


async def test_scores_are_negative_cosine_distances_from_the_question() -> None:
    corpus = corpus_for(standard_corpus(), EMBEDDER)
    retriever = await build(corpus)
    ctx = await retriever.retrieve(
        standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=EVERY_EHR)
    )
    (q,) = EMBEDDER.embed(["chest pain"])
    for item in ctx.ranked():
        (v,) = EMBEDDER.embed([corpus.texts[item.record_id]])
        cosine = sum(a * b for a, b in zip(q, v, strict=True))
        assert item.score == pytest.approx(cosine - 1.0, abs=1e-9)


# --- criterion 1 and 2: Tier 2 only in its own tables, through its own store ----------------


async def spied(
    corpus: RetrievalCorpus,
) -> tuple[FlatVectorRetriever, MemoryIndexReader, MemoryIndexReader]:
    reader, reader_t2 = await memory_readers(corpus, EMBEDDER)
    return FlatVectorRetriever(reader, EMBEDDER, tier2_reader=reader_t2), reader, reader_t2


async def test_tier2_is_searched_only_through_the_tier2_store() -> None:
    retriever, reader, reader_t2 = await spied(corpus_for(extended_corpus(), EMBEDDER))
    ctx = await retriever.retrieve(
        standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=EVERY_EHR)
    )
    assert ctx.tier2, "the example gives no Tier 2 item"
    assert ("search", 2) not in reader.calls
    assert [c for c in reader_t2.calls if c[0] != "meta"] == [("search", 2)]
    tier2_ids = {i.record_id for i in ctx.tier2}
    assert not tier2_ids & {key for name, key in reader.calls if name == "get_record"}


@pytest.mark.parametrize(
    "tiers", [frozenset(), frozenset({0}), frozenset({1}), frozenset({0, 1})], ids=str
)
async def test_without_the_tier2_scope_tier2_is_withheld_and_never_read(
    tiers: frozenset[Tier],
) -> None:
    retriever, reader, reader_t2 = await spied(corpus_for(extended_corpus(), EMBEDDER))
    for max_tier, base in itertools.product(
        (0, 1, 2), (standard_request("flat_vector"), standard_filtered_request("flat_vector"))
    ):
        req = with_changes(base, max_tier=max_tier)
        ctx = await retriever.retrieve(req, Scope(tiers=tiers, ehr_ids=EVERY_EHR))
        assert ctx.withheld_tiers == tuple(t for t in (0, 1, 2) if t not in tiers)
        assert 2 in ctx.withheld_tiers and not ctx.tier2
        assert all(2 not in i.tiers for i in ctx.ranked())
    assert reader_t2.calls == [], "the Tier 2 store was used without the Tier 2 scope"
    assert ("search", 2) not in reader.calls


async def test_a_retriever_without_a_tier2_store_serves_callers_without_the_scope() -> None:
    reader, _ = await memory_readers(corpus_for(standard_corpus(), EMBEDDER), EMBEDDER)
    retriever = FlatVectorRetriever(reader, EMBEDDER)
    ctx = await retriever.retrieve(
        standard_request("flat_vector"), Scope(tiers=frozenset({0, 1}), ehr_ids=EVERY_EHR)
    )
    assert ctx.withheld_tiers == (2,) and ctx.tier0 and ctx.tier1
    with pytest.raises(TierAccessError):
        await retriever.retrieve(
            standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=EVERY_EHR)
        )
    # Not requested is not searched: no Tier 2 store is needed for it.
    ctx = await retriever.retrieve(
        with_changes(standard_request("flat_vector"), ablations={"no_tier2"}),
        Scope(tiers=ALL, ehr_ids=EVERY_EHR),
    )
    assert ctx.not_requested_tiers == (2,) and ctx.ablations == {"no_tier2"}


async def test_the_stores_must_have_the_scopes_their_roles_say() -> None:
    reader, reader_t2 = await memory_readers(corpus_for(standard_corpus(), EMBEDDER), EMBEDDER)
    with pytest.raises(ValueError, match="Tier 2"):
        FlatVectorRetriever(reader_t2, EMBEDDER)
    with pytest.raises(ValueError, match="Tier 2"):
        FlatVectorRetriever(reader, EMBEDDER, tier2_reader=reader)


async def test_records_are_looked_up_only_in_tiers_of_the_scope() -> None:
    retriever, reader, _ = await spied(corpus_for(extended_corpus(), EMBEDDER))
    for tiers in (frozenset({0}), frozenset({1}), frozenset({0, 2}), frozenset({1, 2})):
        await retriever.retrieve(
            standard_request("flat_vector"), Scope(tiers=tiers, ehr_ids=EVERY_EHR)
        )
    assert not [c for c in reader.calls if c[0] == "get_record"], (
        "a record was looked up in a tier outside the scope"
    )


async def test_only_the_requested_ehr_is_searched() -> None:
    corpus = corpus_for(standard_corpus(), EMBEDDER)
    store = MemoryIndexStore(EMBEDDER.dim)
    await upsert_corpus(store, corpus, EMBEDDER)
    asked: list[object] = []

    class Spy(MemoryIndexReader):
        async def search(self, tier: Tier, q: TierQuery):  # type: ignore[no-untyped-def]
            asked.append(q.ehr_id)
            return await super().search(tier, q)

    meta = meta_for(corpus, EMBEDDER)
    retriever = FlatVectorRetriever(
        Spy(store, meta, tier2=False), EMBEDDER, tier2_reader=Spy(store, meta, tier2=True)
    )
    await retriever.retrieve(standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=EVERY_EHR))
    assert asked and set(asked) == {EHR_A}


# --- criterion 3 and the rest of the contract ------------------------------------------------


async def test_every_item_carries_the_provenance_of_its_record() -> None:
    corpus = corpus_for(extended_corpus(), EMBEDDER)
    retriever = await build(corpus)
    for req in (standard_request("flat_vector"), standard_filtered_request("flat_vector")):
        ctx = await retriever.retrieve(req, Scope(tiers=ALL, ehr_ids=EVERY_EHR))
        assert ctx.ranked()
        for item in ctx.ranked():
            record = corpus.record(item.record_id)
            assert item.provenance == record.provenance
            assert item.provenance.composition_uid and item.provenance.entry_path
            assert item.quantities == record.quantities
            assert item.is_entry


async def test_an_embedder_other_than_the_index_model_is_refused() -> None:
    corpus = corpus_for(standard_corpus(), EMBEDDER)
    reader, reader_t2 = await memory_readers(corpus, EMBEDDER)
    scope = Scope(tiers=ALL, ehr_ids=EVERY_EHR)
    for other in (HashingEmbedder(dim=32), _Renamed(EMBEDDER)):
        retriever = FlatVectorRetriever(reader, other, tier2_reader=reader_t2)
        with pytest.raises(EmbedderMismatchError, match="embedd"):
            await retriever.retrieve(standard_request("flat_vector"), scope)


async def test_the_reader_index_model_is_checked_without_tier2_in_the_scope() -> None:
    corpus = corpus_for(standard_corpus(), EMBEDDER)
    reader, reader_t2 = await memory_readers(corpus, EMBEDDER)
    renamed = _Renamed(EMBEDDER)
    assert renamed.dim == EMBEDDER.dim
    retriever = FlatVectorRetriever(reader, renamed, tier2_reader=reader_t2)
    with pytest.raises(EmbedderMismatchError):
        await retriever.retrieve(
            standard_request("flat_vector"), Scope(tiers=frozenset({0, 1}), ehr_ids=EVERY_EHR)
        )
    assert [c for c in reader.calls if c[0] != "meta"] == []
    assert reader_t2.calls == []


async def test_a_tier2_store_of_another_index_is_refused() -> None:
    corpus = corpus_for(standard_corpus(), EMBEDDER)
    reader, _ = await memory_readers(corpus, EMBEDDER)
    other = HashingEmbedder(dim=32)
    _, foreign = await memory_readers(corpus_for(standard_corpus(), other), other)
    retriever = FlatVectorRetriever(reader, EMBEDDER, tier2_reader=foreign)
    with pytest.raises(EmbedderMismatchError):
        await retriever.retrieve(
            standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=EVERY_EHR)
        )
    searched = [c for c in reader.calls + foreign.calls if c[0] != "meta"]
    assert searched == [], "a tier was searched before the stores were checked"


class _Renamed:
    """The hashing embedder under another model ID."""

    def __init__(self, inner: HashingEmbedder) -> None:
        self.dim = inner.dim
        self.model_id = inner.model_id + "-other"
        self._inner = inner

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._inner.embed(texts)


async def test_an_index_never_ingested_is_refused_before_anything_is_searched() -> None:
    corpus = corpus_for(standard_corpus(), EMBEDDER).never_ingested()
    retriever, reader, reader_t2 = await spied(corpus)
    with pytest.raises(IndexNotReadyError):
        await retriever.retrieve(
            standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=EVERY_EHR)
        )
    assert not [c for c in reader.calls + reader_t2.calls if c[0] != "meta"]


async def test_the_result_names_the_index_version_from_the_meta() -> None:
    corpus = corpus_for(standard_corpus(), EMBEDDER)
    retriever = await build(corpus)
    ctx = await retriever.retrieve(
        standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=EVERY_EHR)
    )
    assert ctx.index_version == corpus.version()
    assert ctx.index_version.embedding_model_id == EMBEDDER.model_id
    assert ctx.as_of == corpus.version().as_of


async def test_access_and_mode_are_checked_before_anything_is_read() -> None:
    retriever, reader, reader_t2 = await spied(corpus_for(standard_corpus(), EMBEDDER))
    with pytest.raises(EhrAccessError):
        await retriever.retrieve(
            standard_request("flat_vector"), Scope(tiers=ALL, ehr_ids=frozenset({EHR_B}))
        )
    with pytest.raises(ValueError, match="mode"):
        await retriever.retrieve(standard_request("tiered"), Scope(tiers=ALL, ehr_ids=EVERY_EHR))
    assert reader.calls == [] and reader_t2.calls == []


async def test_it_is_a_retriever_of_the_flat_vector_mode() -> None:
    retriever = await build(corpus_for(standard_corpus(), EMBEDDER))
    assert isinstance(retriever, Retriever)
    assert retriever.mode == "flat_vector"


def test_the_corpus_helper_names_the_embedder() -> None:
    corpus = corpus_for(standard_corpus(), EMBEDDER)
    assert corpus.version().embedding_model_id == EMBEDDER.model_id
    assert replace(corpus, index_version=None).never_ingested().index_version is None
