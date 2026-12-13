"""RM LINK: ``rm_link`` edges from the LINKs entries carry (issue 28, ADR-0020).

An openEHR ``LINK`` is an explicit, recorded relation from one piece of an
EHR to another: a ``meaning`` and a ``type`` (both DV_TEXT) and a ``target``
(a DV_EHR_URI). The flattener keeps every LINK of an entry, and of its
composition, on the entry's record as an ``RmLink`` with the three values as
written (ADR-0021). This source turns each LINK whose target is one of the
given records into one ``rm_link`` edge, from the record that carries the
LINK to the target, whatever the tiers of the two. ``rm_link`` is a directed
type (``DIRECTED_EDGE_TYPES``): no reverse edge is proposed. The evidence is
the link's meaning, type and target, copied verbatim; the edge says only that
the record carries a LINK to the other, never why (project rule 4).

The target
----------
A target is read in the form the openEHR Architecture Overview gives for
EHR URIs (BASE, section 11.3):

* ``ehr:/<ehr_id>/compositions/<locator><path>``, or
* ``ehr://<system_id>/<ehr_id>/compositions/<locator><path>``,

where ``<ehr_id>`` is the EHR's UUID, ``<locator>`` is the composition's
versioned object ID (a UUID) or a version of it
(``<uuid>::<system>::<version>``, as ``OBJECT_VERSION_ID_PATTERN``), and
``<path>`` is a path inside the composition that starts with ``/``. The
target resolves to the record whose EHR ID and versioned object ID are those
of the URI (UUIDs compared as UUIDs, so letter case does not matter), and
whose ``entry_path`` equals ``<path>`` or is followed in it by ``/`` (a
target inside the entry, an element of it say, names the entry). The path is
compared as a literal string, as the flattener writes entry paths
(ADR-0021): an AQL predicate written in another form, percent-encoding or
white space names no record. The system ID and the version in the locator
are not compared: the index holds one version per composition, and a LINK
written against an earlier version names the same entry, as an override
does (ADR-0019).

A LINK gives no edge, and is logged with the carrying record's ID, its
position among the record's links and the reason (never its meaning or type),
when:

* its meaning or type is blank (the RM makes both mandatory, and evidence
  must not be blank, ADR-0020);
* its target is not in the form above, including the ``ehr://<ehr_id>/<uid>``
  form some of the client's integration tests send, in which the Architecture
  Overview reads ``<ehr_id>`` as a system ID;
* the URI names another EHR than the carrier's: edges stay within one EHR;
* the target has no path, or a path that is no given record's (the whole
  composition, a section, the context), or the record is in another EHR;
* the path names more than one given record (the flattener writes no such
  pair, as an entry is never inside another);
* the target record is unassigned, or is the carrier itself.

A record that is unassigned carries no edge and its links are not logged.
A LINK given twice (an entry and its composition can carry the same one)
gives one edge; two LINKs to one target with different meaning or type give
two, each with its own evidence.

Composition LINKs
-----------------
The flattener appends the composition's LINKs to the links of each of its
entries and does not say which came from where. So a composition-level LINK
gives an edge from every entry of the composition to the target (but the
target itself, if it is one of them). An edge from a Tier 2 entry is stored
in ``tier2.edges`` like any edge with an end in Tier 2 (ADR-0017).

Tier 2
------
Whether an edge exists, and its evidence and weight, depend only on the
carrier, its LINK, the target record and the configuration, never on any
other record (project rule 6). The single exception is a path that names two
records, which the flattener does not produce; it gives no edge rather than a
guess.
"""

from __future__ import annotations

import logging
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from ehr_strata.contracts import CanonicalRecord, Edge, RmLink, TierAssignment
from ehr_strata.contracts.records import OBJECT_VERSION_ID_PATTERN

__all__ = ["RmLinkSource", "RmLinkTarget", "parse_target"]

logger = logging.getLogger(__name__)

_UUID: Final = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
_TARGET: Final = re.compile(
    rf"ehr:(?://[^/\s]+)?/(?P<ehr_id>{_UUID})/compositions/(?P<locator>[^/]+)(?P<path>/.*)?",
    re.DOTALL,
)
_BARE_UUID: Final = re.compile(_UUID)
_VERSION_UID: Final = re.compile(OBJECT_VERSION_ID_PATTERN)


@dataclass(frozen=True, slots=True)
class RmLinkTarget:
    """What a LINK target names: an EHR, a versioned composition and a path in it."""

    ehr_id: UUID
    versioned_object_id: UUID
    path: str
    """The path inside the composition; ``""`` when the target names the whole
    composition."""


