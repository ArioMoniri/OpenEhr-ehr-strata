"""The index store contract: what is stored, how it is queried, who may read it.

``IndexStore`` and ``Edge`` are the contract of ``docs/SPEC.md`` section 7;
``StructuredFilter`` is too, with the ``QuantityPredicate`` it names. The spec
uses ``TierQuery``, ``Hit`` and ``EdgeHit`` without defining them; they are
defined here and the decisions are recorded in ADR-0017. Field names and types
change only with an ADR; ``tests/contract/test_index_contract.py`` pins them.

Nothing here talks to a database. The schema these models are stored in is
``ehr_strata.index.migrations``.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Literal, Protocol, Self, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator

from ehr_strata.contracts.records import (
    CanonicalRecord,
    Coded,
    Provenance,
    Quantity,
    _FrozenDict,
    ensure_aware,
)
from ehr_strata.contracts.tiers import Band, Tier, TierAssignment

EdgeType = Literal[
    "rm_link",
    "shared_code",
    "same_composition",
    "same_folder",
    "item_tag",
    "condition_to_family_history",
    "condition_to_variant",
    "drug_to_variant",
    "patient_to_relative",
]

QuantityOperator = Literal["<", "<=", "=", ">=", ">", "between"]


class IndexDimensionError(ValueError):
    """A vector does not have the dimension the index was built with.

    One index holds vectors of one model and one dimension (ADR-0003). A
    store raises this for a vector of any other length, on write and on
    query, instead of storing or comparing it.
    """


class TierAccessError(PermissionError):
    """A tier was asked for that this store's credentials may not read.

    Raised instead of returning an empty result, so that "nothing found" and
    "not allowed to look" can never be confused (invariant I4).
    """


def _same_code(a: Coded, b: Coded) -> bool:
    """Two codes are the same when terminology and code agree; display and path are not compared."""
    return a.terminology == b.terminology and a.code == b.code


class Edge(BaseModel, frozen=True, extra="forbid"):
    """A directed link between two records, with the evidence for it."""

    src_record_id: str = Field(min_length=1)
    dst_record_id: str = Field(min_length=1)
    edge_type: EdgeType
    source: str = Field(min_length=1)
    """Name of the ``LinkSource`` that produced the edge."""
    evidence: Mapping[str, str] = Field(min_length=1)
    """Why the edge exists, for example ``{"code": "SNOMED-CT:44054006"}``. Never empty."""
    weight: float = Field(strict=True, allow_inf_nan=False)

    @field_validator("evidence")
    @classmethod
    def _freeze_evidence(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return _FrozenDict(value)

    @field_serializer("evidence")
    def _plain_evidence(self, value: Mapping[str, str]) -> dict[str, str]:
        return dict(value)


class QuantityPredicate(BaseModel, frozen=True, extra="forbid"):
    """A numeric condition on one quantity of a record (invariant I3).

    The quantity is named by element ``name``, by ``code``, or by both; at
    least one is required. Magnitudes are compared as numbers and only
    between quantities with exactly the same ``units`` string: there is no
    unit conversion, and a quantity in other units never matches.
    """

    name: str | None = Field(default=None, min_length=1)
    code: Coded | None = None
    """Only ``terminology`` and ``code`` are compared."""
    operator: QuantityOperator
    magnitude: float = Field(strict=True, allow_inf_nan=False)
    """The bound; for ``between`` the lower bound."""
    magnitude_to: float | None = Field(default=None, strict=True, allow_inf_nan=False)
    """Upper bound, given exactly when the operator is ``between``. Both bounds are included."""
    units: str

    @model_validator(mode="after")
    def _well_formed(self) -> Self:
        if self.name is None and self.code is None:
            raise ValueError("a quantity predicate needs a name or a code")
        if (self.operator == "between") != (self.magnitude_to is not None):
            raise ValueError("magnitude_to is given exactly when the operator is 'between'")
        if self.magnitude_to is not None and self.magnitude_to < self.magnitude:
            raise ValueError("magnitude_to is below magnitude")
        return self

    def matches(self, quantity: Quantity) -> bool:
        """Return whether ``quantity`` satisfies the predicate.

        This is the reference meaning; a translation into SQL must select
        exactly the quantities for which it returns true.
        """
        if self.name is not None and quantity.name != self.name:
            return False
        if self.code is not None and (
            quantity.code is None or not _same_code(quantity.code, self.code)
        ):
            return False
        if quantity.units != self.units:
            return False
        value, bound = quantity.magnitude, self.magnitude
        match self.operator:
            case "<":
                return value < bound
            case "<=":
                return value <= bound
            case "=":
                return value == bound
            case ">=":
                return value >= bound
            case ">":
                return value > bound
            case "between":
                assert self.magnitude_to is not None  # by the validator
                return bound <= value <= self.magnitude_to


class StructuredFilter(BaseModel, frozen=True, extra="forbid"):
    """Conditions a record must meet; the ones that are given combine with AND.

    A filter with nothing set matches every record.
    """

    code: Coded | None = None
    """The record carries this code, among its codes or as the code of one of
    its quantities. Only ``terminology`` and ``code`` are compared."""
    archetype_node_id: str | None = Field(default=None, min_length=1)
    """Exact archetype ID of the entry."""
    quantity: QuantityPredicate | None = None
    """At least one quantity of the record satisfies the predicate."""
    time_from: datetime | None = None
    """``entry_time`` is at or after this instant."""
    time_to: datetime | None = None
    """``entry_time`` is before this instant. A record without an entry time
    matches no filter that sets ``time_from`` or ``time_to``."""

    @field_validator("time_from", "time_to")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else ensure_aware(value)

    @model_validator(mode="after")
    def _range_is_not_empty(self) -> Self:
        if (
            self.time_from is not None
            and self.time_to is not None
            and self.time_to <= self.time_from
        ):
            raise ValueError("time_to must be after time_from")
        return self

    def matches(self, record: CanonicalRecord) -> bool:
        """Return whether ``record`` meets every condition that is set.

        This is the reference meaning; a translation into SQL must select
        exactly the records for which it returns true.
        """
        if self.code is not None:
            carried = [*record.codes, *(q.code for q in record.quantities if q.code is not None)]
            if not any(_same_code(code, self.code) for code in carried):
                return False
        if (
            self.archetype_node_id is not None
            and record.provenance.archetype_node_id != self.archetype_node_id
        ):
            return False
        if self.quantity is not None and not any(
            self.quantity.matches(q) for q in record.quantities
        ):
            return False
        if self.time_from is not None or self.time_to is not None:
            when = record.entry_time
            if when is None:
                return False
            if self.time_from is not None and when < self.time_from:
                return False
            if self.time_to is not None and when >= self.time_to:
                return False
        return True


class TierQuery(BaseModel, frozen=True, extra="forbid"):
    """One search inside one tier of one EHR.

    The query is semantic (``vector``), lexical (``text``) or neither, never
    both: a caller that wants both runs two queries and fuses the results.
    Results are ordered by cosine distance ascending for a vector, by lexical
    rank descending for text, and otherwise by ``entry_time`` newest first
    with undated records last; ties are broken by ``record_id``.
    """

    ehr_id: UUID
    vector: tuple[float, ...] | None = None
    """Query embedding. Its length must be the dimension of the index."""
    text: str | None = None
    """Words for the lexical side."""
    filters: tuple[StructuredFilter, ...] = ()
    """Every filter must match (AND)."""
    k: int = Field(ge=1)
    """Upper bound on the number of hits."""
    include_past: bool = False
    """Tier 0 only. By default a search sees the ``current`` band (ADR-0013);
    set this to see ``past`` records as well. Ignored in the other tiers.
    Not allowed together with ``vector``: the past band is never a semantic
    entry point. It is reached through edges, or by a text or filter query."""

    @field_validator("vector")
    @classmethod
    def _usable_vector(cls, value: tuple[float, ...] | None) -> tuple[float, ...] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("vector is empty")
        if not all(math.isfinite(x) for x in value):
            raise ValueError("vector has a component that is not finite")
        if not any(value):
            raise ValueError("vector is all zeros; its cosine distance is undefined")
        return value

    @field_validator("text")
    @classmethod
    def _usable_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("text is blank")
        return value

    @model_validator(mode="after")
    def _one_kind(self) -> Self:
        if self.vector is not None and self.text is not None:
            raise ValueError("give vector or text, not both")
        if self.vector is not None and self.include_past:
            raise ValueError(
                "include_past cannot be combined with vector: "
                "the past band is never a semantic entry point (ADR-0013)"
            )
        return self


class Hit(BaseModel, frozen=True, extra="forbid"):
    """One stored record as a tier returns it. Provenance is never optional (invariant I2)."""

    record_id: str = Field(min_length=1)
    tier: Tier
    """The tier that was searched. The same record may also be in others."""
    band: Band | None
    """Set if and only if ``tier`` is 0."""
    text: str
    """The serialised text that was embedded."""
    codes: tuple[Coded, ...]
    quantities: tuple[Quantity, ...]
    entry_time: datetime | None
    rules_fired: tuple[str, ...]
    as_of: datetime
    """The reference instant the membership was computed for (ADR-0013)."""
    provenance: Provenance
    distance: float | None = Field(allow_inf_nan=False)
    """Cosine distance to the query vector; ``None`` when the query had none."""
    rank: float | None = Field(allow_inf_nan=False)
    """Lexical rank, higher is better; ``None`` when the query had no text."""

    @field_validator("entry_time", "as_of")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else ensure_aware(value)

    @model_validator(mode="after")
    def _band_only_in_tier0(self) -> Self:
        if (self.tier == 0) != (self.band is not None):
            raise ValueError("band is set if and only if tier is 0")
        return self


class EdgeHit(BaseModel, frozen=True, extra="forbid"):
    """An edge that was followed and the record it leads to.

    One per edge and destination row: a source record that is in several
    tiers does not multiply the result.
    """

    edge: Edge
    hit: Hit
    """The destination record, as stored in the tier that was asked for."""


@runtime_checkable
class IndexStore(Protocol):
    """The derived index. Everything in it can be dropped and rebuilt (invariant I1).

    A store is bound to credentials. One opened without the Tier 2 scope
    raises ``TierAccessError`` whenever Tier 2 is named; it never answers
    with an empty list instead.

    A tier is one of the ints 0, 1 and 2. Anything else (``-1``, ``3``,
    ``True``, ``1.0``, ``"1"``, ``None``) raises ``ValueError`` before anything
    is read, whatever the scope. Tier 2 without the scope is checked next, so
    nothing else in a request changes that answer. A string the store would
    compare (a field of a filter, a record ID or edge type of ``neighbours``)
    that holds NUL or a lone surrogate raises ``ValueError``: no stored value
    can hold it (ADR-0017, amendment for issue 94). The same strings are
    refused on write (a record ID, text, composition ID or rules version),
    and a record ID of ``neighbours`` that is not a string raises
    ``TypeError`` (ADR-0017, amendment for issue 101).
    """

    async def upsert(
        self, rec: CanonicalRecord, asg: TierAssignment, text: str, vector: Sequence[float]
    ) -> None:
        """Store ``rec`` in exactly the tiers of ``asg``.

        The record gets one row per tier it belongs to and is removed from
        every tier it no longer belongs to, so an empty ``asg.tiers`` leaves
        it in none. Calling it again with the same arguments changes nothing.

        Each row holds the whole record, so that memberships and edges can be
        recomputed from the index alone (ADR-0013).

        Edges follow the rows. The edges of a membership that is kept are
        kept; the edges stored for a membership that is removed are removed
        with it, so a record that moves to Tier 2 leaves neither its ID nor
        the evidence of its edges where a reader without the scope can see
        them. ``replace_edges`` brings them back at the new tiers.

        ``asg.rules_fired`` is stored in full only where it gives nothing
        away: if the record is in Tier 2, its rows in Tier 0 and Tier 1 are
        stored with an empty ``rules_fired``, because the name of a Tier 2
        rule would tell a reader without the scope that the record is also
        there. The Tier 2 row keeps the whole trace.

        Raises:
            ValueError: if ``asg`` is for another record, or the record ID or
                ``text`` holds NUL or a lone surrogate.
            IndexDimensionError: if ``vector`` has another dimension than the index.
        """
        ...

    async def delete_composition(self, versioned_object_id: str) -> int:
        """Remove every record of a composition, in every tier, with its edges.

        ``versioned_object_id`` is the object id of the composition: the part
        of the version UID before the first ``::``.

        Returns:
            The number of distinct records removed.

        Raises:
            ValueError: if ``versioned_object_id`` holds NUL or a lone surrogate.
        """
        ...

    async def replace_edges(self, ehr_id: UUID, edges: Iterable[Edge]) -> None:
        """Replace all edges of one EHR with ``edges``.

        An edge is identified by everything but its weight, so two edges
        between the same records may differ only in their evidence. Edges are
        stored by the tiers their two records are in at that moment (one row
        per pair of tiers), so this is called again after memberships change.
        The two records may belong to different EHRs.

        Raises:
            ValueError: if the same edge is given twice, or an end of an edge
                is not stored in any tier. Nothing is changed then.
        """
        ...

    async def search(self, tier: Tier, q: TierQuery) -> list[Hit]:
        """Return at most ``q.k`` records of one tier, ordered as ``TierQuery`` says.

        Raises:
            ValueError: if ``tier`` is not one of 0, 1 and 2, or a compared
                string of ``q.filters`` holds NUL or a lone surrogate.
            TierAccessError: if this store may not read ``tier``.
            IndexDimensionError: if ``q.vector`` has another dimension than the index.
        """
        ...

    async def neighbours(
        self,
        record_ids: Sequence[str],
        to_tier: Tier,
        edge_types: Collection[EdgeType] | None,
    ) -> list[EdgeHit]:
        """Follow edges from ``record_ids`` to records stored in ``to_tier``.

        Edges are followed from source to destination only. In Tier 0 they
        reach both bands. ``edge_types`` of ``None`` means every type; an
        empty collection means none. A store without the Tier 2 scope does
        not see an edge that has either end in Tier 2, whatever ``to_tier``
        is.

        Raises:
            TypeError: if a record ID is not a string.
            ValueError: if ``to_tier`` is not one of 0, 1 and 2, or a record
                ID or edge type holds NUL or a lone surrogate.
            TierAccessError: if this store may not read ``to_tier``.
        """
        ...

    async def fingerprint(self) -> str:
        """Return a hash of the whole content that does not depend on insertion order.

        Two indexes with the same records, memberships, texts, vectors and
        edges (weights included) have the same fingerprint, and a difference
        in any of them changes it; the rebuild test compares them.
        """
        ...
