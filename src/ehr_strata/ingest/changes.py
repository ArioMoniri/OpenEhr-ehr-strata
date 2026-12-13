"""Change detection over AQL on ``VERSION`` (ADR-0008).

Two reads, both through the openEHR REST API and nothing else:

- :func:`read_changes` runs the change query of ADR-0008: every live
  composition version whose ``commit_audit/time_committed`` is at or after a
  given instant, in (commit time, version UID) order, paged by keyset.
  The worker asks from ``watermark - overlap`` (:func:`window_start`),
  because EHRbase stamps a commit with the time its request *started*: a
  long contribution becomes visible with a commit time in the past.
- :func:`read_live_versions` lists the latest version of every live
  composition, paged by keyset on the version UID. AQL never shows a
  deletion (a deleted composition simply stops appearing, and
  ``ALL_VERSIONS`` is refused), so deletions are found by comparing this
  list with the index.

Commit times come back as ``DV_DATE_TIME`` objects whose strings do not sort
(EHRbase drops trailing zeros of the fraction); they are parsed to aware
datetimes. Parameters are sent with microseconds and a UTC offset. Both
queries select only what change detection needs: identifiers and commit
audit, never content.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID

from ehr_strata.canonical import versioned_object_id
from ehr_strata.contracts.records import ensure_aware
from ehr_strata.openehr import AqlResult, ProtocolError
from ehr_strata.openehr.models import parse_datetime

EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
"""Where the window starts when the index has no watermark yet: everything is read."""

DEFAULT_OVERLAP: Final = timedelta(minutes=5)
"""How far before the watermark each change read starts.

