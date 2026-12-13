"""Time weighting of retrieval scores: recency and primacy (issue #34, ADR-0022).

Pure functions over their arguments: no clock, no I/O, no randomness. The
reference instant ``as_of`` is an argument and, like every entry time, must
carry a UTC offset. Every instant is read as an instant, never as a wall
clock: Python subtracts and compares two datetimes that share one tzinfo
object by their wall clocks, ignoring offset and fold, so each is first
turned into microseconds since the UTC epoch. The weights come from the
contract's ``TimeWeighting`` and are validated by the contract, once per
call, not again by rules of this module.

The formulas, with ages and distances in days and ``h`` the half-life:

* an entry time after ``as_of`` is clamped to ``as_of``: ``t' = min(t, as_of)``;
* recency ``r = 2 ** (-(as_of - t') / h)``, in ``[0, 1]``, 1 at ``as_of``;
* primacy ``p = 2 ** (-(t' - t0) / h)``, where ``t0`` is the earliest clamped
  time among the dated entries of the candidate set the caller passes in;
  1 for the earliest entry;
* an entry with no time has ``r = p = NEUTRAL_WEIGHT`` (one half: the value
  of a dated entry one half-life from the anchor);
* the time factor, with weights ``wr`` and ``wp``,
  ``f = (1 + wr * r + wp * p) / (1 + wr + wp)``, in ``(0, 1]``; exactly 1
  when both weights are zero;
* the score is ``relevance * f``, for a finite relevance of at least zero.

The score is a ranking signal and nothing else. It orders items for
reading; it says nothing about what an entry means clinically, and an
older or newer entry is not judged more or less important by it (project
rule 4).

Primacy is relative to the candidate set, and the set is an explicit
argument: a weight depends only on the entry times the caller passes. The
set is one searched tier's candidates within the caller's scope, after the
filters and before the ``k_per_tier`` cut-off, never several tiers at once
(see ``time_factors``). Adding an entry dated no earlier than the earliest
one changes no other entry's factor; the result does not depend on the
order of the set.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final

from ehr_strata.contracts.records import ensure_aware
from ehr_strata.contracts.retrieval import TimeWeighting

__all__ = [
    "NEUTRAL_WEIGHT",
    "earliest_entry_time",
    "primacy_weight",
    "recency_weight",
    "time_factors",
    "time_weighted_scores",
]

NEUTRAL_WEIGHT: Final[float] = 0.5
"""Recency and primacy of an entry with no time.

