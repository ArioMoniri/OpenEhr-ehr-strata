"""Three small retrievers and a corpus for the conformance suite.

``FakeTieredRetriever`` enters at Tier 0 and follows the corpus's edges into
Tier 1 and then Tier 2, as the tiered mode does (#37). ``FakeFlatRetriever``
searches every tier alike and follows no edge, as the flat vector baseline
does (#35); ``FakeFlatAqlRetriever`` does the same as the flat AQL baseline
(#36), without an index. All score by counting the words of the question in
an item's text, which is enough for the contract; they are test doubles, not
the modes. Running all three through one suite shows that the suite, and so
the contract, favours none.

Nothing here is patient data: the texts are placeholder phrases, the codes
are in a ``local`` terminology and the EHRs are fixed test UUIDs.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from uuid import UUID

from ehr_strata.contracts import (
    Band,
    CanonicalRecord,
    ContextItem,
    Edge,
    EdgeType,
    IndexNotReadyError,
    IndexVersion,
    LayeredContext,
    QuantityPredicate,
    RetrievalMode,
    RetrievalRequest,
    Scope,
    StructuredFilter,
    Tier,
    TierPlan,
    plan_tiers,
)
from support.index_examples import (
    AS_OF,
    EHR_A,
    EHR_B,
    coded,
    make_assignment,
    make_record,
    quantity,
)
from support.retriever_suite import RetrievalCorpus

EHR_C = UUID("33333333-3333-4333-8333-333333333333")

WATERMARK = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
OLD = datetime(2019, 3, 1, 8, 0, tzinfo=UTC)
TROPONIN = coded("trop", path="/data/events[at0002]/data/items[at0001]")


def words(text: str) -> set[str]:
    """Split ``text`` into lower-case words of letters and digits."""
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class FakeTieredRetriever:
    """Enters at Tier 0 by the words of the question, then follows edges downwards.

    The methods are small so that the broken retrievers of the contract
    tests can each override one.
    """

    mode: RetrievalMode = "tiered"

    def __init__(self, corpus: RetrievalCorpus) -> None:
        """Serve ``corpus``."""
        self.corpus = corpus

    # --- steps -------------------------------------------------------------

    def plan(self, req: RetrievalRequest, scope: Scope) -> TierPlan:
        """Return the tier statuses; raises for another EHR."""
        return plan_tiers(req, scope)

    def visible(self, record: CanonicalRecord, scope: Scope) -> frozenset[Tier]:
        """Return the record's tiers within the scope; empty if its EHR is outside it."""
        if record.provenance.ehr_id not in scope.ehr_ids:
            return frozenset()
        return self.corpus.assignments[record.record_id].tiers & scope.tiers

    def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
        """Count the question's words in the record's text."""
        return float(len(words(req.question) & words(self.corpus.texts[record.record_id])))

    def past_allowed(self, req: RetrievalRequest) -> bool:
        """ADR-0013: the past band is an entry point only for filters and primacy."""
        primacy = req.time.primacy > 0 and "no_time" not in req.ablations
        return bool(req.filters) or primacy

    def is_entry_candidate(
        self, req: RetrievalRequest, record: CanonicalRecord, tier: Tier, scope: Scope
    ) -> bool:
        """A record of the requested EHR in ``tier``, matching the question and every filter."""
        assignment = self.corpus.assignments[record.record_id]
        if record.provenance.ehr_id != req.ehr_id or tier not in self.visible(record, scope):
            return False
        if tier == 0 and assignment.band == "past" and not self.past_allowed(req):
            return False
        return self.score(req, record) > 0 and all(f.matches(record) for f in req.filters)

    def entry_tiers(self, plan: TierPlan) -> tuple[Tier, ...]:
        """The tiered mode enters at Tier 0 only."""
        return tuple(t for t in plan.searched if t == 0)

    def follows_edges(self, req: RetrievalRequest) -> bool:
        """Whether to expand along edges."""
        return "no_links" not in req.ablations

    def item(
        self,
        record: CanonicalRecord,
        scope: Scope,
        score: float,
        reached_by: Iterable[Edge] = (),
    ) -> ContextItem:
        """Build the item for ``record`` as the caller's scope shows it."""
        assignment = self.corpus.assignments[record.record_id]
        tiers = self.visible(record, scope)
        band: Band | None = assignment.band if 0 in tiers else None
        return ContextItem(
            record_id=record.record_id,
            tiers=tiers,
            band=band,
            text=self.corpus.texts[record.record_id],
            codes=record.codes,
            quantities=record.quantities,
            entry_time=record.entry_time,
            score=score,
            reached_by=tuple(sorted(reached_by, key=lambda e: (e.src_record_id, e.edge_type))),
            rules_fired=assignment.rules_fired,
            provenance=record.provenance,
        )

    def ordered(self, items: Iterable[ContextItem], k: int) -> tuple[ContextItem, ...]:
        """Rank ``items`` and keep the first ``k``."""
        return tuple(sorted(items, key=lambda i: (-i.score, i.record_id))[:k])

    def index_version(self, req: RetrievalRequest) -> IndexVersion:
        """The index's version; an index that was never ingested is refused."""
        if self.corpus.index_version is None:
            raise IndexNotReadyError("the index has never been ingested")
        return self.corpus.index_version

    def as_of(self, req: RetrievalRequest, version: IndexVersion) -> datetime:
        """The reference instant of the result."""
        return req.as_of or version.as_of

    # --- the Protocol ------------------------------------------------------

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        """Answer ``req`` within ``scope``."""
        if req.mode != self.mode:
            raise ValueError(f"this retriever implements mode {self.mode!r}, not {req.mode!r}")
        plan = self.plan(req, scope)
        version = self.index_version(req)
        lists: dict[Tier, tuple[ContextItem, ...]] = {0: (), 1: (), 2: ()}
        placed: set[str] = set()
        for tier in self.entry_tiers(plan):
            candidates = [
                self.item(r, scope, self.score(req, r))
                for r in self.corpus.records
                if r.record_id not in placed and self.is_entry_candidate(req, r, tier, scope)
            ]
            lists[tier] = self.ordered(candidates, req.k_per_tier)
            placed |= {i.record_id for i in lists[tier]}
        if self.follows_edges(req):
            for tier in (t for t in plan.searched if t > 0):
                lists[tier] = self.expand(req, scope, tier, placed)
                placed |= {i.record_id for i in lists[tier]}
        return LayeredContext(
            ehr_id=req.ehr_id,
            mode=req.mode,
            as_of=self.as_of(req, version),
            tier0=lists[0],
            tier1=lists[1],
            tier2=lists[2],
            searched_tiers=plan.searched,
            withheld_tiers=plan.withheld,
            not_requested_tiers=plan.not_requested,
            ablations=req.ablations,
            index_version=version,
        )

    def expand(
        self, req: RetrievalRequest, scope: Scope, tier: Tier, placed: set[str]
    ) -> tuple[ContextItem, ...]:
        """Follow edges from placed items to records in ``tier``, hop by hop.

        Each hop starts from the items placed so far, those of earlier hops
        included, and stops when ``k_per_tier`` items are placed or no edge
        leads further. An item's score is the sum of the weights of the edges
        that reached it.
        """
        sources = set(placed)
        items: list[ContextItem] = []
        while len(items) < req.k_per_tier:
            new: dict[str, list[Edge]] = {}
            for edge in self.corpus.edges:
                dst = edge.dst_record_id
                if edge.src_record_id not in sources or dst in sources:
                    continue
                if tier in self.visible(self.corpus.record(dst), scope):
                    new.setdefault(dst, []).append(edge)
            if not new:
                break
            hop = [
                self.item(self.corpus.record(dst), scope, sum(e.weight for e in edges), edges)
                for dst, edges in new.items()
            ]
            kept = self.ordered(hop, req.k_per_tier - len(items))
            items.extend(kept)
            sources |= {i.record_id for i in kept}
        return self.ordered(items, req.k_per_tier)


