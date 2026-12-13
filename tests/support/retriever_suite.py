"""Behaviour every ``Retriever`` must show, whatever its mode (ADR-0022).

Subclass :class:`RetrieverSuite` in a test module and provide one fixture,
``case``, a :class:`RetrieverCase`::

    class TestMyRetriever(RetrieverSuite):
        @pytest.fixture
        def case(self) -> RetrieverCase:
            return RetrieverCase(
                build=my_retriever_over,          # async: corpus -> Retriever
                corpus=standard_corpus(),
                request=standard_request(mode="tiered"),
                filtered=standard_filtered_request(mode="tiered"),
            )

``build`` makes a retriever whose data is exactly the corpus it is given.
The suite calls it with the corpus, with the corpus without Tier 2, with
the records of some of its EHRs only, and, for the modes that read the
index, with ``index_version=None``, which stands for an index that was never
ingested. The corpus must hold at least three EHRs, so that a scope of
several EHRs still leaves one out.
A retriever over the index gets its data by upserting the corpus into a
store; ``flat_aql`` loads equivalent compositions into EHRbase, is
configured with the corpus's ``index_version.as_of`` as its assignment
instant, and gives the canonical records its flattener reads back.

``request`` must give items in all three tiers under the full scope and
match a ``past`` Tier 0 record by its words, so that the band check has
something to refuse; ``filtered`` must give at least one entry item.

Every result the suite obtains goes through :func:`answer`, which also
validates it again from its dump, so a result assembled around validation
(``model_copy(update=...)``, ``model_construct``) fails every check.

The contract tests in ``tests/contract/test_retrieval_contract.py`` run the
suite against the fakes in ``support.fake_retriever`` (tiered, flat vector
and flat AQL, so that the suite favours no mode) and show that each check
catches a retriever that breaks it. What the suite cannot check is listed in
ADR-0022; the mode issues (#35 to #37) test it themselves.
"""

from __future__ import annotations

import itertools
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from typing import Any, get_args
from uuid import UUID

import pytest

from ehr_strata.contracts import (
    CanonicalRecord,
    Edge,
    EhrAccessError,
    IndexNotReadyError,
    IndexVersion,
    LayeredContext,
    RetrievalMode,
    RetrievalRequest,
    Retriever,
    Scope,
    Tier,
    TierAssignment,
)
from ehr_strata.contracts.links import HEREDITARY_EDGE_TYPES

ALL_TIERS: frozenset[Tier] = frozenset({0, 1, 2})
SCOPES_WITHOUT_TIER2: tuple[frozenset[Tier], ...] = (
    frozenset(),
    frozenset({0}),
    frozenset({1}),
    frozenset({0, 1}),
)
K_VALUES = (1, 2, 10)
REFERENCE_INSTANT = datetime.fromisoformat("2026-11-15T12:00:00+00:00")


