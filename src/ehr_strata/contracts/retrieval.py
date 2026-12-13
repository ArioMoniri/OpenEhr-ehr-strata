"""The retrieval contract: request, scope, result and the ``Retriever`` Protocol.

``TimeWeighting``, ``RetrievalRequest``, ``ContextItem``, ``LayeredContext``
and ``Retriever`` are the contract of ``docs/SPEC.md`` section 7. The spec
names ``Scope`` and ``IndexVersion`` without defining them; they are defined
here. What the spec leaves open is decided in ADR-0022;
``tests/contract/test_retrieval_contract.py`` pins the shape, and
``tests/support/retriever_suite.py`` is the conformance suite every
retriever passes, whatever its mode.

The filter models are not defined again: ``StructuredFilter`` and
``QuantityPredicate`` come from ``ehr_strata.contracts.index`` (ADR-0017),
``Edge`` and ``EdgeType`` likewise, ``Provenance``, ``Coded`` and
``Quantity`` from the record contract and ``Tier`` and ``Band`` from the
tier contract.

Retrieval supports reading a record; it does not interpret it (project rule
4). Nothing in these models states a diagnosis, a recommendation, a risk or
a cause. ``ContextItem.score`` is a ranking signal and nothing else.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Final, Literal, NamedTuple, Protocol, Self, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator

from ehr_strata.contracts.index import Edge, EdgeType, QuantityPredicate, StructuredFilter
from ehr_strata.contracts.links import HEREDITARY_EDGE_TYPES
from ehr_strata.contracts.records import Coded, Provenance, Quantity, ensure_aware
from ehr_strata.contracts.tiers import Band, Tier

__all__ = [
    "ABLATIONS_OF_THE_TIERED_MODE",
    "K_PER_TIER_MAX",
    "TIERS",
    "Ablation",
    "ContextItem",
    "Edge",
    "EdgeType",
    "EhrAccessError",
    "IndexNotReadyError",
    "IndexVersion",
    "LayeredContext",
    "QuantityPredicate",
    "RetrievalMode",
    "RetrievalRequest",
    "Retriever",
    "Scope",
    "StructuredFilter",
    "TierPlan",
    "TierStatus",
    "TimeWeighting",
    "plan_tiers",
]

RetrievalMode = Literal["tiered", "flat_aql", "flat_vector"]
"""The three modes behind one interface (SPEC section 1). The two flat modes
are the baselines of the evaluation."""

Ablation = Literal["no_links", "no_time", "no_tier2"]

TierStatus = Literal["searched", "withheld", "not_requested"]
"""What happened to one tier in one retrieval.

