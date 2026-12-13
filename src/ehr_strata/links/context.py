"""Composition context: ``same_composition`` edges (issue 29, ADR-0020).

Two entries of one composition were recorded together, in one commit of one
document. When the tier model files them in different tiers, a reader who
reaches one in its tier cannot find the other there; a ``same_composition``
edge leads from one to the other. Entries of one composition that are in the
same tiers are found together anyway and get no edge: the source links
**only across tiers**, as ADR-0020 says of it and of ``shared_code``.

"Different tiers" means different sets of tiers: an entry in Tiers 0 and 1
and an entry in Tier 1 alone are linked, two entries both in Tiers 0 and 1
are not. This is the rule of the contract's fake shared-code source
(``tests/support/fake_link_source.py``).

"The same composition" means the same composition version UID
(``provenance.composition_uid``) in the same EHR. The flattener gives every
entry of a composition that UID, so the entries of one stored version are
linked; the evidence names it, and nothing else. The relation states no
clinical meaning (project rule 4).

The source reads nothing but the records and assignments it is given and its
configuration, so the edges can be rebuilt from the index alone (ADR-0017).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from uuid import UUID

from ehr_strata.contracts import CanonicalRecord, Edge, TierAssignment
from ehr_strata.links.groups import bounded, check_bound

__all__ = ["SameCompositionSource"]


class SameCompositionSource:
    """Links entries of one composition that are in different tiers, both ways.

    The evidence is ``{"composition_uid": <version UID>}``. The weight is the
    one given at construction, the same for every edge: it does not count the
    entries of the composition, so an edge with no end in Tier 2 does not
    depend on the Tier 2 entries beside it (project rule 6).
    """

    def __init__(
        self,
        *,
        name: str = "same_composition",
        weight: float = 1.0,
        max_group_size: int | None = None,
    ) -> None:
        """Configure the source.

        Args:
            name: names the source in every edge; distinct between sources.
            weight: the weight of every edge; finite.
            max_group_size: the most entries of one composition that are
                linked (``ehr_strata.links.groups``); ``None``: no bound.

        Raises:
            ValueError: if ``name`` is blank, ``weight`` is not finite or
                ``max_group_size`` is not a positive int.
        """
        if not name.strip():
            raise ValueError("name must not be blank")
        if not math.isfinite(weight):
            raise ValueError("weight must be finite")
        self.name = name
        self._weight = float(weight)
        self._bound = check_bound(max_group_size)

    def _groups(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[tuple[str, list[CanonicalRecord], bool]]:
        compositions: dict[tuple[UUID, str], list[CanonicalRecord]] = defaultdict(list)
        for record in records:
            if assignments[record.record_id].tiers:
                key = (record.provenance.ehr_id, record.provenance.composition_uid)
                compositions[key].append(record)
        for (_, composition_uid), entries in compositions.items():
            kept, held = bounded(
                entries, lambda r: 2 in assignments[r.record_id].tiers, self._bound
            )
            yield composition_uid, kept, held

    def limited(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> int:
        """The compositions whose edges the bound held back, in whole or in part."""
        return sum(held for _, _, held in self._groups(records, assignments))

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> list[Edge]:
        """Return an edge per direction for each pair of entries of one composition across tiers.

        Args:
            records: The records to link, with distinct record IDs.
            assignments: The tier assignment of every record, keyed by record
                ID. A record with no tiers is the end of no edge.
        """
        edges: list[Edge] = []
        for composition_uid, entries, _ in self._groups(records, assignments):
            for src in entries:
                src_tiers = assignments[src.record_id].tiers
                for dst in entries:
                    if dst is src or assignments[dst.record_id].tiers == src_tiers:
                        continue
                    edges.append(
                        Edge(
                            src_record_id=src.record_id,
                            dst_record_id=dst.record_id,
                            edge_type="same_composition",
                            source=self.name,
                            evidence={"composition_uid": composition_uid},
                            weight=self._weight,
                        )
                    )
        return edges