@dataclass(frozen=True)
class RetrievalCorpus:
    """What a retriever's data holds: records, their tiers, texts and edges.

    ``index_version`` of ``None`` stands for an index that was never
    ingested.

    Raises:
        ValueError: if record IDs repeat, the assignments or texts are not
            keyed by exactly the records' IDs, or an edge has an end that is
            not a record with a tier.
    """

    records: tuple[CanonicalRecord, ...]
    assignments: Mapping[str, TierAssignment] = field(repr=False)
    texts: Mapping[str, str] = field(repr=False)
    edges: tuple[Edge, ...]
    index_version: IndexVersion | None

    def __post_init__(self) -> None:
        ids = [r.record_id for r in self.records]
        if len(set(ids)) != len(ids):
            raise ValueError("two records share a record ID")
        if set(self.assignments) != set(ids) or set(self.texts) != set(ids):
            raise ValueError("assignments and texts must be keyed by exactly the records' IDs")
        for edge in self.edges:
            for end in (edge.src_record_id, edge.dst_record_id):
                if end not in self.assignments or not self.assignments[end].tiers:
                    raise ValueError(f"edge end {end} is not a record with a tier")
        object.__setattr__(self, "assignments", MappingProxyType(dict(self.assignments)))
        object.__setattr__(self, "texts", MappingProxyType(dict(self.texts)))

    def record(self, record_id: str) -> CanonicalRecord:
        """Return the record with ``record_id``."""
        return next(r for r in self.records if r.record_id == record_id)

    def ehr_ids(self) -> frozenset[UUID]:
        """Return the EHRs the records belong to."""
        return frozenset(r.provenance.ehr_id for r in self.records)

    def in_tier2(self) -> set[str]:
        """Return the IDs of the records assigned to Tier 2."""
        return {key for key, a in self.assignments.items() if 2 in a.tiers}

    def version(self) -> IndexVersion:
        """Return the index version; the corpus must stand for an ingested index."""
        assert self.index_version is not None, "this corpus stands for an index never ingested"
        return self.index_version

    def without(self, record_ids: set[str]) -> RetrievalCorpus:
        """Return the corpus without the records in ``record_ids`` and their edges."""
        records = tuple(r for r in self.records if r.record_id not in record_ids)
        return RetrievalCorpus(
            records=records,
            assignments={r.record_id: self.assignments[r.record_id] for r in records},
            texts={r.record_id: self.texts[r.record_id] for r in records},
            edges=tuple(
                e
                for e in self.edges
                if e.src_record_id not in record_ids and e.dst_record_id not in record_ids
            ),
            index_version=self.index_version,
        )

    def without_tier2(self) -> RetrievalCorpus:
        """Return the corpus with the Tier 2 records and their edges left out."""
        return self.without(self.in_tier2())

    def only_ehrs(self, ehr_ids: frozenset[UUID]) -> RetrievalCorpus:
        """Return the corpus with only the records of ``ehr_ids`` and the edges between them."""
        return self.without(
            {r.record_id for r in self.records if r.provenance.ehr_id not in ehr_ids}
        )

    def never_ingested(self) -> RetrievalCorpus:
        """Return the corpus as an index that was never ingested."""
        return replace(self, index_version=None)


Build = Callable[[RetrievalCorpus], Awaitable[Retriever]]


@dataclass(frozen=True)
class RetrieverCase:
    """How to build the retriever under test over a corpus, the corpus, and two requests."""

    build: Build
    corpus: RetrievalCorpus
    request: RetrievalRequest
    filtered: RetrievalRequest

    @property
    def mode(self) -> RetrievalMode:
        """The mode of the example requests."""
        return self.request.mode


async def answer(retriever: Retriever, req: RetrievalRequest, scope: Scope) -> LayeredContext:
    """Call ``retrieve`` and check that the result survives validation from its dump."""
    ctx = await retriever.retrieve(req, scope)
    assert isinstance(ctx, LayeredContext), f"not a LayeredContext: {ctx!r}"
    again = LayeredContext.model_validate(ctx.model_dump())
    assert again == ctx, "the result changes when it is validated again"
    return ctx


def full_scope(case: RetrieverCase) -> Scope:
    """Every tier of every EHR in the corpus."""
    return Scope(tiers=ALL_TIERS, ehr_ids=case.corpus.ehr_ids())


def own_ehr(case: RetrieverCase, tiers: frozenset[Tier] = ALL_TIERS) -> Scope:
    """``tiers`` of the requested EHR alone."""
    return Scope(tiers=tiers, ehr_ids=frozenset({case.request.ehr_id}))


def varied_scopes(case: RetrieverCase) -> list[Scope]:
    """Full, without Tier 2 (all EHRs and the requested one), and the requested EHR alone."""
    return [
        full_scope(case),
        Scope(tiers=frozenset({0, 1}), ehr_ids=case.corpus.ehr_ids()),
        own_ehr(case, frozenset({0, 1})),
        own_ehr(case),
    ]


def expected_statuses(
    req: RetrievalRequest, scope: Scope
) -> tuple[tuple[Tier, ...], tuple[Tier, ...], tuple[Tier, ...]]:
    """Searched, withheld and not-requested tiers, computed here, not by ``plan_tiers``."""
    withheld = [t for t in (0, 1, 2) if t not in scope.tiers]
    left_out = [
        t
        for t in (0, 1, 2)
        if t in scope.tiers and (t > req.max_tier or (t == 2 and "no_tier2" in req.ablations))
    ]
    searched = [t for t in (0, 1, 2) if t not in withheld and t not in left_out]
    return tuple(searched), tuple(withheld), tuple(left_out)