``withheld``: the caller's scope does not allow the tier. ``not_requested``:
the scope allows it, but the request left it out (``max_tier`` or the
``no_tier2`` ablation). ``searched``: the tier was searched; an empty list
then means that nothing was found."""

TIERS: Final[tuple[Tier, ...]] = (0, 1, 2)

ABLATIONS_OF_THE_TIERED_MODE: Final[frozenset[Ablation]] = frozenset({"no_links", "no_time"})
"""Ablations that switch off part of the tiered mode. The flat modes neither
follow edges nor weight time, so a flat request that names one is refused
rather than run unchanged under a misleading label. ``no_tier2`` is allowed
in every mode: it changes which tiers are searched, which every mode has."""

K_PER_TIER_MAX: Final[int] = 100
"""Upper bound on ``RetrievalRequest.k_per_tier``. Output is bounded (SPEC
section 7, MCP); 100 is ten times the default and above every cut-off the
evaluation reports (recall@10, nDCG@10)."""


class IndexNotReadyError(RuntimeError):
    """The index has never been ingested: it has no rules version, ``as_of`` or watermark.

    A retriever over the index raises this instead of answering, so that an
    empty result never stands for an index that holds nothing yet.
    """


class EhrAccessError(PermissionError):
    """The request names an EHR that the caller's scope does not include.

    Raised instead of returning an empty result, as ``TierAccessError`` is
    for tiers: a REST or MCP caller gets 403, never an empty context.
    """


def _no_bool_or_float(value: object) -> None:
    # Lax validation takes True as tier 1 and 1.0 as tier 1 (True == 1 in
    # Python); a tier from a client must be an integer.
    if isinstance(value, bool | float):
        raise ValueError(f"a tier is one of the integers 0, 1 or 2, not {value!r}")


def _tier_members(value: object) -> object:
    """Check the members of a set of tiers before Pydantic coerces them."""
    if isinstance(value, str | bytes | Mapping) or not isinstance(value, Iterable):
        return value
    members = list(value)
    for member in members:
        _no_bool_or_float(member)
    return members


def _optional_aware(value: datetime | None) -> datetime | None:
    return None if value is None else ensure_aware(value)


def _edge_identity(edge: Edge) -> tuple[object, ...]:
    """What identifies an edge, as in the store: everything but its weight."""
    return (
        edge.src_record_id,
        edge.dst_record_id,
        edge.edge_type,
        edge.source,
        tuple(sorted(edge.evidence.items())),
    )


class TimeWeighting(BaseModel, frozen=True, extra="forbid"):
    """How entry time contributes to the ranking (issue 34).

    The weights are ranking signals: they order items, they say nothing about
    what an item means clinically.
    """

    recency: float = Field(default=1.0, ge=0, strict=True, allow_inf_nan=False)
    """Weight of an exponential decay towards the reference instant."""
    primacy: float = Field(default=0.0, ge=0, strict=True, allow_inf_nan=False)
    """Weight favouring the earliest events. Above zero, a mode may enter at
    the ``past`` band of Tier 0 (ADR-0013)."""
    half_life_days: float = Field(default=30.0, gt=0, strict=True, allow_inf_nan=False)
    """Half-life of the recency decay, in days."""


class Scope(BaseModel, frozen=True, extra="forbid"):
    """What a caller may read: tiers and EHRs. Set by the service, never by the request.

    A bearer token maps to one scope (SPEC section 7, REST). The scope is a
    separate argument of ``Retriever.retrieve``, not a field of the request,
    so that a client cannot widen its own access by what it sends.
    """

    tiers: frozenset[Tier]
    """Tiers the caller may read. A tier outside it is withheld, not searched."""
    ehr_ids: frozenset[UUID]
    """EHRs the caller may read. The requested EHR must be among them
    (``EhrAccessError`` otherwise), and so must the EHR of every item reached
    through an edge, such as a relative's (ADR-0012)."""

    _tiers_are_integers = field_validator("tiers", mode="before")(_tier_members)

    @field_serializer("tiers")
    def _tiers_in_order(self, value: frozenset[Tier]) -> list[Tier]:
        return sorted(value)

    @field_serializer("ehr_ids")
    def _ehr_ids_in_order(self, value: frozenset[UUID]) -> list[UUID]:
        return sorted(value)


class RetrievalRequest(BaseModel, frozen=True, extra="forbid"):
    """One question about one EHR. The body of ``POST /v1/context``.

    ``question`` is natural language. It is never parsed for comparisons:
    numbers are compared only through ``filters`` (project rule 5). How a mode
    searches with the question (semantic, lexical or both, fused) is the
    mode's own decision and is documented with it.
    """

    ehr_id: UUID
    question: str = Field(min_length=1)
    mode: RetrievalMode = "tiered"
    filters: tuple[StructuredFilter, ...] = ()
    """Every filter must match every entry item (an item with an empty
    ``reached_by``). Items reached through edges are context for the entry
    items and are not filtered."""
    time: TimeWeighting = TimeWeighting()
    max_tier: Tier = 2
    """Tiers above this one are not requested."""
    k_per_tier: int = Field(default=10, ge=1, le=K_PER_TIER_MAX, strict=True)
    """Upper bound on the number of items in each of the three tiers."""
    as_of: datetime | None = None
    """Reference instant of the time weighting. ``None`` means the instant
    the index memberships were computed for (``IndexVersion.as_of``).
    Memberships are not recomputed at query time (ADR-0013)."""
    ablations: frozenset[Ablation] = frozenset()

    _aware = field_validator("as_of")(_optional_aware)

    @field_validator("max_tier", mode="before")
    @classmethod
    def _max_tier_not_bool(cls, value: object) -> object:
        _no_bool_or_float(value)
        return value

    @field_validator("question")
    @classmethod
    def _question_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question is blank")
        return value

    @model_validator(mode="after")
    def _ablations_fit_the_mode(self) -> Self:
        tiered_only = self.ablations & ABLATIONS_OF_THE_TIERED_MODE
        if tiered_only and self.mode != "tiered":
            raise ValueError(
                f"ablations {sorted(tiered_only)} switch off part of the tiered mode; "
                f"mode {self.mode!r} has no such part"
            )
        return self

    @field_serializer("ablations")
    def _ablations_in_order(self, value: frozenset[Ablation]) -> list[Ablation]:
        return sorted(value)


class TierPlan(NamedTuple):
    """The status of each tier for one request and one scope; see ``plan_tiers``."""

    searched: tuple[Tier, ...]
    withheld: tuple[Tier, ...]
    not_requested: tuple[Tier, ...]