class FakeFlatRetriever(FakeTieredRetriever):
    """Searches every tier alike by the words of the question; follows no edge.

    An item goes to the list of the lowest searched tier it is in.
    """

    mode: RetrievalMode = "flat_vector"

    def entry_tiers(self, plan: TierPlan) -> tuple[Tier, ...]:
        """Every searched tier is an entry tier."""
        return plan.searched

    def follows_edges(self, req: RetrievalRequest) -> bool:
        """The flat modes follow no edge."""
        return False


class FakeFlatAqlRetriever(FakeFlatRetriever):
    """The flat retriever as ``flat_aql`` behaves: no index, its own assignment instant.

    It is configured with the instant it assigns tiers at when the request
    gives none; the harness sets it to the index's ``as_of``, and it never
    reads the clock. As a fake it takes the corpus's assignments as they
    are. It does no semantic search, so the past band may be an entry point.
    """

    mode: RetrievalMode = "flat_aql"

    def __init__(self, corpus: RetrievalCorpus, *, rules_version: str, as_of: datetime) -> None:
        """Serve ``corpus``, assigning tiers with ``rules_version`` at ``as_of`` by default."""
        super().__init__(corpus)
        self.rules_version = rules_version
        self.assignment_instant = as_of

    def past_allowed(self, req: RetrievalRequest) -> bool:
        """No semantic search: the past band is an entry point like any other."""
        return True

    def index_version(self, req: RetrievalRequest) -> IndexVersion:
        """The rule file and instant tiers are assigned with; no index is read."""
        return IndexVersion(
            rules_version=self.rules_version,
            as_of=req.as_of or self.assignment_instant,
            embedding_model_id=None,
            fts_config=None,
            ingestion_watermark=None,
        )