def expected_version(case: RetrieverCase, req: RetrievalRequest) -> IndexVersion:
    """The index version a result must report.

    The index modes report the index's. ``flat_aql`` assigns tiers itself,
    at the request's ``as_of`` or the instant it was configured with (the
    corpus's), and reads no index (ADR-0022).
    """
    version = case.corpus.version()
    if case.mode != "flat_aql":
        return version
    return IndexVersion(
        rules_version=version.rules_version,
        as_of=req.as_of or version.as_of,
        embedding_model_id=None,
        fts_config=None,
        ingestion_watermark=None,
    )


def with_changes(req: RetrievalRequest, **changes: Any) -> RetrievalRequest:
    """Return ``req`` with ``changes``, validated again."""
    return RetrievalRequest.model_validate(req.model_dump() | changes)


def request_variants(case: RetrieverCase) -> Iterator[tuple[str, RetrievalRequest]]:
    """Both example requests, each as it is and with one field of the request changed.

    The changes: primacy, a reference instant, another half-life, no
    recency and, in the tiered mode, each tiered ablation. Each comes with
    a label for the messages.
    """
    for name, base in (("request", case.request), ("filtered", case.filtered)):
        time = base.time.model_dump()
        yield name, base
        yield f"{name} +primacy", with_changes(base, time=time | {"primacy": 1.0})
        yield f"{name} +as_of", with_changes(base, as_of=REFERENCE_INSTANT)
        yield f"{name} +half-life", with_changes(base, time=time | {"half_life_days": 7.0})
        yield f"{name} +recency 0", with_changes(base, time=time | {"recency": 0.0})
        if case.mode == "tiered":
            for ablation in ("no_links", "no_time"):
                changed = with_changes(base, ablations=base.ablations | {ablation})
                yield f"{name} +{ablation}", changed


# --- the checks ----------------------------------------------------------------


async def check_is_a_retriever(case: RetrieverCase) -> None:
    """The retriever has the Protocol's members and implements the example's mode."""
    retriever = await case.build(case.corpus)
    assert isinstance(retriever, Retriever), "not a Retriever"
    assert retriever.mode in get_args(RetrievalMode), f"unknown mode {retriever.mode!r}"
    assert retriever.mode == case.mode, f"the retriever is {retriever.mode!r}, not {case.mode!r}"


async def check_example_reaches_every_tier(case: RetrieverCase) -> None:
    """The example is not vacuous: under the full scope it gives items in every tier."""
    retriever = await case.build(case.corpus)
    ctx = await answer(retriever, case.request, full_scope(case))
    for tier in (0, 1, 2):
        assert ctx.in_tier(tier), f"the example gives no item in tier {tier}; checks prove nothing"


async def check_result_answers_the_request(case: RetrieverCase) -> None:
    """The result echoes the request's EHR, mode, ablations and reference instant.

    A scope without tiers comes first: it gives an empty result, which the
    model cannot check against the request's EHR.
    """
    retriever = await case.build(case.corpus)
    instant = REFERENCE_INSTANT
    ablations = {"no_tier2"} | ({"no_links"} if case.mode == "tiered" else set())
    requests = [
        case.request,
        with_changes(case.request, as_of=instant),
        with_changes(case.request, ablations=ablations),
    ]
    for scope in (own_ehr(case, frozenset()), full_scope(case)):
        for req in requests:
            ctx = await answer(retriever, req, scope)
            assert ctx.ehr_id == req.ehr_id, "the result is for another EHR"
            assert ctx.mode == req.mode, f"the result says mode {ctx.mode!r}"
            assert ctx.ablations == req.ablations, f"the result says ablations {ctx.ablations}"
            version = expected_version(case, req)
            assert ctx.index_version == version, f"index version {ctx.index_version}"
            expected = req.as_of or version.as_of
            assert ctx.as_of == expected, f"as_of is {ctx.as_of}, not {expected}"


