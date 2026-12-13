"""Behaviour every ``Retriever`` must show, whatever its mode (ADR-0022).

Subclass :class:`RetrieverSuite` in a test module and provide one fixture,
``case``, a :class:`RetrieverCase`::

    class TestMyRetriever(RetrieverSuite):
        @pytest.fixture
        async def case(self) -> RetrieverCase:
            corpus = standard_corpus()
            return RetrieverCase(
                retriever=await my_retriever_over(corpus),
                without_tier2=await my_retriever_over(corpus.without_tier2()),
                corpus=corpus,
                request=standard_request(mode="tiered"),
                filtered=standard_filtered_request(mode="tiered"),
            )

``corpus`` is what the retriever's data holds: the records, their
assignments and edges. A retriever over the index gets it by upserting the
corpus into a store; ``flat_aql`` loads equivalent compositions into
EHRbase and gives the canonical records its flattener reads back. The
standard corpus in ``support.fake_retriever`` serves the index modes.

``request`` must give items in all three tiers under the full scope, and
match a ``past`` Tier 0 record by its words, so that the band check has
something to refuse; ``filtered`` must give at least one entry item.

Each test calls one of the ``check_*`` coroutines, which raise
``AssertionError`` when the retriever breaks the contract. The contract
tests in ``tests/contract/test_retrieval_contract.py`` run the suite against
the two fakes in ``support.fake_retriever`` (one tiered, one flat, so that
the suite favours neither) and show that each check catches a retriever
that breaks it.

What the suite cannot check is listed in ADR-0022; the mode issues (#35 to
#37) test it themselves.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import get_args
from uuid import UUID

import pytest

from ehr_strata.contracts import (
    CanonicalRecord,
    Edge,
    EhrAccessError,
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


@dataclass(frozen=True)
class RetrievalCorpus:
    """What a retriever's data holds: records, their tiers, texts and edges.

    Raises:
        ValueError: if record IDs repeat, the assignments or texts are not
            keyed by exactly the records' IDs, or an edge has an end that is
            not a record with a tier.
    """

    records: tuple[CanonicalRecord, ...]
    assignments: Mapping[str, TierAssignment] = field(repr=False)
    texts: Mapping[str, str] = field(repr=False)
    edges: tuple[Edge, ...]
    index_version: IndexVersion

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

    def without_tier2(self) -> RetrievalCorpus:
        """Return the corpus with the Tier 2 records and their edges left out."""
        gone = self.in_tier2()
        records = tuple(r for r in self.records if r.record_id not in gone)
        return RetrievalCorpus(
            records=records,
            assignments={r.record_id: self.assignments[r.record_id] for r in records},
            texts={r.record_id: self.texts[r.record_id] for r in records},
            edges=tuple(
                e for e in self.edges if e.src_record_id not in gone and e.dst_record_id not in gone
            ),
            index_version=self.index_version,
        )


@dataclass(frozen=True)
class RetrieverCase:
    """A retriever under test, the same retriever over the corpus without Tier 2, and requests."""

    retriever: Retriever
    without_tier2: Retriever
    corpus: RetrievalCorpus
    request: RetrievalRequest
    filtered: RetrievalRequest


def full_scope(case: RetrieverCase) -> Scope:
    """Every tier of every EHR in the corpus."""
    return Scope(tiers=ALL_TIERS, ehr_ids=case.corpus.ehr_ids())


def scopes_without_tier2(case: RetrieverCase) -> list[Scope]:
    """Tiers 0 and 1, of every EHR and of the requested EHR alone."""
    return [
        Scope(tiers=frozenset({0, 1}), ehr_ids=case.corpus.ehr_ids()),
        Scope(tiers=frozenset({0, 1}), ehr_ids=frozenset({case.request.ehr_id})),
    ]


def varied_scopes(case: RetrieverCase) -> list[Scope]:
    """The full scope, the scopes without Tier 2, and the requested EHR with every tier."""
    return [
        full_scope(case),
        *scopes_without_tier2(case),
        Scope(tiers=ALL_TIERS, ehr_ids=frozenset({case.request.ehr_id})),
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


def _with(req: RetrievalRequest, **changes: object) -> RetrievalRequest:
    """Return ``req`` with ``changes``, validated again."""
    return RetrievalRequest.model_validate(req.model_dump() | changes)


# --- the checks ----------------------------------------------------------------


def check_is_a_retriever(retriever: Retriever) -> None:
    """The retriever has the Protocol's members and names one of the modes."""
    assert isinstance(retriever, Retriever), "not a Retriever"
    assert retriever.mode in get_args(RetrievalMode), f"unknown mode {retriever.mode!r}"


