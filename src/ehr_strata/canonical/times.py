"""Reading openEHR date/time strings into timezone-aware datetimes (ADR-0021).

openEHR allows partial dates and times (``2019``, ``2019-06``,
``2019-06-01T10``) and date/times without a UTC offset. The record contract
accepts only timezone-aware datetimes (ADR-0015, rule 1), so a value is
completed as follows:

- no offset: the given default offset is used (the flattener passes the
  offset of the composition's start time if it has one, otherwise UTC);
- partial: the earliest instant of the period it names;
- more than six digits of a fraction of a second: cut to microseconds.

:func:`parse_date_time` says whether any of this happened, so that the caller
can keep the original string next to the completed value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone, tzinfo

_EXTENDED = re.compile(
    r"(?P<year>[0-9]{4})"
    r"(?:-(?P<month>[0-9]{2})"
    r"(?:-(?P<day>[0-9]{2})"
    r"(?:T(?P<hour>[0-9]{2})"
    r"(?::(?P<minute>[0-9]{2})"
    r"(?::(?P<second>[0-9]{2})(?:[.,](?P<fraction>[0-9]+))?)?)?"
    r"(?P<offset>Z|[+-][0-9]{2}(?::?[0-9]{2})?)?"
    r")?)?)?"
)
_BASIC = re.compile(
    r"(?P<year>[0-9]{4})(?P<month>[0-9]{2})(?P<day>[0-9]{2})"
    r"(?:T(?P<hour>[0-9]{2})"
    r"(?:(?P<minute>[0-9]{2})"
    r"(?:(?P<second>[0-9]{2})(?:[.,](?P<fraction>[0-9]+))?)?)?"
    r"(?P<offset>Z|[+-][0-9]{2}(?:[0-9]{2})?)?"
    r")?"
)
_OFFSET = re.compile(r"(?P<sign>[+-])(?P<hours>[0-9]{2}):?(?P<minutes>[0-9]{2})?")


@dataclass(frozen=True, slots=True)
class ParsedTime:
    """A date/time read from an openEHR string.

    ``completed`` is true when the string had no UTC offset, was partial, or
    had a fraction finer than a microsecond, so that ``value`` is not exactly
    what the string says.
    """

    value: datetime
    completed: bool
    has_offset: bool
    """Whether the string states its UTC offset."""


def _offset(text: str | None) -> tzinfo | None:
    if text is None:
        return None
    if text == "Z":
        return UTC
    match = _OFFSET.fullmatch(text)
    if match is None:  # pragma: no cover - the outer patterns admit only these forms
        return None
    delta = timedelta(hours=int(match["hours"]), minutes=int(match["minutes"] or 0))
    if delta >= timedelta(hours=24):
        raise ValueError("offset out of range")
    return timezone(-delta if match["sign"] == "-" else delta)


def parse_date_time(text: object, default_offset: tzinfo = UTC) -> ParsedTime | None:
    """Read an ISO 8601 date or date/time as openEHR writes it.

    Returns ``None`` for anything that is not such a string or names no real
    instant (month 13, hour 25). Never raises.
    """
    if not isinstance(text, str):
        return None
    match = _EXTENDED.fullmatch(text) or _BASIC.fullmatch(text)
    if match is None:
        return None
    parts = match.groupdict()
    fraction = parts["fraction"] or ""
    try:
        offset = _offset(parts["offset"])
        value = datetime(
            int(parts["year"]),
            int(parts["month"] or 1),
            int(parts["day"] or 1),
            int(parts["hour"] or 0),
            int(parts["minute"] or 0),
            int(parts["second"] or 0),
            int((fraction + "000000")[:6]),
            tzinfo=offset if offset is not None else default_offset,
        )
    except ValueError:
        return None
    completed = offset is None or parts["second"] is None or len(fraction) > 6
    return ParsedTime(value=value, completed=completed, has_offset=offset is not None)