async def check_tier_statuses(case: RetrieverCase) -> None:
    """Every scope and request gives the statuses of ``plan_tiers`` (project rule 6).

    All eight sets of tiers are tried as scopes, with every ``max_tier`` and
    with and without the ``no_tier2`` ablation.
    """
    retriever = await case.build(case.corpus)
    ehrs = case.corpus.ehr_ids()
    for size in range(4):
        for tiers in itertools.combinations((0, 1, 2), size):
            scope = Scope(tiers=frozenset(tiers), ehr_ids=ehrs)
            for max_tier, no_tier2 in itertools.product((0, 1, 2), (False, True)):
                ablations = case.request.ablations | ({"no_tier2"} if no_tier2 else set())
                req = with_changes(case.request, max_tier=max_tier, ablations=ablations)
                ctx = await answer(retriever, req, scope)
                got = (ctx.searched_tiers, ctx.withheld_tiers, ctx.not_requested_tiers)
                assert got == expected_statuses(req, scope), (
                    f"scope {sorted(tiers)}, max_tier {max_tier}, no_tier2 {no_tier2}: "
                    f"searched, withheld, not requested = {got}"
                )


async def check_items_are_true_to_the_data(case: RetrieverCase) -> None:
    """Every item is a stored record, as stored, within the scope (invariant I2).

    Its provenance, text, codes, quantities, entry time and rule trace are
    the record's; its tiers are the record's tiers within the scope, and the
    band is the record's; its EHR is in the scope; and every edge it was
    reached by is an edge of the data.
    """
    retriever = await case.build(case.corpus)
    corpus = case.corpus
    edges = set(corpus.edges)
    for scope in varied_scopes(case):
        for req in (case.request, case.filtered):
            ctx = await answer(retriever, req, scope)
            for item in ctx.ranked():
                key = item.record_id
                assert key in corpus.assignments, f"{key} is not stored"
                record = corpus.record(key)
                assignment = corpus.assignments[key]
                assert item.provenance == record.provenance, f"{key}: other provenance"
                assert item.text == corpus.texts[key], f"{key}: other text"
                assert item.codes == record.codes, f"{key}: other codes"
                assert item.quantities == record.quantities, f"{key}: other quantities"
                assert item.entry_time == record.entry_time, f"{key}: other entry time"
                assert item.rules_fired == assignment.rules_fired, f"{key}: other rules"
                assert item.tiers == assignment.tiers & scope.tiers, (
                    f"{key}: tiers {sorted(item.tiers)}, stored "
                    f"{sorted(assignment.tiers)}, scope {sorted(scope.tiers)}"
                )
                expected_band = assignment.band if 0 in item.tiers else None
                assert item.band == expected_band, f"{key}: band {item.band}, not {expected_band}"
                assert item.provenance.ehr_id in scope.ehr_ids, (
                    f"{key} belongs to an EHR outside the scope"
                )
                for edge in item.reached_by:
                    assert edge in edges, f"{key} reached by an edge not stored: {edge}"


async def check_entry_items_answer_the_request(case: RetrieverCase) -> None:
    """Entry items match every filter; past only with a filter or primacy; flat means entry.

    ADR-0013: the past band of Tier 0 is never an entry point of semantic
    search. The example request has no filter and no primacy and matches a
    past record by its words; none may be an entry item, except in
    ``flat_aql``, which does no semantic search (ADR-0022). In the flat
    modes no item is reached through an edge.
    """
    retriever = await case.build(case.corpus)
    scope = full_scope(case)
    plain = await answer(retriever, case.request, scope)
    if case.mode != "flat_aql" and not case.request.filters and case.request.time.primacy == 0:
        past = [i.record_id for i in plain.ranked() if i.is_entry and i.band == "past"]
        assert not past, f"past records are entry items without a filter or primacy: {past}"
    filtered = await answer(retriever, case.filtered, scope)
    entries = [i for i in filtered.ranked() if i.is_entry]
    assert entries, "the filtered example gives no entry item; the check proves nothing"
    for item in entries:
        record = case.corpus.record(item.record_id)
        for f in case.filtered.filters:
            assert f.matches(record), f"entry item {item.record_id} does not match {f!r}"
    if case.mode != "tiered":
        for ctx in (plain, filtered):
            reached = [i.record_id for i in ctx.ranked() if not i.is_entry]
            assert not reached, f"a flat mode reached items through edges: {reached}"


