"""Structured filters on their way from a request to the index (issue 33).

A ``RetrievalRequest`` carries ``StructuredFilter``s; every entry item of a
result must match every one of them (ADR-0022). This module is the one place
a retriever turns them into index queries.

What a filter means is the contract's: ``StructuredFilter.matches`` and
``QuantityPredicate.matches`` in ``ehr_strata.contracts.index`` (ADR-0017).
Stated once more, because the tests of this module pin each point on the
real database:

- Conditions of one filter, and the filters of a tuple, combine with AND. A
  filter with nothing set, and an empty tuple, restrict nothing.
- A code is compared by ``terminology`` and ``code`` only, exactly; it
  matches one of the record's codes or the code of one of its quantities.
- ``archetype_node_id`` is compared exactly with the entry's archetype ID.
- A ``QuantityPredicate`` holds when one quantity of the record has the
  name and/or code asked for, exactly the same ``units`` string (no case
  folding, no Unicode normalisation, no trimming, no conversion), and a
  magnitude that satisfies the operator as a double precision number.
  ``between`` includes both bounds. NaN and infinite bounds, a ``between``
  whose upper bound is below its lower one, and a predicate with neither
  name nor code are refused when the predicate is built.
- ``time_from`` is inclusive and ``time_to`` exclusive; instants carry a
  UTC offset and are compared as instants. A record without an entry time
  matches no filter that sets either; an empty range is refused when the
  filter is built.

Where the SQL is. The index store already translates filters into SQL over
the ``records``, ``codes`` and ``quantities`` tables of one tier schema
(``ehr_strata.index.store``, through ``PostgresIndexStore.search_sql``): the
schema name comes from the store's fixed tuple of the three tier schemas,
every value is a bound parameter, magnitudes are cast to ``float8``. This
module does not translate a second time, because two translations of one
meaning could drift apart. It builds on the store's: a retriever builds its
``TierQuery`` with :func:`filtered_query` and runs it with
``IndexStore.search``. A filtered statement for one tier reads that tier's
tables only, so a Tier 2 row can never influence a Tier 0 or Tier 1 result,
and a store without the Tier 2 scope never reads Tier 2 (project rule 6).

What this module adds is the one check the contract cannot make:
PostgreSQL text cannot hold the NUL character, and a string with a lone
surrogate cannot be encoded as UTF-8 at all, so no stored value is either
and a filter that compares one can never match. Sent to the database, such
a value is an error, not an empty result; :func:`check_filters` refuses it
before any query is built. The index store makes the same check with this
module's field list (it calls :func:`check_filters`), so a caller that builds
a ``TierQuery`` without :func:`filtered_query` gets the same
``FilterValueError`` from the store, never the database's error (issue 94,
ADR-0017).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from uuid import UUID

from ehr_strata.contracts import CanonicalRecord, StructuredFilter, TierQuery

__all__ = [
    "FilterValueError",
    "check_filters",
    "compared_fields",
    "compared_strings",
    "filtered_query",
    "matches_all",
]

_NUL = "\x00"


class FilterValueError(ValueError):
    """A filter compares a value that no stored record can hold.

    Raised before any query is built. A ``ValueError``, so the API answers
    it as invalid input.
    """


def compared_fields(f: StructuredFilter) -> tuple[tuple[str, str], ...]:
    """Return every string ``f`` compares with a stored value, with the name of its field.

    In a fixed order: ``code.terminology``, ``code.code``,
    ``archetype_node_id``, ``quantity.name``, ``quantity.code.terminology``,
    ``quantity.code.code``, ``quantity.units``; a field that is not set is
    left out. These are the values the store sends as parameters.
    ``display`` and ``path`` of a code are not compared and are not listed.
    :func:`compared_strings` and :func:`check_filters` both read this list.
    """
    fields: list[tuple[str, str]] = []
    if f.code is not None:
        fields += [("code.terminology", f.code.terminology), ("code.code", f.code.code)]
    if f.archetype_node_id is not None:
        fields.append(("archetype_node_id", f.archetype_node_id))
    if f.quantity is not None:
        p = f.quantity
        if p.name is not None:
            fields.append(("quantity.name", p.name))
        if p.code is not None:
            fields += [
                ("quantity.code.terminology", p.code.terminology),
                ("quantity.code.code", p.code.code),
            ]
        fields.append(("quantity.units", p.units))
    return tuple(fields)


def compared_strings(f: StructuredFilter) -> tuple[str, ...]:
    """Return the values of :func:`compared_fields`, in the same order."""
    return tuple(value for _, value in compared_fields(f))


def _unstorable(value: str) -> str | None:
    """Return why the index can never hold ``value``, or ``None`` if it can."""
    if _NUL in value:
        return "contains NUL, which PostgreSQL text cannot hold"
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return "cannot be encoded as UTF-8 (it holds a lone surrogate)"
    return None


def check_filters(filters: Iterable[StructuredFilter]) -> tuple[StructuredFilter, ...]:
    """Return ``filters`` as a tuple, unchanged, after checking that each can reach the index.

    Every compared string (see :func:`compared_fields`) must be one the
    database can store: no NUL, and encodable as UTF-8. Any other string,
    however hostile, passes: it is a bound parameter and compared as data.

    Raises:
        FilterValueError: if a compared string contains NUL or a lone
            surrogate; the message names the filter and the field.
    """
    checked = tuple(filters)
    for position, f in enumerate(checked):
        for field, value in compared_fields(f):
            reason = _unstorable(value)
            if reason is not None:
                raise FilterValueError(f"filter {position}: {field} {reason}")
    return checked


def filtered_query(
    ehr_id: UUID,
    filters: Iterable[StructuredFilter],
    *,
    k: int,
    vector: Sequence[float] | None = None,
    text: str | None = None,
    include_past: bool = False,
) -> TierQuery:
    """Return the ``TierQuery`` for one EHR that carries ``filters``, checked.

    With neither ``vector`` nor ``text`` the query is a pure filter: the
    store orders it by entry time, newest first. Every rule of ``TierQuery``
    still holds; in particular ``include_past`` cannot be combined with
    ``vector`` (ADR-0013).

    Raises:
        FilterValueError: as :func:`check_filters`.
        pydantic.ValidationError: if the query breaks a rule of ``TierQuery``.
    """
    return TierQuery(
        ehr_id=ehr_id,
        vector=None if vector is None else tuple(vector),
        text=text,
        filters=check_filters(filters),
        k=k,
        include_past=include_past,
    )


def matches_all(filters: Iterable[StructuredFilter], record: CanonicalRecord) -> bool:
    """Return whether ``record`` matches every filter: the reference meaning of a tuple.

    An empty tuple matches every record. The store's SQL selects exactly the
    stored records for which this is true; the integration tests compare the
    two.
    """
    return all(f.matches(record) for f in filters)
