"""The AQL queries of the flat AQL mode (issue 36, ADR-0022).

Two queries, one ``.aql`` file each beside this module. Both read the
compositions of one EHR from EHRbase, each row with the EHR's ID, the
composition's version UID, the commit time of that version and the
composition itself in canonical JSON. The second keeps only the compositions that contain an
ENTRY of a given archetype. :func:`select_query` chooses between them by
the request's structured filters.

Neither query reads a path inside an archetype. They read RM attributes
only: ``e/ehr_id/value`` of the EHR, ``c/uid/value`` of the composition,
``v/commit_audit/time_committed`` of its version, ``en/archetype_node_id``
of an entry, and ``c``, the whole composition. What an entry holds (codes,
quantities, times, subject) is read from that canonical JSON by the
flattener (``ehr_strata.canonical.flatten``), which walks every archetype
generically, and the filters are applied to the flattened records. A filter
on a code, a quantity or an entry time cannot be written as one AQL path:
the element that holds it differs between archetypes, and the entry time of
an entry is the flattener's reading of several RM attributes (ADR-0021). An
archetype filter can be, and is: AQL narrows the compositions, the filter
itself is still applied to every flattened record.

Every value is a parameter (``$ehr_id``, ``$archetype_id``); nothing is
written into a query's text. EHRbase checks an ``$archetype_id`` before it
runs the query and answers 400 for a value it does not take as an
``archetype_node_id`` (:func:`accepts_archetype_id`). A filter on such a
value is not sent, and nothing is read for it. Each query runs on EHRbase 2.40.0
(``tests/integration/test_flat_aql.py``); what was verified about it is in
``docs/openehr-client.md``. Both are ordered by commit time and UID so that
paging with ``offset`` and ``fetch`` is consistent.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from importlib import resources
from typing import Final
from uuid import UUID

from ehr_strata.contracts import StructuredFilter

__all__ = [
    "COLUMNS",
    "COMPOSITIONS_OF_EHR",
    "COMPOSITIONS_WITH_ENTRY",
    "LIBRARY",
    "RM_TYPES",
    "AqlQuery",
    "accepts_archetype_id",
    "select_query",
]

COLUMNS: Final = ("ehr_id", "uid", "committed", "composition")
"""The columns of every query of the library, in order."""

RM_TYPES: Final = frozenset(
    {
        "ACTION",
        "ACTIVITY",
        "ADMIN_ENTRY",
        "ARCHETYPED",
        "ARCHETYPE_ID",
        "ATTESTATION",
        "AUDIT_DETAILS",
        "CLUSTER",
        "CODE_PHRASE",
        "COMPOSITION",
        "DV_BOOLEAN",
        "DV_CODED_TEXT",
        "DV_COUNT",
        "DV_DATE",
        "DV_DATE_TIME",
        "DV_DURATION",
        "DV_EHR_URI",
        "DV_IDENTIFIER",
        "DV_INTERVAL",
        "DV_MULTIMEDIA",
        "DV_ORDINAL",
        "DV_PARAGRAPH",
        "DV_PARSABLE",
        "DV_PROPORTION",
        "DV_QUANTITY",
        "DV_SCALE",
        "DV_STATE",
        "DV_TEXT",
        "DV_TIME",
        "DV_URI",
        "EHR_STATUS",
        "ELEMENT",
        "EVALUATION",
        "EVENT_CONTEXT",
        "FEEDER_AUDIT",
        "FEEDER_AUDIT_DETAILS",
        "FOLDER",
        "GENERIC_ENTRY",
        "GENERIC_ID",
        "HIER_OBJECT_ID",
        "HISTORY",
        "INSTRUCTION",
        "INSTRUCTION_DETAILS",
        "INTERNET_ID",
        "INTERVAL",
        "INTERVAL_EVENT",
        "ISM_TRANSITION",
        "ITEM_LIST",
        "ITEM_SINGLE",
        "ITEM_TABLE",
        "ITEM_TREE",
        "LINK",
        "LOCATABLE_REF",
        "OBJECT_REF",
        "OBJECT_VERSION_ID",
        "OBSERVATION",
        "ORIGINAL_VERSION",
        "PARTICIPATION",
        "PARTY_IDENTIFIED",
        "PARTY_REF",
        "PARTY_RELATED",
        "PARTY_SELF",
        "POINT_EVENT",
        "REFERENCE_RANGE",
        "SECTION",
        "TEMPLATE_ID",
        "TERMINOLOGY_ID",
        "TERM_MAPPING",
        "UUID",
    }
)
"""The RM types EHRbase 2.40.0 takes in an archetype ID ``openEHR-EHR-<type>.<rest>``.