async def check_each_tier_is_bounded(case: RetrieverCase) -> None:
    """No tier holds more than ``k_per_tier`` items."""
    retriever = await case.build(case.corpus)
    for k in (1, 2):
        for base in (case.request, case.filtered):
            ctx = await answer(retriever, with_changes(base, k_per_tier=k), full_scope(case))
            for tier in (0, 1, 2):
                assert len(ctx.in_tier(tier)) <= k, f"tier {tier} has more than {k} items"


async def check_deterministic(case: RetrieverCase) -> None:
    """The same request and scope give the same result, call after call."""
    retriever = await case.build(case.corpus)
    for scope in varied_scopes(case):
        first = await answer(retriever, case.request, scope)
        for _ in range(3):
            again = await answer(retriever, case.request, scope)
            assert again == first, "another call gave another result"


def _without_version(ctx: LayeredContext) -> dict[str, Any]:
    # index_version is global metadata (the watermark depends on every
    # composition ingested, Tier 2 included), so it is the one part of a
    # result excepted from the comparisons below (ADR-0022).
    return ctx.model_dump(exclude={"index_version"})


async def check_withheld_tier2_reveals_nothing(case: RetrieverCase) -> None:
    """Without the Tier 2 scope the result is the same as if Tier 2 were empty.

    Every scope without Tier 2, with every EHR or the requested one alone,
    every ``max_tier``, with and without ``no_tier2``, three values of
    ``k_per_tier``, and every variant of both requests. So no item, count,
    score, order, budget or edge depends on Tier 2 (project rule 6,
    invariant I4), ``index_version`` aside. Tier 2 is named as withheld,
    never as not requested or searched. With the requested EHR alone, the
    comparison is with the data of that EHR without Tier 2, so that it
    covers both rules at once.
    """
    retriever = await case.build(case.corpus)
    full = await answer(retriever, case.request, full_scope(case))
    assert full.tier2, "the example gives no Tier 2 item; this check would prove nothing"
    alone = frozenset({case.request.ehr_id})
    ehr_scopes = [
        ("all", case.corpus.ehr_ids(), await case.build(case.corpus.without_tier2())),
        ("requested only", alone, await case.build(case.corpus.without_tier2().only_ehrs(alone))),
    ]
    variants = list(request_variants(case))
    grid = itertools.product(ehr_scopes, SCOPES_WITHOUT_TIER2, variants)
    for (ehr_label, ehrs, blind), tiers, (label, base) in grid:
        scope = Scope(tiers=tiers, ehr_ids=ehrs)
        for max_tier, no_tier2, k in itertools.product((0, 1, 2), (False, True), K_VALUES):
            ablations = base.ablations | ({"no_tier2"} if no_tier2 else set())
            req = with_changes(base, max_tier=max_tier, ablations=ablations, k_per_tier=k)
            ctx = await answer(retriever, req, scope)
            where = (
                f"{label}, EHRs {ehr_label}, scope {sorted(tiers)}, max_tier {max_tier}, "
                f"{sorted(ablations)}, k {k}"
            )
            assert 2 in ctx.withheld_tiers, f"{where}: withheld_tiers is {ctx.withheld_tiers}"
            # The model already refuses both of these; kept as a guard of the check itself.
            for item in ctx.ranked():
                assert 2 not in item.tiers, f"{where}: {item.record_id} names Tier 2"
                for edge in item.reached_by:
                    assert edge.edge_type not in HEREDITARY_EDGE_TYPES, f"{where}: {edge}"
            empty = await answer(blind, req, scope)
            also = " or another EHR's" if ehrs == alone else ""
            assert _without_version(ctx) == _without_version(empty), (
                f"{where}: the result without the Tier 2 scope depends on Tier 2 data{also}"
            )