def parse_target(target: str) -> RmLinkTarget | None:
    """Return what an EHR URI names, or ``None`` if it is not in the form this source reads.

    See the module docstring for the form. Nothing is trimmed or decoded.
    """
    match = _TARGET.fullmatch(target)
    if match is None:
        return None
    locator = match["locator"]
    if not (_BARE_UUID.fullmatch(locator) or _VERSION_UID.fullmatch(locator)):
        return None
    path = match["path"] or ""
    return RmLinkTarget(
        ehr_id=UUID(match["ehr_id"]),
        versioned_object_id=UUID(locator.split("::", 1)[0]),
        path="" if path == "/" else path,
    )


def _composition_key(record: CanonicalRecord) -> tuple[UUID, UUID]:
    object_id = record.provenance.composition_uid.split("::", 1)[0]
    return record.provenance.ehr_id, UUID(object_id)


def _order(edge: Edge) -> tuple[str, ...]:
    evidence = edge.evidence
    return (
        edge.src_record_id,
        edge.dst_record_id,
        evidence["target"],
        evidence["meaning"],
        evidence["type"],
    )


def _names(entry_path: str, path: str) -> bool:
    return path == entry_path or path.startswith(entry_path + "/")


class RmLinkSource:
    """Proposes one ``rm_link`` edge per LINK from its carrier to the record it targets.

    The evidence is ``{"meaning": <meaning>, "type": <type>, "target":
    <target>}``, each copied verbatim from the LINK. The weight is the one
    given at construction, the same for every edge.
    """

    def __init__(self, *, name: str = "rm_link", weight: float = 1.0) -> None:
        """Configure the source.

        Args:
            name: names the source in every edge; distinct between sources.
            weight: the weight of every edge; finite.

        Raises:
            ValueError: if ``name`` is blank or ``weight`` is not finite.
        """
        if not name.strip():
            raise ValueError("name must not be blank")
        if not math.isfinite(weight):
            raise ValueError("weight must be finite")
        self.name = name
        self._weight = float(weight)

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> list[Edge]:
        """Return an edge for each LINK of an assigned record that resolves to another one.

        Args:
            records: The records to link, with distinct record IDs.
            assignments: The tier assignment of every record, keyed by record
                ID. A record with no tiers is the end of no edge.
        """
        compositions: dict[tuple[UUID, UUID], list[CanonicalRecord]] = defaultdict(list)
        for record in records:
            compositions[_composition_key(record)].append(record)
        edges: dict[Edge, None] = {}
        for carrier in records:
            if not assignments[carrier.record_id].tiers:
                continue
            for index, rm_link in enumerate(carrier.links):
                edge = self._edge(carrier, index, rm_link, compositions, assignments)
                if edge is not None:
                    edges[edge] = None
        return sorted(edges, key=_order)

    def _edge(
        self,
        carrier: CanonicalRecord,
        index: int,
        rm_link: RmLink,
        compositions: Mapping[tuple[UUID, UUID], Sequence[CanonicalRecord]],
        assignments: Mapping[str, TierAssignment],
    ) -> Edge | None:
        def drop(reason: str, level: int = logging.WARNING) -> None:
            logger.log(
                level, "RM LINK %d of record %s gives no edge: %s", index, carrier.record_id, reason
            )

        if not rm_link.meaning.strip() or not rm_link.type.strip():
            drop("its meaning or type is blank")
            return None
        target = parse_target(rm_link.target)
        if target is None:
            drop("its target is not an EHR URI of a composition")
            return None
        if target.ehr_id != carrier.provenance.ehr_id:
            drop("its target is in another EHR")
            return None
        if not target.path:
            drop("its target is a whole composition, not an entry")
            return None
        candidates = [
            record
            for record in compositions.get((target.ehr_id, target.versioned_object_id), ())
            if _names(record.provenance.entry_path, target.path)
        ]
        if not candidates:
            drop("its target is not among the records given", logging.INFO)
            return None
        if len(candidates) > 1:
            drop("its target names more than one record")
            return None
        (dst,) = candidates
        if dst.record_id == carrier.record_id:
            drop("its target is the entry itself")
            return None
        if not assignments[dst.record_id].tiers:
            drop("its target is unassigned", logging.INFO)
            return None
        return Edge(
            src_record_id=carrier.record_id,
            dst_record_id=dst.record_id,
            edge_type="rm_link",
            source=self.name,
            evidence={"meaning": rm_link.meaning, "type": rm_link.type, "target": rm_link.target},
            weight=self._weight,
        )
