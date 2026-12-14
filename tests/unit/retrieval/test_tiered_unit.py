"""Unit tests for the tiered mode (issue 37; ADR-0022 and its amendment for #37).

Criterion 1: entry candidates come only from Tier 0, band ``current``.
Criterion 2: items in Tier 1 and Tier 2 are reached through edges and list
them in ``reached_by``.
Criterion 3: each ablation (``no_links``, ``no_time``, ``no_tier2``) changes
exactly the behaviour it names.
Criterion 4: the caller's scope limits results and traversal: without the
Tier 2 scope no Tier 2 edge is followed, nothing is read from Tier 2, and no
edge into an EHR outside the scope is followed.
Criterion 5: fusion is reciprocal rank fusion by default, weighted behind
configuration (the fusion itself: ``test_fusion.py``).

The retriever runs over the in-memory reference store here and passes the
whole conformance suite, with relative edges closed (the default) and open;
the same retriever runs over PostgreSQL in ``tests/integration/test_tiered.py``.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import replace
from typing import Any

import pytest
from ehr_strata.retrieval.fusion import FusionConfig, fuse
from ehr_strata.retrieval.tiered import TieredConfig, TieredRetriever

from ehr_strata.contracts import (
    Edge,
    EdgeHit,
    EdgeType,
    EhrAccessError,
    LayeredContext,
    Retriever,
    Scope,
    Tier,
    TierAccessError,
    TimeWeighting,
)
from ehr_strata.embed import HashingEmbedder
from ehr_strata.retrieval.flat_vector import EmbedderMismatchError
from support.fake_retriever import (
    EHR_A,
    EHR_B,
    EHR_C,
    standard_corpus,
    standard_filtered_request,
    standard_request,
)
from support.memory_index_store import MemoryIndexStore
from support.retriever_suite import RetrievalCorpus, RetrieverCase, RetrieverSuite, with_changes
from support.vector_corpus import (
    MemoryIndexReader,
    corpus_for,
    extended_corpus,
    meta_for,
    upsert_corpus,
)

pytestmark = pytest.mark.anyio

EMBEDDER = HashingEmbedder(dim=64)
ALL: frozenset[Tier] = frozenset({0, 1, 2})
EVERY_EHR = frozenset({EHR_A, EHR_B, EHR_C})
FULL = Scope(tiers=ALL, ehr_ids=EVERY_EHR)
DEFAULT = TieredConfig()
OPEN = TieredConfig(follow_relative_edges=True)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class MemoryTieredReader(MemoryIndexReader):
    """The in-memory reader with ``neighbours``, recorded like the other calls."""

    async def neighbours(
        self,
        record_ids: Sequence[str],
        to_tier: Tier,
        edge_types: Collection[EdgeType] | None,
    ) -> list[EdgeHit]:
        """Follow edges, as ``IndexStore.neighbours``."""
        self.calls.append(("neighbours", to_tier))
        return await self._store.neighbours(record_ids, to_tier, edge_types)


async def readers(corpus: RetrievalCorpus) -> tuple[MemoryTieredReader, MemoryTieredReader]:
    store = MemoryIndexStore(EMBEDDER.dim)
    await upsert_corpus(store, corpus, EMBEDDER)
    meta = meta_for(corpus, EMBEDDER)
    return MemoryTieredReader(store, meta, tier2=False), MemoryTieredReader(store, meta, tier2=True)


async def build(corpus: RetrievalCorpus, config: TieredConfig = DEFAULT) -> TieredRetriever:
    reader, reader_t2 = await readers(corpus)
    return TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2, config=config)


CORPUS = corpus_for(standard_corpus(), EMBEDDER)
EXTENDED = corpus_for(extended_corpus(), EMBEDDER)


class TestTieredRetrieverInMemory(RetrieverSuite):
    """The whole conformance suite, relative edges closed (the default)."""

    @pytest.fixture
    def case(self) -> RetrieverCase:
        return RetrieverCase(
            build=build,
            corpus=CORPUS,
            request=standard_request("tiered"),
            filtered=standard_filtered_request("tiered"),
        )


class TestTieredRetrieverWithRelativeEdgesOpen(RetrieverSuite):
    """The whole conformance suite with ``patient_to_relative`` edges followed."""

    @pytest.fixture
    def case(self) -> RetrieverCase:
        async def build_open(corpus: RetrievalCorpus) -> TieredRetriever:
            return await build(corpus, OPEN)

        return RetrieverCase(
            build=build_open,
            corpus=CORPUS,
            request=standard_request("tiered"),
            filtered=standard_filtered_request("tiered"),
        )


def _numbers(corpus: RetrievalCorpus, items: Any) -> set[str]:
    return {corpus.texts[i.record_id] for i in items}


# --- the Protocol and the configuration ----------------------------------------------------


async def test_is_a_retriever_of_mode_tiered() -> None:
    retriever = await build(CORPUS)
    assert isinstance(retriever, Retriever)
    assert retriever.mode == "tiered"


async def test_readers_must_have_the_scope_their_role_says() -> None:
    reader, reader_t2 = await readers(CORPUS)
    with pytest.raises(ValueError, match="reader"):
        TieredRetriever(reader_t2, EMBEDDER)
    with pytest.raises(ValueError, match="tier2_reader"):
        TieredRetriever(reader, EMBEDDER, tier2_reader=reader)


@pytest.mark.parametrize(
    "changes",
    [
        {"entry_depth": 0},
        {"link_decay": 0.0},
        {"link_decay": 1.5},
        {"max_hops": 0},
        {"fan_out": 0},
        {"max_expanded": 0},
    ],
)
def test_config_refuses_values_without_meaning(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        TieredConfig(**changes)  # type: ignore[arg-type]


def test_config_defaults_close_relative_edges_and_use_rrf() -> None:
    config = TieredConfig()
    assert config.follow_relative_edges is False
    assert config.fusion == FusionConfig()
    assert config.fusion.method == "rrf"
    # The candidate depth does not depend on the request: at least the largest k.
    assert config.entry_depth >= 100


async def test_tier2_without_a_tier2_reader_is_refused_never_left_out() -> None:
    reader, _ = await readers(CORPUS)
    retriever = TieredRetriever(reader, EMBEDDER)
    with pytest.raises(TierAccessError):
        await retriever.retrieve(standard_request("tiered"), FULL)
    no_t2 = Scope(tiers=frozenset({0, 1}), ehr_ids=EVERY_EHR)
    ctx = await retriever.retrieve(standard_request("tiered"), no_t2)
    assert ctx.withheld_tiers == (2,)


async def test_another_embedder_is_refused() -> None:
    reader, reader_t2 = await readers(CORPUS)
    other = HashingEmbedder(dim=32)
    retriever = TieredRetriever(reader, other, tier2_reader=reader_t2)
    with pytest.raises(EmbedderMismatchError):
        await retriever.retrieve(standard_request("tiered"), FULL)


async def test_an_ehr_outside_the_scope_is_refused_before_anything_is_read() -> None:
    reader, reader_t2 = await readers(CORPUS)
    retriever = TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2)
    with pytest.raises(EhrAccessError):
        await retriever.retrieve(standard_request("tiered"), Scope(tiers=ALL, ehr_ids=frozenset()))
    assert reader.calls == [] and reader_t2.calls == []


# --- criterion 1: entry at Tier 0, band current ---------------------------------------------


@pytest.mark.parametrize("primacy", [0.0, 1.0])
@pytest.mark.parametrize("filtered", [False, True])
async def test_entry_items_come_only_from_tier0_current(primacy: float, filtered: bool) -> None:
    reader, reader_t2 = await readers(EXTENDED)
    retriever = TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2)
    base = standard_filtered_request("tiered") if filtered else standard_request("tiered")
    req = with_changes(base, time=base.time.model_dump() | {"primacy": primacy})
    ctx = await retriever.retrieve(req, FULL)
    entries = [i for i in ctx.ranked() if i.is_entry]
    assert entries
    for item in entries:
        assert item in ctx.tier0, f"entry item {item.record_id} listed outside Tier 0"
        assert 0 in item.tiers and item.band == "current", item.record_id
    # The past records 3 and 16 match the question's words, 16 also the filter.
    texts = {EXTENDED.texts[i.record_id] for i in entries}
    assert "chest pain episode, earlier admission" not in texts
    assert "chest pain recurring, earlier episode" not in texts
    # Only Tier 0 is searched; the other tiers are only expanded into.
    searched = {tier for (call, tier) in reader.calls + reader_t2.calls if call == "search"}
    assert searched == {0}


async def test_entry_fuses_the_dense_and_the_lexical_search() -> None:
    reader, reader_t2 = await readers(CORPUS)
    retriever = TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2)
    req = with_changes(standard_request("tiered"), ablations={"no_time"})
    ctx = await retriever.retrieve(req, FULL)
    # Two searches of Tier 0: one by vector, one by text, each with the request's filters.
    assert [c for c in reader.calls if c[0] == "search"] == [("search", 0), ("search", 0)]
    (vector,) = EMBEDDER.embed([req.question])
    from ehr_strata.retrieval.filters import filtered_query

    dense = await reader.search(0, filtered_query(EHR_A, (), k=100, vector=vector))
    lexical = await reader.search(0, filtered_query(EHR_A, (), k=100, text=req.question))
    expected = fuse(
        {h.record_id: h.distance or 0.0 for h in dense},
        {h.record_id: h.rank or 0.0 for h in lexical},
        FusionConfig(),
    )
    for item in ctx.tier0:
        assert item.score == expected[item.record_id]


async def test_weighted_fusion_is_used_when_configured() -> None:
    weighted = TieredConfig(
        fusion=FusionConfig(method="weighted", dense_weight=1.0, lexical_weight=0.0)
    )
    retriever = await build(CORPUS, weighted)
    req = with_changes(standard_request("tiered"), ablations={"no_time"})
    ctx = await retriever.retrieve(req, FULL)
    reader, _ = await readers(CORPUS)
    (vector,) = EMBEDDER.embed([req.question])
    from ehr_strata.retrieval.filters import filtered_query

    dense = await reader.search(0, filtered_query(EHR_A, (), k=100, vector=vector))
    for item in ctx.tier0:
        distance = next(h.distance for h in dense if h.record_id == item.record_id)
        assert distance is not None
        assert item.score == pytest.approx(1 - distance / 2)


# --- criterion 2: reached through edges -------------------------------------------------------


async def test_items_of_tiers_1_and_2_are_reached_through_edges() -> None:
    retriever = await build(CORPUS)
    ctx = await retriever.retrieve(standard_request("tiered"), FULL)
    assert ctx.tier1 and ctx.tier2
    for item in (*ctx.tier1, *ctx.tier2):
        assert item.reached_by, f"{item.record_id} has no edge"
        for edge in item.reached_by:
            assert edge in CORPUS.edges
            assert edge.dst_record_id == item.record_id
            assert edge.evidence
    texts = {CORPUS.texts[i.record_id]: i for i in ctx.tier2}
    family = texts["family history of chest pain and heart disease"]
    kinds = {e.edge_type for e in family.reached_by}
    assert "condition_to_family_history" in kinds or "shared_code" in kinds


async def test_expanded_scores_derive_from_the_item_that_reached_them() -> None:
    # With no_time a score is the relevance: an entry's fused score, and for an
    # item reached by an edge the best (source relevance * edge weight * decay).
    retriever = await build(CORPUS)
    req = with_changes(standard_request("tiered"), ablations={"no_time"})
    ctx = await retriever.retrieve(req, FULL)
    score = {i.record_id: i.score for i in ctx.ranked()}
    decay = TieredConfig().link_decay
    for item in (*ctx.tier1, *ctx.tier2):
        best = max(score[e.src_record_id] * min(1.0, e.weight) * decay for e in item.reached_by)
        assert item.score == pytest.approx(best)
        assert item.score < max(score[e.src_record_id] for e in item.reached_by)


async def test_relevant_entries_outrank_what_they_reach() -> None:
    retriever = await build(CORPUS)
    ctx = await retriever.retrieve(standard_request("tiered"), FULL)
    ranked = ctx.ranked()
    assert ranked[0].is_entry


async def test_k_per_tier_bounds_every_tier_and_keeps_paths() -> None:
    retriever = await build(CORPUS, OPEN)
    for k in (1, 2, 3, 10, 100):
        req = with_changes(standard_request("tiered"), k_per_tier=k)
        ctx = await retriever.retrieve(req, FULL)
        for tier in (0, 1, 2):
            assert len(ctx.in_tier(tier)) <= k
        LayeredContext.model_validate(ctx.model_dump())  # every path leads to an entry


async def test_expansion_is_bounded_by_hops_and_fan_out() -> None:
    one_hop = await build(CORPUS, replace(OPEN, max_hops=1))
    ctx = await one_hop.retrieve(standard_request("tiered"), FULL)
    # Record 8 (EHR B) is two hops into Tier 2: from 1 to 7, then 7 to 8.
    assert "relative: variant result recorded" not in _numbers(CORPUS, ctx.tier2)
    two_hops = await build(CORPUS, OPEN)
    ctx = await two_hops.retrieve(standard_request("tiered"), FULL)
    assert "relative: variant result recorded" in _numbers(CORPUS, ctx.tier2)
    narrow = await build(CORPUS, replace(OPEN, fan_out=1, max_expanded=1))
    ctx = await narrow.retrieve(standard_request("tiered"), FULL)
    assert len(ctx.tier1) <= 1 and len(ctx.tier2) <= 1


async def test_one_neighbours_call_per_hop_and_tier() -> None:
    reader, reader_t2 = await readers(CORPUS)
    retriever = TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2, config=OPEN)
    await retriever.retrieve(standard_request("tiered"), FULL)
    hops = TieredConfig().max_hops
    assert reader.calls.count(("neighbours", 1)) <= hops
    assert reader_t2.calls.count(("neighbours", 2)) <= hops
    assert ("neighbours", 2) not in reader.calls


# --- criterion 3: each ablation changes exactly what it names ------------------------------


def _same_but_ablations(a: LayeredContext, b: LayeredContext) -> bool:
    exclude = {"ablations"}
    return a.model_dump(exclude=exclude) == b.model_dump(exclude=exclude)


async def test_no_links_turns_off_expansion_only() -> None:
    retriever = await build(CORPUS, OPEN)
    for base in (standard_request("tiered"), standard_filtered_request("tiered")):
        full = await retriever.retrieve(base, FULL)
        ablated = await retriever.retrieve(with_changes(base, ablations={"no_links"}), FULL)
        assert ablated.ablations == frozenset({"no_links"})
        assert ablated.tier0 == full.tier0
        assert ablated.tier1 == () and ablated.tier2 == ()
        assert ablated.searched_tiers == full.searched_tiers
        assert full.tier1 or full.tier2


async def test_no_time_is_the_request_with_both_time_weights_zero() -> None:
    retriever = await build(CORPUS, OPEN)
    for base in (standard_request("tiered"), standard_filtered_request("tiered")):
        for time in ({}, {"primacy": 2.0}, {"half_life_days": 3.0}):
            req = with_changes(base, time=base.time.model_dump() | time)
            ablated = await retriever.retrieve(with_changes(req, ablations={"no_time"}), FULL)
            zero = with_changes(req, time=TimeWeighting(recency=0.0, primacy=0.0).model_dump())
            assert _same_but_ablations(ablated, await retriever.retrieve(zero, FULL))
            assert ablated.ablations == frozenset({"no_time"})


async def test_time_weighting_moves_scores_unless_no_time() -> None:
    retriever = await build(CORPUS, OPEN)
    base = standard_request("tiered")
    plain = await retriever.retrieve(base, FULL)
    zero = await retriever.retrieve(
        with_changes(base, time=TimeWeighting(recency=0.0).model_dump()), FULL
    )
    assert [i.score for i in plain.ranked()] != [i.score for i in zero.ranked()]


async def test_no_tier2_leaves_out_tier2_and_changes_nothing_else() -> None:
    reader, reader_t2 = await readers(CORPUS)
    retriever = TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2, config=OPEN)
    for base in (standard_request("tiered"), standard_filtered_request("tiered")):
        full = await retriever.retrieve(base, FULL)
        reader_t2.calls.clear()
        ablated = await retriever.retrieve(with_changes(base, ablations={"no_tier2"}), FULL)
        assert ablated.ablations == frozenset({"no_tier2"})
        assert ablated.tier0 == full.tier0 and ablated.tier1 == full.tier1
        assert ablated.tier2 == () and ablated.not_requested_tiers == (2,)
        assert full.tier2
        assert reader_t2.calls == [], "no_tier2 read Tier 2"


# --- criterion 4: the scope limits results and traversal -------------------------------------


@pytest.mark.parametrize("tiers", [frozenset(), frozenset({0}), frozenset({1}), frozenset({0, 1})])
async def test_without_the_tier2_scope_nothing_is_read_from_tier2(tiers: frozenset[Tier]) -> None:
    reader, reader_t2 = await readers(CORPUS)
    retriever = TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2, config=OPEN)
    for base in (standard_request("tiered"), standard_filtered_request("tiered")):
        ctx = await retriever.retrieve(base, Scope(tiers=tiers, ehr_ids=EVERY_EHR))
        assert ctx.withheld_tiers[-1:] == (2,)
        assert all(2 not in i.tiers for i in ctx.ranked())
    assert reader_t2.calls == [], "the Tier 2 store was used without the scope"
    assert all(call[1] != 2 for call in reader.calls)


async def test_edges_into_ehrs_outside_the_scope_are_not_followed() -> None:
    retriever = await build(CORPUS, OPEN)
    alone = Scope(tiers=ALL, ehr_ids=frozenset({EHR_A}))
    ctx = await retriever.retrieve(standard_request("tiered"), alone)
    assert {i.provenance.ehr_id for i in ctx.ranked()} == {EHR_A}
    with_b = Scope(tiers=ALL, ehr_ids=frozenset({EHR_A, EHR_B}))
    ctx = await retriever.retrieve(standard_request("tiered"), with_b)
    relative = [i for i in ctx.tier2 if i.provenance.ehr_id == EHR_B]
    assert [CORPUS.texts[i.record_id] for i in relative] == ["relative: variant result recorded"]
    (edge,) = relative[0].reached_by
    assert edge.edge_type == "patient_to_relative"
    # Shared-code edges into another EHR (records 12 and 14) are never followed.
    assert all(i.provenance.ehr_id == EHR_A for i in (*ctx.tier0, *ctx.tier1))


async def test_relative_edges_are_closed_by_default() -> None:
    retriever = await build(CORPUS)
    ctx = await retriever.retrieve(standard_request("tiered"), FULL)
    assert {i.provenance.ehr_id for i in ctx.ranked()} == {EHR_A}
    assert all(e.edge_type != "patient_to_relative" for i in ctx.ranked() for e in i.reached_by)


async def test_items_carry_the_stored_provenance_and_record() -> None:
    retriever = await build(CORPUS, OPEN)
    ctx = await retriever.retrieve(standard_request("tiered"), FULL)
    for item in ctx.ranked():
        record = CORPUS.record(item.record_id)
        assert item.provenance == record.provenance
        assert item.provenance.composition_uid and item.provenance.entry_path
        assert item.text == CORPUS.texts[item.record_id]
        assert item.quantities == record.quantities


async def test_a_tier1_record_past_in_tier0_is_reachable_as_context() -> None:
    # Record 16 is past in Tier 0 and in Tier 1; it is never an entry, but an
    # edge from an entry reaches it, shown with its tiers and band.
    base = EXTENDED
    r1 = next(r for r in base.records if base.texts[r.record_id].startswith("chest pain at rest"))
    r16 = next(
        r
        for r in base.records
        if base.texts[r.record_id] == "chest pain recurring, earlier episode"
    )
    edge = Edge.model_validate(
        base.edges[0].model_dump()
        | {"src_record_id": r1.record_id, "dst_record_id": r16.record_id, "source": "fake_x"}
    )
    corpus = replace(base, edges=(*base.edges, edge))
    retriever = await build(corpus)
    ctx = await retriever.retrieve(standard_request("tiered"), FULL)
    (item,) = [i for i in ctx.tier1 if i.record_id == r16.record_id]
    assert item.tiers == frozenset({0, 1}) and item.band == "past"
    assert item.reached_by == (edge,)
