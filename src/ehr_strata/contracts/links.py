"""The link source contract of ``docs/SPEC.md`` section 7.

``Edge`` and ``EdgeType`` are defined once, in ``ehr_strata.contracts.index``
(ADR-0017), and imported here, not defined again. This module adds the
``LinkSource`` Protocol and the edge types that are proposed in both
directions. What the spec leaves open is decided in ADR-0020;
``tests/contract/test_links_contract.py`` pins the shape, and
``tests/support/link_source_suite.py`` is the conformance suite every source
passes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Final, Protocol, Self, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from ehr_strata.contracts.index import Edge, EdgeType
from ehr_strata.contracts.records import CanonicalRecord
from ehr_strata.contracts.tiers import TierAssignment

__all__ = [
    "DIRECTED_EDGE_TYPES",
    "HEREDITARY_EDGE_TYPES",
    "SYMMETRIC_EDGE_TYPES",
    "Edge",
    "EdgeType",
    "EntryRef",
    "LinkSource",
    "RelativeLink",
]

SYMMETRIC_EDGE_TYPES: Final[frozenset[EdgeType]] = frozenset(
    {"shared_code", "same_composition", "same_folder", "item_tag"}
)
"""Edge types that state a relation without a direction. A source proposes
each such edge in both directions, with the same evidence and weight, so that
``IndexStore.neighbours``, which follows edges from source to destination,
finds it from either end. The other types are proposed in the one direction
their name gives; they are ``DIRECTED_EDGE_TYPES``."""

DIRECTED_EDGE_TYPES: Final[frozenset[EdgeType]] = frozenset(
    {
        "rm_link",
        "condition_to_family_history",
        "condition_to_variant",
        "drug_to_variant",
        "patient_to_relative",
    }
)
"""Edge types proposed only in the direction their name gives: ``rm_link``
from the record that carries the LINK to its target, the others from the
first-named record to the second. With ``SYMMETRIC_EDGE_TYPES`` these
partition ``EdgeType``, so a new edge type needs a decision."""

HEREDITARY_EDGE_TYPES: Final[frozenset[EdgeType]] = frozenset(
    {
        "condition_to_family_history",
        "condition_to_variant",
        "drug_to_variant",
        "patient_to_relative",
    }
)
"""Edge types every edge of which has an end assigned to Tier 2. One end of
each is a family history entry, a genomic variant result or the relative's
side of a family link, all of which the tier model puts in Tier 2 (SPEC
section 6, ADR-0012), so these edges are stored only in ``tier2.edges``."""


@runtime_checkable
class LinkSource(Protocol):
    """Proposes edges between canonical records, with the evidence for each.

    What every source guarantees, beyond the types (ADR-0020):

    * ``propose`` is a pure function of its arguments and of what the source
      was constructed with (a catalogue, a list of common codes, tags read
      from the CDR beforehand). It does no I/O apart from logging and changes neither
      argument.
      A source that needs data from EHRbase is given it when it is
      constructed; the caller reads it through the openEHR client;
    * the same input gives the same edges, whatever the order of ``records``
      and of ``assignments``. The order of the returned edges carries no
      meaning;
    * every edge names this source (``edge.source == name``) and both its ends
      are records that were given, each with at least one tier. So every edge
      is traceable to two composition UIDs and entry paths through the ends'
      provenance (invariant I2), and the store, which refuses an edge to a
      record it holds in no tier, can place it;
    * no edge goes from a record to itself, no edge is proposed twice (an
      edge is identified by everything but its weight), and every key and
      value of the evidence is non-blank. Evidence states where the relation
      comes from (a code, a LINK's meaning, a folder path, a catalogue row),
      never a cause;
    * evidence and weight come from the edge's two ends and the source's
      configuration only. In particular an edge with no end in Tier 2 is the
      same whether or not the Tier 2 records are given, so nothing of Tier 2
      reaches the edges a reader without the Tier 2 scope can see (invariant
      I4). Edges with an end in Tier 2 are told apart by that end's
      assignment; the store keeps them in ``tier2.edges`` (ADR-0017);
    * an edge of a type in ``SYMMETRIC_EDGE_TYPES`` is proposed in both
      directions, one in ``DIRECTED_EDGE_TYPES`` in one;
    * an edge of a type in ``HEREDITARY_EDGE_TYPES`` has an end assigned to
      Tier 2 (ADR-0012: patient-to-relative edges exist only in the Tier 2
      index).

    The caller guarantees that record IDs are distinct, that ``assignments``
    holds exactly one assignment per record, keyed by its ``record_id``, and
    that a record assigned to Tier 2 is in no other tier, as the tier engine
    and overrides ensure (ADR-0016, ADR-0019). ``records`` may come from
    several EHRs (a family is several EHRs, ADR-0012); edges may cross them. Which records are given
    together is the caller's choice, and limiting what a reader may follow is
    the retriever's.

    ``isinstance(obj, LinkSource)`` checks only that both members exist.
    """

    name: str
    """Names the source in every edge it proposes; distinct between sources."""

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterable[Edge]:
        """Return the edges this source finds among ``records``.

        Args:
            records: The records to link, with distinct record IDs.
            assignments: The tier assignment of every record in ``records``,
                keyed by record ID. A record with no tiers is the end of no
                edge.
        """
        ...


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


class EntryRef(BaseModel, frozen=True, extra="forbid"):
    """One entry of a composition, for every version of it (ADR-0012 amendment).

    The key of an override (ADR-0019): the versioned object ID, without the
    system ID and version, and the entry path. It holds as long as the entry
    path does, whatever version of the composition a record comes from.
    """

    versioned_object_id: UUID
    entry_path: str = Field(min_length=1)

    _entry_path = field_validator("entry_path")(_not_blank)

    @classmethod
    def of_record(cls, record: CanonicalRecord) -> Self:
        """Return the reference of ``record``'s entry."""
        object_id = record.provenance.composition_uid.split("::", 1)[0]
        return cls(versioned_object_id=UUID(object_id), entry_path=record.provenance.entry_path)


class RelativeLink(BaseModel, frozen=True, extra="forbid"):
    """A link from a proband to one relative, with its disclosure flag (ADR-0012).

    Relative links are not on ``CanonicalRecord``. The hereditary generator
    (issue 12) records one per relative; the caller gives them to the source
    of ``patient_to_relative`` edges when it builds it (ADR-0020).

    ``proband_entries`` names exactly which entries of the proband's EHR are
    about this relative; only they are the source end of an edge. Two
    relatives with the same relationship code (two siblings) are told apart
    by them, never by the code. ``relationship_terminology`` and
    ``relationship_code`` are what those entries carry in
    ``PARTY_RELATED.relationship``; a named entry that carries another is
    a contradiction and gives no edge. ``disclosure_allowed`` is ``True``
    only if the relative consented to disclosure; it is strict, so ``1``,
    ``"true"`` or ``None`` are refused rather than read as ``True``.
    """

    link_id: str = Field(min_length=1)
    proband_ehr_id: UUID
    relative_ehr_id: UUID
    proband_entries: frozenset[EntryRef] = Field(min_length=1)
    relationship_terminology: str = Field(min_length=1)
    relationship_code: str = Field(min_length=1)
    disclosure_allowed: bool = Field(strict=True)

    _strings = field_validator("link_id", "relationship_terminology", "relationship_code")(
        _not_blank
    )

    @model_validator(mode="after")
    def _two_ehrs(self) -> Self:
        if self.proband_ehr_id == self.relative_ehr_id:
            raise ValueError("proband and relative are the same EHR")
        return self