# --- the standard corpus ---------------------------------------------------------


def _edge(src: CanonicalRecord, dst: CanonicalRecord, edge_type: EdgeType, **evidence: str) -> Edge:
    return Edge(
        src_record_id=src.record_id,
        dst_record_id=dst.record_id,
        edge_type=edge_type,
        source=f"fake_{edge_type}",
        evidence=evidence,
        weight=1.0,
    )


def _both(src: CanonicalRecord, dst: CanonicalRecord, code: str) -> list[Edge]:
    return [
        _edge(src, dst, "shared_code", code=f"local:{code}"),
        _edge(dst, src, "shared_code", code=f"local:{code}"),
    ]


def standard_corpus() -> RetrievalCorpus:
    """Return fifteen records of three EHRs in every tier and band, with edges between them.

    EHR A is the patient, EHRs B and C relatives. Question words "chest pain" match
    records 1, 2, 3 (Tier 0, past band), 4 (Tiers 0 and 1), 5 (Tier 1), 7
    (Tier 2), 9 (unassigned) and 10 (Tier 0 of EHR B).
    Edges: shared code x1 between 1 and 5 and between 1 and 7, shared code
    x3 between 4 and 6, ``condition_to_family_history`` from 5 to 7 and
    ``patient_to_relative`` from 7 to 8 (EHR B, Tier 2).

    Two traps for leaks: record 11 (Tier 1) is linked only to the Tier 2
    record 7 (shared code x4), and record 13 (Tier 1, EHR A) only to record
    12 (Tier 1, EHR B, shared code x5), which is linked to record 1 (x1). A
    retriever that follows edges through Tier 2, or through an EHR outside
    the scope, reaches them where it must not. Record 15 (Tier 1, EHR A) is
    linked only to record 14 (Tier 1, EHR C, shared code x6), which is linked
    to record 1 (x1): the same trap for a scope of EHRs A and B.
    """
    x1, x2, x3 = coded("x1"), coded("x2"), coded("x3")
    layout: list[tuple[int, set[Tier], Band | None, str, dict[str, object]]] = [
        (
            1,
            {0},
            None,
            "chest pain at rest, troponin raised",
            {
                "codes": [x1],
                "quantities": [quantity(52.0, "ng/L", name="Troponin", code=TROPONIN)],
            },
        ),
        (2, {0}, None, "chest pain on exertion, ECG normal", {"codes": [x2]}),
        (
            3,
            {0},
            "past",
            "chest pain episode, earlier admission",
            {
                "codes": [x1],
                "entry_time": OLD,
                "quantities": [quantity(30.0, "ng/L", name="Troponin", code=TROPONIN)],
            },
        ),
        (
            4,
            {0, 1},
            None,
            "chest pain with glucose raised, diabetes flare",
            {
                "codes": [x3],
                "quantities": [quantity(11.0, "mmol/L", name="Glucose")],
            },
        ),
        (5, {1}, None, "ischaemic heart disease with chest pain", {"codes": [x1]}),
        (6, {1}, None, "metformin long-term", {"codes": [x3]}),
        (7, {2}, None, "family history of chest pain and heart disease", {"codes": [x1]}),
        (8, {2}, None, "relative: variant result recorded", {"ehr_id": EHR_B}),
        (9, set(), None, "chest pain, unassigned entry", {"codes": [x1]}),
        (10, {0}, None, "chest pain in another record", {"ehr_id": EHR_B, "codes": [x1]}),
        (11, {1}, None, "beta blocker, long-term", {"codes": [coded("x4")]}),
        (12, {1}, None, "relative: clinic letter", {"ehr_id": EHR_B, "codes": [x1]}),
        (13, {1}, None, "statin, long-term", {"codes": [coded("x5")]}),
        (14, {1}, None, "relative: discharge letter", {"ehr_id": EHR_C, "codes": [x1]}),
        (15, {1}, None, "aspirin, long-term", {"codes": [coded("x6")]}),
    ]
    records: dict[int, CanonicalRecord] = {}
    assignments = {}
    texts = {}
    for n, tiers, band, text, extra in layout:
        record = make_record(n, **extra)  # type: ignore[arg-type]
        records[n] = record
        assignments[record.record_id] = make_assignment(record, tiers, band=band)
        texts[record.record_id] = text
    r = records
    edges = [
        *_both(r[1], r[5], "x1"),
        *_both(r[1], r[7], "x1"),
        *_both(r[4], r[6], "x3"),
        _edge(r[5], r[7], "condition_to_family_history", condition="local:x1"),
        _edge(r[7], r[8], "patient_to_relative", relationship="local:sibling"),
        *_both(r[7], r[11], "x4"),
        *_both(r[1], r[12], "x1"),
        *_both(r[12], r[13], "x5"),
        *_both(r[1], r[14], "x1"),
        *_both(r[14], r[15], "x6"),
    ]
    return RetrievalCorpus(
        records=tuple(records.values()),
        assignments=assignments,
        texts=texts,
        edges=tuple(edges),
        index_version=IndexVersion(
            rules_version="test-0",
            as_of=AS_OF,
            embedding_model_id="fake-model",
            fts_config="simple",
            ingestion_watermark=WATERMARK,
        ),
    )


def standard_request(mode: RetrievalMode = "tiered") -> RetrievalRequest:
    """The example question for EHR A: "chest pain"."""
    return RetrievalRequest(ehr_id=EHR_A, question="chest pain", mode=mode)


def standard_filtered_request(mode: RetrievalMode = "tiered") -> RetrievalRequest:
    """The example question with a numeric filter: troponin above 40 ng/L."""
    troponin = QuantityPredicate(code=TROPONIN, operator=">", magnitude=40.0, units="ng/L")
    return RetrievalRequest(
        ehr_id=EHR_A,
        question="chest pain",
        mode=mode,
        filters=(StructuredFilter(quantity=troponin),),
    )


__all__ = [
    "EHR_A",
    "EHR_B",
    "EHR_C",
    "FakeFlatAqlRetriever",
    "FakeFlatRetriever",
    "FakeTieredRetriever",
    "standard_corpus",
    "standard_filtered_request",
    "standard_request",
]