def plan_tiers(req: RetrievalRequest, scope: Scope) -> TierPlan:
    """Return which tiers a retrieval searches, withholds and leaves out.

    Every mode uses this one rule, so that results of different modes are
    comparable. A tier the scope does not allow is withheld, whatever the
    request says. Of the others, a tier above ``req.max_tier``, and Tier 2
    under the ``no_tier2`` ablation, is not requested. The rest are
    searched. Each tuple is in ascending order and the three partition
    ``TIERS``.

    Raises:
        EhrAccessError: if ``req.ehr_id`` is not in ``scope.ehr_ids``.
    """
    if req.ehr_id not in scope.ehr_ids:
        raise EhrAccessError(f"the caller's scope does not include EHR {req.ehr_id}")
    withheld = tuple(t for t in TIERS if t not in scope.tiers)
    not_requested = tuple(
        t
        for t in TIERS
        if t in scope.tiers and (t > req.max_tier or (t == 2 and "no_tier2" in req.ablations))
    )
    searched = tuple(t for t in TIERS if t not in withheld and t not in not_requested)
    return TierPlan(searched=searched, withheld=withheld, not_requested=not_requested)


class ContextItem(BaseModel, frozen=True, extra="forbid", revalidate_instances="always"):
    """One record in a result, with where it came from and how it was reached.

    ``provenance`` is required: an item without it cannot be constructed
    (invariant I2). Every field is required, so nothing is filled in by a
    default.
    """

    record_id: str = Field(min_length=1)
    tiers: frozenset[Tier]
    """The tiers the record is in, as far as the caller's scope shows them.
    Never empty. Tier 2 only ever alone (ADR-0016)."""
    band: Band | None
    """The Tier 0 band; set if and only if 0 is in ``tiers`` (ADR-0013)."""
    text: str
    codes: tuple[Coded, ...]
    quantities: tuple[Quantity, ...]
    entry_time: datetime | None
    score: float = Field(strict=True, allow_inf_nan=False)
    """Ranking signal, higher first. Comparable between the items of one
    result only. It is not a probability, a relevance judgement or a risk,
    and means nothing outside the ranking."""
    reached_by: tuple[Edge, ...]
    """The edges from other items of the same result that led to this one,
    each with its evidence. Empty for an entry item, which was found by the
    question and the filters themselves."""
    rules_fired: tuple[str, ...]
    """Why the record is in its tiers: rule IDs from the rule file."""
    provenance: Provenance
    """Composition UID and entry path in the CDR. Never optional."""

    _tiers_are_integers = field_validator("tiers", mode="before")(_tier_members)
    _aware = field_validator("entry_time")(_optional_aware)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.tiers:
            raise ValueError("an item is in at least one tier")
        if 2 in self.tiers and len(self.tiers) > 1:
            raise ValueError("a record in Tier 2 is in Tier 2 only (ADR-0016)")
        if (0 in self.tiers) != (self.band is not None):
            raise ValueError("band is set if and only if tier 0 is a member")
        seen: set[tuple[object, ...]] = set()
        for edge in self.reached_by:
            if edge.dst_record_id != self.record_id:
                raise ValueError(f"reached_by holds an edge to {edge.dst_record_id}, not this item")
            if edge.src_record_id == self.record_id:
                raise ValueError("reached_by holds an edge from the item to itself")
            identity = _edge_identity(edge)
            if identity in seen:
                raise ValueError("reached_by holds the same edge twice")
            seen.add(identity)
        return self

    @property
    def is_entry(self) -> bool:
        """Whether the item was found directly rather than reached through an edge."""
        return not self.reached_by

    @field_serializer("tiers")
    def _tiers_in_order(self, value: frozenset[Tier]) -> list[Tier]:
        return sorted(value)


class IndexVersion(BaseModel, frozen=True, extra="forbid"):
    """What a result was computed from, so that two results can be compared."""

    rules_version: str = Field(min_length=1)
    """Version of the rule file every item's tiers were computed with."""
    as_of: datetime
    """The instant the tier memberships were computed for (ADR-0013). For
    ``flat_aql``, which assigns tiers itself, the request's ``as_of`` or the
    instant the retriever was configured with; never the clock."""
    embedding_model_id: str | None = Field(min_length=1)
    """Model of the index's embeddings (``public.meta``). ``None`` for
    ``flat_aql`` and only there: it does not read the index."""
    fts_config: str | None = Field(min_length=1)
    """Text search configuration of the index (``public.meta``). ``None``
    for ``flat_aql`` and only there."""
    ingestion_watermark: datetime | None
    """Commit time of the last composition ingested (``public.meta``).
    ``None`` for ``flat_aql`` and only there: an index that was never
    ingested is refused with ``IndexNotReadyError``."""

    _aware = field_validator("as_of")(ensure_aware)
    _aware_watermark = field_validator("ingestion_watermark")(_optional_aware)