async def check_example_reaches_every_tier(case: RetrieverCase) -> None:
    """The example is not vacuous: under the full scope it gives items in every tier."""
    assert case.request.mode == case.retriever.mode, "the example request is for another mode"
    ctx = await case.retriever.retrieve(case.request, full_scope(case))
    for tier in (0, 1, 2):
        assert ctx.in_tier(tier), f"the example gives no item in tier {tier}; checks prove nothing"


async def check_result_answers_the_request(case: RetrieverCase) -> None:
    """The result is a ``LayeredContext`` for the request's EHR, mode and reference instant."""
    instant = datetime.fromisoformat("2026-11-15T12:00:00+00:00")
    for req in (case.request, _with(case.request, as_of=instant)):
        ctx = await case.retriever.retrieve(req, full_scope(case))
        assert isinstance(ctx, LayeredContext), f"not a LayeredContext: {ctx!r}"
        assert ctx.ehr_id == req.ehr_id, "the result is for another EHR"
        assert ctx.mode == req.mode, f"the result says mode {ctx.mode!r}"
        expected = req.as_of or ctx.index_version.as_of
        assert ctx.as_of == expected, f"as_of is {ctx.as_of}, not {expected}"
        assert ctx.index_version == case.corpus.index_version, "another index version"


async def check_tier_statuses(case: RetrieverCase) -> None:
    """Every scope and request gives the statuses of ``plan_tiers`` (project rule 6).

    All eight sets of tiers are tried as scopes, with every ``max_tier`` and
    with and without the ``no_tier2`` ablation.
    """
    ehrs = case.corpus.ehr_ids()
    for size in range(4):
        for tiers in itertools.combinations((0, 1, 2), size):
            scope = Scope(tiers=frozenset(tiers), ehr_ids=ehrs)
            for max_tier, no_tier2 in itertools.product((0, 1, 2), (False, True)):
                ablations = case.request.ablations | ({"no_tier2"} if no_tier2 else set())
                req = _with(case.request, max_tier=max_tier, ablations=ablations)
                ctx = await case.retriever.retrieve(req, scope)
                got = (ctx.searched_tiers, ctx.withheld_tiers, ctx.not_requested_tiers)
                assert got == expected_statuses(req, scope), (
                    f"scope {sorted(tiers)}, max_tier {max_tier}, no_tier2 {no_tier2}: "
                    f"searched, withheld, not requested = {got}"
                )


async def check_items_are_true_to_the_data(case: RetrieverCase) -> None:
    """Every item is a stored record, as stored, within the scope (invariant I2).

    Its provenance, codes, quantities, entry time and rule trace are the
    record's; its tiers are the record's tiers within the scope, and the
    band is the record's; its EHR is in the scope; and every edge it was
    reached by is an edge of the data.
    """
    corpus = case.corpus
    edges = set(corpus.edges)
    for scope in varied_scopes(case):
        for req in (case.request, case.filtered):
            ctx = await case.retriever.retrieve(req, scope)
            for item in ctx.ranked():
                assert item.record_id in corpus.assignments, f"{item.record_id} is not stored"
                record = corpus.record(item.record_id)
                assignment = corpus.assignments[item.record_id]
                assert item.provenance == record.provenance, f"{item.record_id}: other provenance"
                assert item.codes == record.codes, f"{item.record_id}: other codes"
                assert item.quantities == record.quantities, f"{item.record_id}: other quantities"
                assert item.entry_time == record.entry_time, f"{item.record_id}: other entry time"
                assert item.rules_fired == assignment.rules_fired, f"{item.record_id}: other rules"
                assert item.tiers == assignment.tiers & scope.tiers, (
                    f"{item.record_id}: tiers {sorted(item.tiers)}, stored "
                    f"{sorted(assignment.tiers)}, scope {sorted(scope.tiers)}"
                )
                assert item.band == (assignment.band if 0 in item.tiers else None), "other band"
                assert item.provenance.ehr_id in scope.ehr_ids, (
                    f"{item.record_id} belongs to an EHR outside the scope"
                )
                for edge in item.reached_by:
                    assert edge in edges, f"{item.record_id} reached by an edge not stored: {edge}"


async def check_entry_items_answer_the_request(case: RetrieverCase) -> None:
    """Entry items match every filter, and are ``past`` only with a filter or primacy.

    ADR-0013: the past band of Tier 0 is never a semantic entry point. The
    example request has no filter and no primacy and matches a past record
    by its words; none may be an entry item.
    """
    scope = full_scope(case)
    plain = await case.retriever.retrieve(case.request, scope)
    if not case.request.filters and case.request.time.primacy == 0:
        past = [i.record_id for i in plain.ranked() if i.is_entry and i.band == "past"]
        assert not past, f"past records are entry items without a filter or primacy: {past}"
    filtered = await case.retriever.retrieve(case.filtered, scope)
    entries = [i for i in filtered.ranked() if i.is_entry]
    assert entries, "the filtered example gives no entry item; the check proves nothing"
    for item in entries:
        record = case.corpus.record(item.record_id)
        for f in case.filtered.filters:
            assert f.matches(record), f"entry item {item.record_id} does not match {f!r}"


