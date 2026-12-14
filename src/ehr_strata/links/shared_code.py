"""Shared codes: ``shared_code`` edges between entries that carry one code (issue 28).

Two entries of one EHR that carry the same clinical code, in different tiers,
get a ``shared_code`` edge in each direction (``SYMMETRIC_EDGE_TYPES``,
ADR-0020): an acute diagnosis in Tier 0 and the problem-list entry in Tier 1
with its code, say. Entries in the same tiers are found together anyway and
get no edge: the source links **only across tiers**, that is, when the two
entries' sets of tiers differ (``{0, 1}`` and ``{1}`` are linked, two entries
in ``{0, 1}`` are not; ADR-0020, amendment of 2026-12-13). An edge with an end
in Tier 2 is stored in ``tier2.edges`` (ADR-0017).

Matching
--------
A code is a ``Coded`` in ``CanonicalRecord.codes``: the coded values of the
entry and their mappings, as the flattener writes them (ADR-0021). The codes
of quantities (``Quantity.code``, the coded name of an element) are not
compared. Two codes are the same when their terminology and code are equal
as strings, exactly: no trimming, no case folding, no map between
terminologies. Display and path are not compared. Each code two entries
share gives its own edge per direction, with the evidence
``{"terminology": <terminology>, "code": <code>}``; the two are kept apart
rather than joined, so a terminology or code with a colon in it stays
unambiguous. The edge says only that both entries carry the code (project
rule 4).

Codes that give no edge
-----------------------
* **Common codes.** A code on the stop list given as ``common_codes`` at
  construction gives no edge; it is matched by terminology and code exactly.
  The list is configuration, data and not code: the default,
  :data:`DEFAULT_COMMON_CODES`, is empty, because no list of codes has been
  sourced, and the link builder (#31) passes the configured one. A list
  computed from cohort frequencies must not count Tier 2 records (ADR-0020).
* **Ignored terminologies.** Codes of a terminology in
  ``ignored_terminologies`` give no edge. The default,
  :data:`DEFAULT_IGNORED_TERMINOLOGIES`, is ``local``: the at-codes of an
  archetype are local to it, so the same at-code in two archetypes is not the
  same code.

Size of a group
---------------
Every pair of entries of one EHR that share a code and are in different
tier sets is linked, both ways, so a code carried by ``n`` such entries gives
up to ``n * (n - 1)`` edges. With the four tier sets the tier engine assigns
(``{0}``, ``{1}``, ``{0, 1}``, ``{2}``) most pairs of a large group cross
tiers. This is the growth ADR-0020 records for the context sources; the stop
list is the lever here until groups are bounded (issue #86).

Tier 2
------
Whether an edge exists, its evidence and its weight depend only on the two
ends and the configuration: the weight is a constant and does not count the
entries that carry the code (project rule 6).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Final
from uuid import UUID

from ehr_strata.contracts import CanonicalRecord, Edge, TierAssignment
from ehr_strata.links.groups import bounded, check_bound

__all__ = ["DEFAULT_COMMON_CODES", "DEFAULT_IGNORED_TERMINOLOGIES", "SharedCodeSource"]

DEFAULT_COMMON_CODES: Final[frozenset[tuple[str, str]]] = frozenset()
"""The default stop list of ``(terminology, code)`` pairs: empty. See the
module docstring."""

DEFAULT_IGNORED_TERMINOLOGIES: Final[frozenset[str]] = frozenset({"local"})
"""Terminologies whose codes are never compared by default: ``local``."""


def _common_codes(common_codes: Iterable[tuple[str, str]]) -> frozenset[tuple[str, str]]:
    if isinstance(common_codes, str | bytes):
        raise TypeError("common_codes must be pairs of (terminology, code), not a string")
    stop: set[tuple[str, str]] = set()
    for pair in common_codes:
        # A list is accepted as well as a tuple: a YAML file gives pairs as lists.
        if (
            not isinstance(pair, tuple | list)
            or len(pair) != 2
            or not all(isinstance(part, str) for part in pair)
        ):
            raise TypeError(f"a common code must be a (terminology, code) pair: {pair!r}")
        terminology, code = pair
        if not terminology.strip() or not code.strip():
            raise ValueError("a common code has a blank terminology or code")
        stop.add((terminology, code))
    return frozenset(stop)


def _terminologies(ignored_terminologies: Iterable[str]) -> frozenset[str]:
    if isinstance(ignored_terminologies, str | bytes):
        raise TypeError("ignored_terminologies must be a collection of strings, not a string")
    ignored = frozenset(ignored_terminologies)
    for terminology in ignored:
        if not isinstance(terminology, str):
            raise TypeError(f"an ignored terminology must be a string: {terminology!r}")
        if not terminology.strip():
            raise ValueError("an ignored terminology is blank")
    return ignored


class SharedCodeSource:
    """Links entries of one EHR that share a code and are in different tiers, both ways."""

    def __init__(
        self,
        *,
        common_codes: Iterable[tuple[str, str]] = DEFAULT_COMMON_CODES,
        ignored_terminologies: Iterable[str] = DEFAULT_IGNORED_TERMINOLOGIES,
        name: str = "shared_code",
        weight: float = 1.0,
        max_group_size: int | None = None,
    ) -> None:
        """Configure the source.

        Args:
            common_codes: ``(terminology, code)`` pairs too common to link.
            ignored_terminologies: terminologies whose codes are not compared.
            name: names the source in every edge; distinct between sources.
            weight: the weight of every edge; finite.
            max_group_size: the most entries sharing one code that are
                linked (``ehr_strata.links.groups``); ``None``: no bound.

        Raises:
            TypeError: if ``common_codes`` or ``ignored_terminologies`` is a
                bare string, a common code is not a pair (a tuple or list of
                two strings), or an ignored terminology is not a string.
            ValueError: if a common code, an ignored terminology or ``name`` is
                blank, ``weight`` is not finite, or ``max_group_size`` is not
                a positive int.
        """
        stop = _common_codes(common_codes)
        ignored = _terminologies(ignored_terminologies)
        if not name.strip():
            raise ValueError("name must not be blank")
        if not math.isfinite(weight):
            raise ValueError("weight must be finite")
        self.name = name
        self._common = stop
        self._ignored = ignored
        self._weight = float(weight)
        self._bound = check_bound(max_group_size)

    def _groups(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[tuple[str, str, list[str], bool]]:
        groups: dict[tuple[UUID, str, str], dict[str, CanonicalRecord]] = defaultdict(dict)
        in_tier2: set[str] = set()
        for record in records:
            tiers = assignments[record.record_id].tiers
            if not tiers:
                continue
            if 2 in tiers:
                in_tier2.add(record.record_id)
            for coded in record.codes:
                key = (coded.terminology, coded.code)
                if coded.terminology in self._ignored or key in self._common:
                    continue
                groups[(record.provenance.ehr_id, *key)][record.record_id] = record
        for (_, terminology, code), members in sorted(
            groups.items(), key=lambda g: (str(g[0][0]), g[0][1], g[0][2])
        ):
            kept, held = bounded(sorted(members), in_tier2.__contains__, self._bound)
            yield terminology, code, kept, held

    def limited(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> int:
        """The codes whose edges the bound held back, in whole or in part."""
        return sum(held for _, _, _, held in self._groups(records, assignments))

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> list[Edge]:
        """Return an edge per direction and shared code for each pair across tiers.

        Args:
            records: The records to link, with distinct record IDs.
            assignments: The tier assignment of every record, keyed by record
                ID. A record with no tiers is the end of no edge.
        """
        edges: list[Edge] = []
        for terminology, code, ordered, _ in self._groups(records, assignments):
            for src in ordered:
                src_tiers = assignments[src].tiers
                for dst in ordered:
                    if dst == src or assignments[dst].tiers == src_tiers:
                        continue
                    edges.append(
                        Edge(
                            src_record_id=src,
                            dst_record_id=dst,
                            edge_type="shared_code",
                            source=self.name,
                            evidence={"terminology": terminology, "code": code},
                            weight=self._weight,
                        )
                    )
        return edges