async def check_other_ehrs_reveal_nothing(case: RetrieverCase) -> None:
    """The result is as if the EHRs outside the scope did not exist.

    For every scope that holds the requested EHR and leaves another out,
    of one EHR or several, with and without Tier 2, three values of
    ``k_per_tier`` and every variant of both requests: no edge is followed
    through, and nothing depends on, a record of an EHR outside the scope
    (ADR-0022), ``index_version`` aside.
    """
    retriever = await case.build(case.corpus)
    every = case.corpus.ehr_ids()
    others = sorted(every - {case.request.ehr_id})
    assert others, "the corpus has one EHR; this check would prove nothing"
    assert len(others) > 1, "the corpus has two EHRs; a scope of several is never tried"
    variants = list(request_variants(case))
    for size in range(len(others)):
        for chosen in itertools.combinations(others, size):
            ehrs = frozenset({case.request.ehr_id, *chosen})
            blind = await case.build(case.corpus.only_ehrs(ehrs))
            where_ehrs = f"EHRs {len(ehrs)} of {len(every)}"
            for tiers, (label, base), k in itertools.product(
                (ALL_TIERS, frozenset({0, 1})), variants, K_VALUES
            ):
                req = with_changes(base, k_per_tier=k)
                scope = Scope(tiers=tiers, ehr_ids=ehrs)
                ctx = await answer(retriever, req, scope)
                empty = await answer(blind, req, scope)
                assert _without_version(ctx) == _without_version(empty), (
                    f"{label}, {where_ehrs}, scope {sorted(tiers)}, k {k}: "
                    "the result depends on another EHR's data"
                )


async def check_ehr_outside_the_scope_is_refused(case: RetrieverCase) -> None:
    """A request for an EHR outside the scope raises ``EhrAccessError``."""
    retriever = await case.build(case.corpus)
    others = case.corpus.ehr_ids() - {case.request.ehr_id}
    assert others, "the corpus has one EHR; this check would prove too little"
    for ehr_ids in (frozenset(), others):
        scope = Scope(tiers=ALL_TIERS, ehr_ids=ehr_ids)
        with pytest.raises(EhrAccessError):
            await retriever.retrieve(case.request, scope)


async def check_other_modes_are_refused(case: RetrieverCase) -> None:
    """A request for another mode raises ``ValueError``; no result carries a borrowed label."""
    retriever = await case.build(case.corpus)
    for mode in get_args(RetrievalMode):
        if mode == case.mode:
            continue
        req = with_changes(case.request, mode=mode, ablations=frozenset())
        with pytest.raises(ValueError, match="mode"):
            await retriever.retrieve(req, full_scope(case))


async def check_unready_index_is_refused(case: RetrieverCase) -> None:
    """Over an index that was never ingested, a mode that reads it raises ``IndexNotReadyError``.

    Under every scope of :func:`varied_scopes`. ``flat_aql`` reads no index
    and is exempt.
    """
    if case.mode == "flat_aql":
        return
    retriever = await case.build(case.corpus.never_ingested())
    for scope in varied_scopes(case):
        with pytest.raises(IndexNotReadyError):
            await retriever.retrieve(case.request, scope)


# --- the suite -----------------------------------------------------------------

Check = Callable[[RetrieverCase], Awaitable[None]]

CHECKS: tuple[Check, ...] = (
    check_is_a_retriever,
    check_example_reaches_every_tier,
    check_result_answers_the_request,
    check_tier_statuses,
    check_items_are_true_to_the_data,
    check_entry_items_answer_the_request,
    check_each_tier_is_bounded,
    check_deterministic,
    check_withheld_tier2_reveals_nothing,
    check_other_ehrs_reveal_nothing,
    check_ehr_outside_the_scope_is_refused,
    check_other_modes_are_refused,
    check_unready_index_is_refused,
)
"""Every check, in the order the suite runs them."""


class RetrieverSuite:
    """The conformance tests. See the module docstring for how to use them."""

    pytestmark = pytest.mark.anyio

    @pytest.fixture
    def anyio_backend(self) -> str:
        return "asyncio"

    @pytest.mark.parametrize("check", CHECKS, ids=lambda c: c.__name__.removeprefix("check_"))
    async def test_the_retriever_keeps_the_contract(
        self, case: RetrieverCase, check: Check
    ) -> None:
        await check(case)