async def check_each_tier_is_bounded(case: RetrieverCase) -> None:
    """No tier holds more than ``k_per_tier`` items."""
    for k in (1, 2):
        for base in (case.request, case.filtered):
            req = _with(base, k_per_tier=k)
            ctx = await case.retriever.retrieve(req, full_scope(case))
            for tier in (0, 1, 2):
                assert len(ctx.in_tier(tier)) <= k, f"tier {tier} has more than {k} items"


async def check_deterministic(case: RetrieverCase) -> None:
    """The same request and scope give the same result, call after call."""
    for scope in varied_scopes(case):
        first = await case.retriever.retrieve(case.request, scope)
        for _ in range(3):
            again = await case.retriever.retrieve(case.request, scope)
            assert again == first, "another call gave another result"


async def check_withheld_tier2_reveals_nothing(case: RetrieverCase) -> None:
    """Without the Tier 2 scope the result is the same as if Tier 2 were empty.

    So no item, count, score, order or edge of the result depends on Tier 2
    (project rule 6, invariant I4). Tier 2 is named as withheld, never as
    not requested or searched.
    """
    full = await case.retriever.retrieve(case.request, full_scope(case))
    assert full.tier2, "the example gives no Tier 2 item; this check would prove nothing"
    for scope in scopes_without_tier2(case):
        for req in (case.request, case.filtered):
            ctx = await case.retriever.retrieve(req, scope)
            assert ctx.withheld_tiers == (2,), f"withheld_tiers is {ctx.withheld_tiers}"
            assert not ctx.tier2, "Tier 2 items without the Tier 2 scope"
            for item in ctx.ranked():
                assert 2 not in item.tiers, f"{item.record_id} names Tier 2"
                for edge in item.reached_by:
                    assert edge.edge_type not in HEREDITARY_EDGE_TYPES, f"hereditary edge {edge}"
            empty = await case.without_tier2.retrieve(req, scope)
            assert ctx == empty, "the result without the Tier 2 scope depends on Tier 2 data"


async def check_ehr_outside_the_scope_is_refused(case: RetrieverCase) -> None:
    """A request for an EHR outside the scope raises ``EhrAccessError``."""
    others = case.corpus.ehr_ids() - {case.request.ehr_id}
    for ehr_ids in (frozenset(), others):
        scope = Scope(tiers=ALL_TIERS, ehr_ids=ehr_ids)
        with pytest.raises(EhrAccessError):
            await case.retriever.retrieve(case.request, scope)


async def check_other_modes_are_refused(case: RetrieverCase) -> None:
    """A request for another mode raises ``ValueError``; no result carries a borrowed label."""
    for mode in get_args(RetrievalMode):
        if mode == case.retriever.mode:
            continue
        req = _with(case.request, mode=mode, ablations=frozenset())
        with pytest.raises(ValueError, match="mode"):
            await case.retriever.retrieve(req, full_scope(case))


# --- the suite -----------------------------------------------------------------


class RetrieverSuite:
    """The conformance tests. See the module docstring for how to use them."""

    pytestmark = pytest.mark.anyio

    @pytest.fixture
    def anyio_backend(self) -> str:
        return "asyncio"

    async def test_the_retriever_is_a_retriever(self, case: RetrieverCase) -> None:
        check_is_a_retriever(case.retriever)

    async def test_the_example_reaches_every_tier(self, case: RetrieverCase) -> None:
        await check_example_reaches_every_tier(case)

    async def test_the_result_answers_the_request(self, case: RetrieverCase) -> None:
        await check_result_answers_the_request(case)

    async def test_tier_statuses_follow_scope_and_request(self, case: RetrieverCase) -> None:
        await check_tier_statuses(case)

    async def test_items_are_true_to_the_data(self, case: RetrieverCase) -> None:
        await check_items_are_true_to_the_data(case)

    async def test_entry_items_answer_the_request(self, case: RetrieverCase) -> None:
        await check_entry_items_answer_the_request(case)

    async def test_each_tier_is_bounded(self, case: RetrieverCase) -> None:
        await check_each_tier_is_bounded(case)

    async def test_the_same_request_gives_the_same_result(self, case: RetrieverCase) -> None:
        await check_deterministic(case)

    async def test_withheld_tier2_reveals_nothing(self, case: RetrieverCase) -> None:
        await check_withheld_tier2_reveals_nothing(case)

    async def test_an_ehr_outside_the_scope_is_refused(self, case: RetrieverCase) -> None:
        await check_ehr_outside_the_scope_is_refused(case)

    async def test_other_modes_are_refused(self, case: RetrieverCase) -> None:
        await check_other_modes_are_refused(case)