One half is what a dated entry has at one half-life from the anchor (before
``as_of`` for recency, after the earliest entry for primacy): the middle of
the range of either weight. An undated entry is then neither placed above
every dated entry nor below every one; it ranks with those about a
half-life from the anchor."""

_EPOCH: Final[datetime] = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND: Final[timedelta] = timedelta(microseconds=1)
_MICROSECONDS_PER_DAY: Final[int] = 86_400_000_000


def _checked(weighting: TimeWeighting) -> TimeWeighting:
    """Validate ``weighting`` again with the contract's own rules.

    A ``TimeWeighting`` built with ``model_construct`` skips validation;
    validating its fields again refuses exactly what the contract refuses.
    """
    return TimeWeighting.model_validate(weighting.model_dump())


def _instant(value: datetime) -> int:
    """Return ``value`` as whole microseconds since the UTC epoch.

    Subtracting the UTC epoch, whose tzinfo is never the value's own zone
    object unless that is UTC itself, makes Python use ``utcoffset()``,
    fold included, so the result is the instant and not the wall clock.
    Unlike ``astimezone(UTC)`` it cannot overflow at the ends of the
    datetime range. The integer is exact, so comparisons are too.

    Raises:
        ValueError: if ``value`` has no UTC offset.
    """
    return (ensure_aware(value) - _EPOCH) // _MICROSECOND


def _decay(microseconds: int, half_life_days: float) -> float:
    """Return ``2 ** (-days / half_life_days)`` for a duration of at least zero."""
    days = microseconds / _MICROSECONDS_PER_DAY
    # A tiny half-life can make the quotient infinite; exp2(-inf) is 0.0.
    return math.exp2(-(days / half_life_days))


def _recency(entry: int | None, as_of: int, half_life_days: float) -> float:
    if entry is None:
        return NEUTRAL_WEIGHT
    return _decay(as_of - min(entry, as_of), half_life_days)


def _primacy(entry: int | None, anchor: int | None, as_of: int, half_life_days: float) -> float:
    if entry is None:
        return NEUTRAL_WEIGHT
    entry = min(entry, as_of)
    if anchor is None:
        raise ValueError("earliest is None, but a set that holds a dated entry has an anchor")
    anchor = min(anchor, as_of)
    if anchor > entry:
        raise ValueError("earliest is after the entry: it is not the anchor of a set holding it")
    return _decay(entry - anchor, half_life_days)


def recency_weight(entry_time: datetime | None, as_of: datetime, weighting: TimeWeighting) -> float:
    """Return the recency of one entry: exponential decay from ``as_of``.

    ``2 ** (-age / half_life_days)`` with the age in days, so 1 at ``as_of``
    and one half a half-life before it. An entry after ``as_of`` is weighted
    as if it were at ``as_of``. An entry with no time gets
    ``NEUTRAL_WEIGHT``. The result is in ``[0, 1]``; an age many half-lives
    long gives 0.0, not an error.

    Raises:
        ValueError: if ``as_of`` or ``entry_time`` has no UTC offset.
        pydantic.ValidationError: if ``weighting`` breaks the contract.
    """
    weighting = _checked(weighting)
    entry = None if entry_time is None else _instant(entry_time)
    return _recency(entry, _instant(as_of), weighting.half_life_days)


def _earliest(entries: Iterable[int | None], as_of: int) -> int | None:
    dated = [min(entry, as_of) for entry in entries if entry is not None]
    return min(dated) if dated else None


def earliest_entry_time(entry_times: Iterable[datetime | None], as_of: datetime) -> datetime | None:
    """Return the anchor of primacy: the earliest dated entry time, clamped to ``as_of``.

    The earliest instant, not the earliest wall clock; it is returned as
    given (``as_of`` itself if every dated entry is after it). Entries with
    no time are ignored; ``None`` if no entry is dated.

    Raises:
        ValueError: if ``as_of`` or an entry time has no UTC offset.
    """
    reference = _instant(as_of)
    best: tuple[int, datetime] | None = None
    for entry_time in entry_times:
        if entry_time is None:
            continue
        instant = _instant(entry_time)
        candidate = (instant, entry_time) if instant < reference else (reference, as_of)
        if best is None or candidate[0] < best[0]:
            best = candidate
    return None if best is None else best[1]


def primacy_weight(
    entry_time: datetime | None,
    earliest: datetime | None,
    as_of: datetime,
    weighting: TimeWeighting,
) -> float:
    """Return the primacy of one entry: exponential decay from the earliest entry.

    ``2 ** (-(t - earliest) / half_life_days)`` with the distance in days,
    so 1 for the earliest entry of the candidate set and one half a
    half-life after it. ``earliest`` is the anchor of the set, as
    ``earliest_entry_time`` returns it; both times are clamped to ``as_of``.
    Primacy uses the same ``half_life_days`` as recency. An entry with no
    time gets ``NEUTRAL_WEIGHT``, whatever the anchor. The result is in
    ``[0, 1]``.

    Raises:
        ValueError: if an instant has no UTC offset, or if ``earliest`` is
            after ``entry_time`` or ``None`` while ``entry_time`` is dated:
            then it is not the anchor of a set that holds the entry.
        pydantic.ValidationError: if ``weighting`` breaks the contract.
    """
    weighting = _checked(weighting)
    reference = _instant(as_of)
    anchor = None if earliest is None else _instant(earliest)
    entry = None if entry_time is None else _instant(entry_time)
    return _primacy(entry, anchor, reference, weighting.half_life_days)


def _factors(
    entry_times: Sequence[datetime | None], as_of: datetime, weighting: TimeWeighting
) -> tuple[float, ...]:
    """Return the time factors for a weighting that has already been validated."""
    reference = _instant(as_of)
    entries = [None if t is None else _instant(t) for t in entry_times]
    anchor = _earliest(entries, reference)
    half_life = weighting.half_life_days
    # Scale the three coefficients by the largest so that no sum overflows,
    # however large the weights; the quotient is the same. Each product is
    # at most its coefficient and the numerator is summed in the same order
    # as the total, so no factor exceeds 1.
    scale = max(1.0, weighting.recency, weighting.primacy)
    constant = 1.0 / scale
    w_recency = weighting.recency / scale
    w_primacy = weighting.primacy / scale
    total = constant + w_recency + w_primacy
    return tuple(
        (
            constant
            + w_recency * _recency(entry, reference, half_life)
            + w_primacy * _primacy(entry, anchor, reference, half_life)
        )
        / total
        for entry in entries
    )


def time_factors(
    entry_times: Sequence[datetime | None], as_of: datetime, weighting: TimeWeighting
) -> tuple[float, ...]:
    """Return the time factor of every entry of one candidate set, in its order.

    ``f = (1 + recency * r + primacy * p) / (1 + recency + primacy)``, with
    ``r`` and ``p`` from ``recency_weight`` and ``primacy_weight`` and the
    primacy anchored at the earliest dated entry of ``entry_times``. Each
    factor is finite and in ``(0, 1]``; with both weights zero every factor
    is exactly 1.

    The set is the argument and nothing else. A retriever passes one set
    per searched tier: that tier's candidates within the caller's scope,
    after the filters, before the ``k_per_tier`` cut-off and so independent
    of ``k``; never the candidates of several tiers at once, unless
    ``index.merge_tier2`` merges Tier 2 into a shared index. A Tier 2 entry
    must not move the primacy anchor of Tiers 0 and 1 (project rule 6), and
    a set taken after the cut-off would make every score depend on ``k``.
    Adding an earlier record multiplies every other primacy by one
    constant: the order is kept with primacy only, but can change when both
    weights are above zero.

    Raises:
        ValueError: if ``as_of`` or an entry time has no UTC offset.
        pydantic.ValidationError: if ``weighting`` breaks the contract.
    """
    return _factors(entry_times, as_of, _checked(weighting))


def _relevance(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"a relevance is a number, not {value!r}")
    relevance = float(value)
    if not math.isfinite(relevance) or relevance < 0:
        raise ValueError(f"a relevance is finite and not negative, not {value!r}")
    return relevance


def time_weighted_scores(
    relevances: Sequence[float],
    entry_times: Sequence[datetime | None],
    as_of: datetime,
    weighting: TimeWeighting,
) -> tuple[float, ...]:
    """Return ``relevance * time factor`` for every entry of one candidate set.

    ``relevances[i]`` and ``entry_times[i]`` describe the same entry. The
    factors are those of ``time_factors`` over ``entry_times``, which is one
    candidate set as ``time_factors`` describes it. A relevance is a finite
    ranking signal of at least zero; the score is then finite and at most
    the relevance. With both weights zero the scores are the relevances,
    unchanged. With recency only, of two entries of equal relevance the
    newer never scores below the older.

    Raises:
        ValueError: if the sequences differ in length, a relevance is
            negative, not finite or not a number, or an instant has no UTC
            offset.
        pydantic.ValidationError: if ``weighting`` breaks the contract.
    """
    weighting = _checked(weighting)
    if len(relevances) != len(entry_times):
        raise ValueError(
            f"{len(relevances)} relevances and {len(entry_times)} entry times: "
            "the lengths must be equal"
        )
    checked = [_relevance(value) for value in relevances]
    factors = _factors(entry_times, as_of, weighting)
    return tuple(relevance * factor for relevance, factor in zip(checked, factors, strict=True))