class LayeredContext(BaseModel, frozen=True, extra="forbid", revalidate_instances="always"):
    """The result of one retrieval: items by tier, and what happened to each tier.

    Every tier is named in exactly one of ``searched_tiers``,
    ``withheld_tiers`` and ``not_requested_tiers``, so "not allowed", "not
    asked for" and "nothing found" (searched, no item) are told apart. A
    withheld tier reports nothing at all: no item, no count, no edge to or
    from it (project rule 6). A tier that was not searched has no items.

    Within each tier the items are in ranking order (score descending, then
    record ID). An item appears once in the whole result, in the list of
    one of its tiers. Every edge in ``reached_by`` starts at another item of
    the result, and every item that was reached can be followed back to an
    entry item. Entry items belong to the requested EHR.
    """

    ehr_id: UUID
    mode: RetrievalMode
    as_of: datetime
    """Reference instant of the time weighting: the request's ``as_of``, or
    ``index_version.as_of`` when the request gave none."""
    tier0: tuple[ContextItem, ...]
    tier1: tuple[ContextItem, ...]
    tier2: tuple[ContextItem, ...]
    searched_tiers: tuple[Tier, ...]
    withheld_tiers: tuple[Tier, ...]
    """Tiers the caller's scope did not allow."""
    not_requested_tiers: tuple[Tier, ...]
    """Tiers the scope allows but the request left out."""
    ablations: frozenset[Ablation]
    """The ablations that were applied: the request's."""
    index_version: IndexVersion
    """What the result was computed from. Global metadata: it describes the
    whole index (the watermark depends on every composition ingested), so
    it is the one part of a result that is not required to be the same
    whether or not Tier 2 holds anything."""

    _aware = field_validator("as_of")(ensure_aware)
    _statuses_are_integers = field_validator(
        "searched_tiers", "withheld_tiers", "not_requested_tiers", mode="before"
    )(_tier_members)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        self._check_statuses()
        self._check_placement()
        self._check_order()
        self._check_paths()
        self._check_ablations()
        self._check_index_version()
        return self

    def _check_ablations(self) -> None:
        tiered_only = self.ablations & ABLATIONS_OF_THE_TIERED_MODE
        if tiered_only and self.mode != "tiered":
            raise ValueError(f"ablations {sorted(tiered_only)} exist only in the tiered mode")
        if "no_tier2" in self.ablations and 2 in self.searched_tiers:
            raise ValueError("Tier 2 was searched under the no_tier2 ablation")

    def _check_index_version(self) -> None:
        version = self.index_version
        index_fields = (version.embedding_model_id, version.fts_config, version.ingestion_watermark)
        if self.mode == "flat_aql":
            if any(value is not None for value in index_fields):
                raise ValueError(
                    "flat_aql reads no index; it names no model, configuration or watermark"
                )
        elif any(value is None for value in index_fields):
            raise ValueError(
                f"mode {self.mode!r} reads the index: it names its embedding model, "
                "text search configuration and ingestion watermark"
            )

    @field_serializer("ablations")
    def _ablations_in_order(self, value: frozenset[Ablation]) -> list[Ablation]:
        return sorted(value)

    def _check_statuses(self) -> None:
        named: list[Tier] = []
        for field in ("searched_tiers", "withheld_tiers", "not_requested_tiers"):
            tiers: tuple[Tier, ...] = getattr(self, field)
            if list(tiers) != sorted(set(tiers)):
                raise ValueError(f"{field} must be ascending, without repeats")
            named.extend(tiers)
        if sorted(named) != list(TIERS):
            raise ValueError(
                "every tier is named exactly once in searched_tiers, withheld_tiers "
                "and not_requested_tiers"
            )

    def _check_placement(self) -> None:
        seen: set[str] = set()
        for tier in TIERS:
            items = self.in_tier(tier)
            if items and tier not in self.searched_tiers:
                raise ValueError(f"items in tier {tier}, which was not searched")
            for item in items:
                if tier not in item.tiers:
                    raise ValueError(f"item {item.record_id} in tier{tier} is not in tier {tier}")
                if item.tiers & set(self.withheld_tiers):
                    raise ValueError(f"item {item.record_id} names a withheld tier")
                if item.record_id in seen:
                    raise ValueError(f"item {item.record_id} appears more than once")
                seen.add(item.record_id)

    def _check_order(self) -> None:
        for tier in TIERS:
            keys = [(-item.score, item.record_id) for item in self.in_tier(tier)]
            if keys != sorted(keys):
                raise ValueError(f"tier{tier} is not ordered by score, then record ID")

    def _check_paths(self) -> None:
        items = {item.record_id: item for item in self.ranked()}
        for item in items.values():
            if item.is_entry and item.provenance.ehr_id != self.ehr_id:
                raise ValueError(f"entry item {item.record_id} belongs to another EHR")
            for edge in item.reached_by:
                source = items.get(edge.src_record_id)
                if source is None:
                    raise ValueError(
                        f"item {item.record_id} was reached from {edge.src_record_id}, "
                        "which is not in the result"
                    )
                if edge.edge_type in HEREDITARY_EDGE_TYPES and 2 not in source.tiers | item.tiers:
                    raise ValueError(
                        f"{edge.edge_type} edge to {item.record_id} has no end in Tier 2"
                    )
        grounded = {key for key, item in items.items() if item.is_entry}
        changed = True
        while changed:
            changed = False
            for key, item in items.items():
                if key not in grounded and any(
                    e.src_record_id in grounded for e in item.reached_by
                ):
                    grounded.add(key)
                    changed = True
        stranded = sorted(set(items) - grounded)
        if stranded:
            raise ValueError(f"items not reachable from an entry item: {stranded}")

    def in_tier(self, tier: Tier) -> tuple[ContextItem, ...]:
        """Return the items listed under ``tier``."""
        match tier:
            case 0:
                return self.tier0
            case 1:
                return self.tier1
            case 2:
                return self.tier2
        raise ValueError(f"not a tier: {tier!r}")

    def status(self, tier: Tier) -> TierStatus:
        """Return whether ``tier`` was searched, withheld or not requested."""
        if tier in self.searched_tiers:
            return "searched"
        if tier in self.withheld_tiers:
            return "withheld"
        if tier in self.not_requested_tiers:
            return "not_requested"
        raise ValueError(f"not a tier: {tier!r}")

    def ranked(self) -> tuple[ContextItem, ...]:
        """Return every item of the result in one ranking: score descending, then record ID.

        This is how the evaluation reads a result of any mode (recall@k,
        nDCG@k), so that the three modes are measured the same way.
        """
        items = [*self.tier0, *self.tier1, *self.tier2]
        return tuple(sorted(items, key=lambda item: (-item.score, item.record_id)))


