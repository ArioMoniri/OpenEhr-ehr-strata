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
from typing import Final, Protocol, runtime_checkable

from ehr_strata.contracts.index import Edge, EdgeType
from ehr_strata.contracts.records import CanonicalRecord
from ehr_strata.contracts.tiers import TierAssignment

__all__ = [
    "DIRECTED_EDGE_TYPES",
    "HEREDITARY_EDGE_TYPES",
    "SYMMETRIC_EDGE_TYPES",
    "Edge",
    "EdgeType",
    "LinkSource",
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
