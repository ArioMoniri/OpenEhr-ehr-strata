"""What the flattener could not read, returned next to the records it built.

A diagnostic names a place in the composition and a problem from a fixed
vocabulary. It never carries a data value: nothing read from an ELEMENT's
value (text, codes, numbers, units, times, identifiers) and nothing from a
subject or a link goes into it. The path, though, is built from the
composition's structure and can contain three things taken from the input:
node IDs (only ones matching the safe node ID pattern), names of nodes
(``[node_id,'name']``), and attribute names, that is any JSON key of a node
the flattener walked, which in damaged or hostile input can be any string.
Names come from the template in the normal case, but all three are data all
the same: log the problem freely, the path only where the log may hold what
the CDR holds.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Problem = Literal[
    "not_a_composition",
    "no_composition_uid",
    "no_template_id",
    "unknown_composition_category",
    "unknown_structure",
    "malformed_structure",
    "too_deep",
    "too_large",
    "unknown_data_value",
    "malformed_data_value",
    "invalid_time",
    "unknown_subject",
    "inconsistent_entry_archetype",
    "untrimmed_archetype_id",
    "unnamed_repeated_node",
    "malformed_link",
    "conflicting_qualifier",
    "invalid_record",
    "entry_skipped",
]
"""The problems a diagnostic can name.

- ``not_a_composition``: the input is not a JSON object with ``_type``
  ``COMPOSITION``. Nothing else is read.
- ``no_composition_uid``, ``no_template_id``, ``unknown_composition_category``:
  the composition lacks what every record needs; each of its entries is then
  reported as ``entry_skipped``.
- ``unknown_structure``: a node with an RM type the flattener does not walk, or
  one where it does not belong (an ENTRY inside an ENTRY, a GENERIC_ENTRY).
  It and everything below it are skipped.
- ``malformed_structure``: a node that is not an object, or has no usable
  ``archetype_node_id``. It and everything below it are skipped.
- ``too_deep``: nesting beyond :data:`~ehr_strata.canonical.flatten.MAX_DEPTH`.
  Values below are not read; archetype IDs below still count (see
  ``contained_archetypes``), and ENTRYs below are reported as skipped.
- ``too_large``: an entry, or a part of the content that is not read, with
  more than :data:`~ehr_strata.canonical.flatten.MAX_ENTRY_NODES` JSON
  values. An entry is skipped; in the content, the scan for ENTRYs stops.
- ``unknown_data_value``: an ELEMENT value whose ``_type`` is not a data value
  type the flattener knows. The value is skipped.
- ``malformed_data_value``: a known data value type without the attributes it
  needs (a DV_QUANTITY without a numeric magnitude or without units, a
  DV_CODED_TEXT without a code, a number too large for a float). Skipped.
- ``invalid_time``: a time the record needs (event time, action time, start
  time) that is not an ISO 8601 date/time naming a real instant.
- ``unknown_subject``: an entry whose ``subject`` is missing, not an object,
  or has no ``_type`` among PARTY_SELF, PARTY_IDENTIFIED and PARTY_RELATED.
  Such a subject may be a relative, so the entry is skipped (fail closed:
  CLAUDE.md rule 6, ADR-0021).
- ``inconsistent_entry_archetype``: an entry whose ``archetype_node_id`` is a
  node code rather than an archetype ID, or differs from
  ``archetype_details/archetype_id/value``. Its archetype decides Tier 2, so
  the entry is skipped.
- ``untrimmed_archetype_id``: an archetype ID inside an entry with white space
  around it. It is trimmed and counted in ``contained_archetypes``.
- ``unnamed_repeated_node``: a node without a name among siblings that share
  its node ID. No AQL predicate tells it from them, so an ENTRY (or a SECTION,
  with the ENTRYs in it) is skipped, and a node inside an entry is not read;
  archetype IDs in it still count.
- ``malformed_link``: a LINK without a target. The link is skipped.
- ``conflicting_qualifier``: a second, different value for a qualifier key in
  one entry. The first, in document order, is kept.
- ``invalid_record``: the record failed validation against the contract. The
  entry is skipped; this would be a defect of the flattener.
- ``entry_skipped``: an ENTRY for which no record was built, for one of the
  reasons above. Every JSON object in the content whose ``_type`` names an
  ENTRY class gives a record or this, including ENTRYs in a part of the
  content that is not read (an unknown node, a SECTION too deep or without a
  usable node ID); an entry inside an entry is not one of them.
"""


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One place in a composition the flattener could not read in full."""

    path: str
    """Path from the composition: ``/`` for the composition itself, otherwise
    an entry path, followed for a place inside an entry by the path within it."""
    problem: Problem