Measured by sending every class of the openEHR RM (and some other names)
as ``$archetype_id``; the others are answered 400 "Archetype id for
unsupported/unknown RM type" (``docs/openehr-client.md``).
"""

_ARCHETYPE_ID_PREFIX: Final = "openEHR-EHR-"
_NODE_ID_PREFIXES: Final = ("at", "id")


def accepts_archetype_id(value: str) -> bool:
    """Return whether EHRbase 2.40.0 takes ``value`` for ``en/archetype_node_id`` in AQL.

    It takes a value that starts with ``at`` or ``id``, whatever follows,
    and a value ``openEHR-EHR-<type>.<rest>`` whose ``<type>`` (up to the
    first dot) is one of :data:`RM_TYPES`, whatever ``<rest>`` is. Every
    other value it answers 400 (``tests/support/archetype_values.py`` holds
    the measured cases, which the integration tests check against EHRbase).
    """
    if value.startswith(_NODE_ID_PREFIXES):
        return True
    if not value.startswith(_ARCHETYPE_ID_PREFIX):
        return False
    rm_type, dot, _ = value.removeprefix(_ARCHETYPE_ID_PREFIX).partition(".")
    return bool(dot) and rm_type in RM_TYPES


@dataclass(frozen=True, slots=True)
class AqlQuery:
    """One query of the library: its text and what it reads."""

    name: str
    """The file name without ``.aql``."""
    text: str
    """The AQL, as sent to ``POST /query/aql``."""
    description: str
    reads: tuple[str, ...]
    """The AQL paths the query reads. None is a path inside an archetype."""


def _load(name: str, description: str, reads: tuple[str, ...]) -> AqlQuery:
    text = resources.files(__name__).joinpath(f"{name}.aql").read_text(encoding="utf-8")
    return AqlQuery(name=name, text=text.strip(), description=description, reads=reads)


_READS: Final = ("e/ehr_id/value", "c/uid/value", "v/commit_audit/time_committed", "c")

COMPOSITIONS_OF_EHR: Final = _load(
    "compositions_of_ehr",
    "Every composition of the EHR $ehr_id: version UID, commit time, canonical JSON.",
    _READS,
)
COMPOSITIONS_WITH_ENTRY: Final = _load(
    "compositions_with_entry",
    "The compositions of the EHR $ehr_id that contain an ENTRY of archetype "
    "$archetype_id, once each: version UID, commit time, canonical JSON.",
    (*_READS, "en/archetype_node_id"),
)
LIBRARY: Final = (COMPOSITIONS_OF_EHR, COMPOSITIONS_WITH_ENTRY)
"""Every query of the library."""


def select_query(
    ehr_id: UUID, filters: Iterable[StructuredFilter]
) -> tuple[AqlQuery, dict[str, str]] | None:
    """Return the query for ``filters`` and its parameters, or ``None`` if nothing can match.

    With no archetype among the filters, every composition of the EHR is
    read. With one archetype (named by one filter or several), only the
    compositions with an entry of that archetype. Filters that name two
    archetypes match no entry, since an entry has one archetype; then there
    is nothing to read. Nor is there for an archetype EHRbase does not take
    as a node id (:func:`accepts_archetype_id`), which it would answer 400.
    The other conditions of the filters are applied to the flattened
    records, never here.
    """
    archetypes = {f.archetype_node_id for f in filters if f.archetype_node_id is not None}
    params = {"ehr_id": str(ehr_id)}
    if not archetypes:
        return COMPOSITIONS_OF_EHR, params
    if len(archetypes) > 1:
        return None
    (archetype,) = archetypes
    if not accepts_archetype_id(archetype):
        return None
    return COMPOSITIONS_WITH_ENTRY, params | {"archetype_id": archetype}