@runtime_checkable
class Retriever(Protocol):
    """Answers a ``RetrievalRequest`` within a caller's ``Scope``. One per mode.

    What every retriever guarantees, beyond the types (ADR-0022), whatever
    its mode:

    * it answers only requests of its own ``mode`` and raises ``ValueError``
      for another, so a result is never labelled with a mode that did not
      produce it. The result's ``mode`` and ``ablations`` are the request's;
    * it raises ``EhrAccessError`` if the requested EHR is not in the scope,
      and ``IndexNotReadyError`` over an index that was never ingested;
    * the result's tier statuses are ``plan_tiers(req, scope)``; nothing is
      read from a withheld tier, and without the Tier 2 scope the result,
      ``index_version`` aside, is the same whether or not Tier 2 holds
      anything: no item, count, score, order, budget or edge depends on it;
    * likewise no edge is followed through, and nothing depends on, a record
      of an EHR outside the scope;
    * every item is a stored record with at least one tier; its provenance,
      text, codes, quantities, entry time and rule trace are the record's,
      its ``tiers`` are the record's tiers within the scope, and its EHR is in
      the scope;
    * every entry item matches every filter of the request. Except in
      ``flat_aql``, which does no semantic search, an entry item is of the
      ``past`` band of Tier 0 only if the request has a filter or a primacy
      weight above zero (ADR-0013);
    * in the flat modes every item is an entry item;
    * each tier holds at most ``req.k_per_tier`` items;
    * the same request, scope and data give the same result; the result is
      built through validation (never ``model_construct`` or
      ``model_copy(update=...)``), so validating it again changes nothing.

    ``isinstance(obj, Retriever)`` checks only that both members exist.
    """

    mode: RetrievalMode
    """The one mode this retriever implements."""

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        """Return the layered context for ``req`` as far as ``scope`` allows.

        Raises:
            EhrAccessError: if ``req.ehr_id`` is not in ``scope.ehr_ids``.
            ValueError: if ``req.mode`` is not this retriever's mode.
            IndexNotReadyError: if the retriever reads an index that was
                never ingested.
        """
        ...