It must be longer than the longest write request EHRbase serves: a
contribution of 400 compositions took about 3 s on the Compose stack. Rows in
the overlap are read again on every cycle and cost a fetch and a comparison,
never a write, when nothing changed."""

DEFAULT_PAGE_SIZE: Final = 1000

_SELECT: Final = (
    "SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid, "
    "v/commit_audit/time_committed AS committed, "
    "v/commit_audit/change_type/defining_code/code_string AS change_type "
    "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c "
)
_FROM: Final = "WHERE v/commit_audit/time_committed >= $from "
_ORDER: Final = "ORDER BY v/commit_audit/time_committed ASC, v/uid/value ASC"

CHANGE_QUERY: Final = _SELECT + _FROM + _ORDER
"""The change query of ADR-0008, first page."""

CHANGE_QUERY_AFTER: Final = (
    _SELECT + _FROM + "AND (v/commit_audit/time_committed > $after_time OR "
    "(v/commit_audit/time_committed = $after_time AND v/uid/value > $after_uid)) " + _ORDER
)
"""The change query, every page after the first: keyset on the last row read."""

_LIVE_SELECT: Final = (
    "SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid, "
    "v/commit_audit/time_committed AS committed "
    "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c "
)
_LIVE_ORDER: Final = "ORDER BY v/uid/value ASC"

LIVE_QUERY: Final = _LIVE_SELECT + _LIVE_ORDER
"""The latest version of every live composition, first page."""

LIVE_QUERY_AFTER: Final = _LIVE_SELECT + "WHERE v/uid/value > $after_uid " + _LIVE_ORDER
"""The live listing, every page after the first."""


class AqlSource(Protocol):
    """What change detection needs of ``ehr_strata.openehr.OpenEhrClient``."""

    async def query(
        self,
        q: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        offset: int | None = None,
        fetch: int | None = None,
    ) -> AqlResult:
        """Run one AQL query; see ``OpenEhrClient.query``."""
        ...


@dataclass(frozen=True, slots=True)
class VersionRow:
    """One composition version as AQL over ``VERSION`` lists it."""

    ehr_id: UUID
    uid: str
    """The version UID, ``<uuid>::<system id>::<version>``."""
    committed: datetime
    """``commit_audit/time_committed``: when the request that stored it started."""
    change_type: str | None = None
    """Code of the change type (249 creation, 251 modification); ``None`` in the live listing."""

    @property
    def versioned_object_id(self) -> str:
        """The UUID part of ``uid``, in lower case, as the index stores it."""
        return versioned_object_id(self.uid)


def instant(moment: datetime) -> str:
    """Write ``moment`` as an AQL parameter: ISO 8601 with microseconds and offset.

    Raises:
        ValueError: if ``moment`` is naive.
    """
    return ensure_aware(moment).isoformat(timespec="microseconds")


def window_start(watermark: datetime | None, overlap: timedelta) -> datetime:
    """Return where a change read starts: ``watermark - overlap``, or :data:`EPOCH`.

    Raises:
        ValueError: if ``overlap`` is negative or ``watermark`` is naive.
    """
    if overlap < timedelta(0):
        raise ValueError("overlap must not be negative")
    if watermark is None:
        return EPOCH
    return ensure_aware(watermark) - overlap


def _rows(result: AqlResult, with_change_type: bool) -> list[VersionRow]:
    """Parse a result set of :data:`CHANGE_QUERY` or :data:`LIVE_QUERY`."""
    rows = []
    try:
        for record in result.records():
            rows.append(
                VersionRow(
                    ehr_id=UUID(record["ehr_id"]),
                    uid=record["uid"],
                    committed=parse_datetime(record["committed"]["value"]),
                    change_type=record["change_type"] if with_change_type else None,
                )
            )
            versioned_object_id(record["uid"])
    except (KeyError, TypeError, ValueError):
        # The texts of these errors may quote the row; none of it is kept.
        raise ProtocolError("an AQL row over VERSION is not as expected") from None
    return rows


def _check_advance(keys: list[Any], previous: Any) -> None:
    """Refuse a page whose keys do not strictly follow ``previous`` and each other.

    Without this a server, or a reader, that repeats a page would be paged
    forever.
    """
    for key in keys:
        if previous is not None and not key > previous:
            raise ProtocolError("the keyset of an AQL page over VERSION did not advance")
        previous = key


def _check_page_size(page_size: int) -> None:
    if page_size < 1:
        raise ValueError("page_size must be at least 1")


async def read_changes(
    cdr: AqlSource, since: datetime, *, page_size: int = DEFAULT_PAGE_SIZE
) -> list[VersionRow]:
    """Return every live composition version committed at or after ``since``.

    Rows are in (commit time, version UID) order. Pages are asked for by
    keyset, so rows committed while paging cannot shift them; versions of
    one contribution share one commit time and are told apart by UID.

    Raises:
        ValueError: if ``since`` is naive or ``page_size`` is below 1.
        ProtocolError: if a row is not what the query selects.
        OpenEhrError: if EHRbase refuses the query or cannot be reached.
    """
    _check_page_size(page_size)
    start = instant(since)
    found: list[VersionRow] = []
    page = _rows(await cdr.query(CHANGE_QUERY, {"from": start}, fetch=page_size), True)
    previous: tuple[datetime, str] | None = None
    while True:
        keys = [(row.committed, row.uid) for row in page]
        _check_advance(keys, previous)
        found.extend(page)
        if len(page) < page_size:
            return found
        previous = keys[-1]
        last = page[-1]
        parameters = {"from": start, "after_time": instant(last.committed), "after_uid": last.uid}
        page = _rows(await cdr.query(CHANGE_QUERY_AFTER, parameters, fetch=page_size), True)


async def read_live_versions(
    cdr: AqlSource, *, page_size: int = DEFAULT_PAGE_SIZE
) -> dict[str, VersionRow]:
    """Return the latest version of every live composition, by versioned object ID.

    A deleted composition is not in the result. Pages are asked for by keyset
    on the version UID, so a composition created or deleted while paging
    cannot make another one drop out of the list.

    Raises:
        ValueError: if ``page_size`` is below 1.
        ProtocolError: if a row is not what the query selects.
        OpenEhrError: if EHRbase refuses the query or cannot be reached.
    """
    _check_page_size(page_size)
    found: dict[str, VersionRow] = {}
    page = _rows(await cdr.query(LIVE_QUERY, fetch=page_size), False)
    previous: str | None = None
    while True:
        keys = [row.uid for row in page]
        _check_advance(keys, previous)
        if keys:
            previous = keys[-1]
        for row in page:
            found[row.versioned_object_id] = row
        if len(page) < page_size:
            return found
        page = _rows(
            await cdr.query(LIVE_QUERY_AFTER, {"after_uid": page[-1].uid}, fetch=page_size),
            False,
        )


__all__ = [
    "CHANGE_QUERY",
    "CHANGE_QUERY_AFTER",
    "DEFAULT_OVERLAP",
    "DEFAULT_PAGE_SIZE",
    "EPOCH",
    "LIVE_QUERY",
    "LIVE_QUERY_AFTER",
    "AqlSource",
    "VersionRow",
    "instant",
    "read_changes",
    "read_live_versions",
    "window_start",
]
