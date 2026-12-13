"""What the flattener could not read, returned next to the records it built.

A diagnostic names a place in the composition and a problem from a fixed
vocabulary. It never carries a value from the composition: a diagnostic may be
logged, a value may be patient data. The path can contain names of nodes
(``[node_id,'name']``), which come from the template in the normal case but
are data all the same; log the problem, and the path only where the log may
hold what the CDR holds.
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
    "unknown_data_value",
    "malformed_data_value",
    "invalid_time",
    "unknown_subject",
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
- ``unknown_data_value``: an ELEMENT value whose ``_type`` is not a data value
  type the flattener knows. The value is skipped.
- ``malformed_data_value``: a known data value type without the attributes it
  needs (a DV_QUANTITY without a numeric magnitude or without units, a
  DV_CODED_TEXT without a code, a number too large for a float). Skipped.
- ``invalid_time``: a time the record needs (event time, action time, start
  time) that is not an ISO 8601 date/time naming a real instant.
- ``unknown_subject``: an entry whose ``subject`` is missing or of no known
  PARTY_PROXY type. The record is built with ``subject_is_relative`` false.
- ``malformed_link``: a LINK without a target. The link is skipped.
- ``conflicting_qualifier``: a second, different value for a qualifier key in
  one entry. The first, in document order, is kept.
- ``invalid_record``: the record failed validation against the contract. The
  entry is skipped; this would be a defect of the flattener.
- ``entry_skipped``: an ENTRY for which no record was built, for one of the
  reasons above. Every ENTRY the flattener finds gives a record or this.
"""


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One place in a composition the flattener could not read in full."""

    path: str
    """Path from the composition: ``/`` for the composition itself, otherwise
    an entry path, followed for a place inside an entry by the path within it."""
    problem: Problem
