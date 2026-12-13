"""Time weighting of retrieval scores: recency and primacy (issue #34, ADR-0022).

Pure functions over their arguments: no clock, no I/O, no randomness. The
reference instant ``as_of`` is an argument and, like every entry time, must
carry a UTC offset. The weights come from the contract's ``TimeWeighting``
and are validated by the contract, not again by rules of this module.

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
argument: a weight depends only on the entry times the caller passes, so
the caller passes the candidates its scope allows and nothing else (project
rule 6). Adding an entry dated no earlier than the earliest one changes no
other entry's factor; the result does not depend on the order of the set.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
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

_ONE_DAY: Final[timedelta] = timedelta(days=1)


def _checked(weighting: TimeWeighting) -> TimeWeighting:
    """Validate ``weighting`` again with the contract's own rules.

    A ``TimeWeighting`` built with ``model_construct`` skips validation;
    validating its fields again refuses exactly what the contract refuses.
    """
    return TimeWeighting.model_validate(weighting.model_dump())


def _clamped(entry_time: datetime, as_of: datetime) -> datetime:
    return min(ensure_aware(entry_time), as_of)


def _decay(days: float, half_life_days: float) -> float:
    """Return ``2 ** (-days / half_life_days)`` for ``days >= 0``, in ``[0, 1]``."""
    # A tiny half-life can make the quotient infinite; exp2(-inf) is 0.0.
    return math.exp2(-(days / half_life_days))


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
    as_of = ensure_aware(as_of)
    if entry_time is None:
        return NEUTRAL_WEIGHT
    age_days = (as_of - _clamped(entry_time, as_of)) / _ONE_DAY
    return _decay(age_days, weighting.half_life_days)


def earliest_entry_time(entry_times: Iterable[datetime | None], as_of: datetime) -> datetime | None:
    """Return the anchor of primacy: the earliest dated entry time, clamped to ``as_of``.

    Entries with no time are ignored; ``None`` if no entry is dated.

    Raises:
        ValueError: if ``as_of`` or an entry time has no UTC offset.
    """
    as_of = ensure_aware(as_of)
    dated = [_clamped(t, as_of) for t in entry_times if t is not None]
    return min(dated) if dated else None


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
    An entry with no time gets ``NEUTRAL_WEIGHT``, whatever the anchor. The
    result is in ``[0, 1]``.

    Raises:
        ValueError: if an instant has no UTC offset, or if ``earliest`` is
            after ``entry_time`` or ``None`` while ``entry_time`` is dated:
            then it is not the anchor of a set that holds the entry.
        pydantic.ValidationError: if ``weighting`` breaks the contract.
    """
    weighting = _checked(weighting)
    as_of = ensure_aware(as_of)
    anchor = None if earliest is None else _clamped(earliest, as_of)
    if entry_time is None:
        return NEUTRAL_WEIGHT
    entry = _clamped(entry_time, as_of)
    if anchor is None:
        raise ValueError("earliest is None, but a set that holds a dated entry has an anchor")
    if anchor > entry:
        raise ValueError(f"earliest {anchor.isoformat()} is after the entry {entry.isoformat()}")
    return _decay((entry - anchor) / _ONE_DAY, weighting.half_life_days)


def time_factors(
    entry_times: Sequence[datetime | None], as_of: datetime, weighting: TimeWeighting
) -> tuple[float, ...]:
    """Return the time factor of every entry of one candidate set, in its order.

    ``f = (1 + recency * r + primacy * p) / (1 + recency + primacy)``, with
    ``r`` and ``p`` from ``recency_weight`` and ``primacy_weight`` and the
    primacy anchored at the earliest dated entry of ``entry_times``. Each
    factor is finite and in ``(0, 1]``; with both weights zero every factor
    is exactly 1. The set is the argument and nothing else: pass only the
    entries the caller may see.

    Raises:
        ValueError: if ``as_of`` or an entry time has no UTC offset.
        pydantic.ValidationError: if ``weighting`` breaks the contract.
    """
    weighting = _checked(weighting)
    as_of = ensure_aware(as_of)
    anchor = earliest_entry_time(entry_times, as_of)
    # Scale the three coefficients by the largest so that no sum overflows,
    # however large the weights; the quotient is the same.
    scale = max(1.0, weighting.recency, weighting.primacy)
    constant = 1.0 / scale
    w_recency = weighting.recency / scale
    w_primacy = weighting.primacy / scale
    total = constant + w_recency + w_primacy
    factors: list[float] = []
    for entry_time in entry_times:
        r = recency_weight(entry_time, as_of, weighting)
        p = primacy_weight(entry_time, anchor, as_of, weighting)
        factor = (constant + w_recency * r + w_primacy * p) / total
        factors.append(min(1.0, factor))
    return tuple(factors)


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
    factors are those of ``time_factors`` over ``entry_times``. A relevance
    is a finite ranking signal of at least zero; the score is then finite
    and at most the relevance. With both weights zero the scores are the
    relevances, unchanged. With recency only, of two entries of equal
    relevance the newer never scores below the older.

    Raises:
        ValueError: if the sequences differ in length, a relevance is
            negative, not finite or not a number, or an instant has no UTC
            offset.
        pydantic.ValidationError: if ``weighting`` breaks the contract.
    """
    if len(relevances) != len(entry_times):
        raise ValueError(
            f"{len(relevances)} relevances and {len(entry_times)} entry times: "
            "the lengths must be equal"
        )
    checked = [_relevance(value) for value in relevances]
    factors = time_factors(entry_times, as_of, weighting)
    return tuple(relevance * factor for relevance, factor in zip(checked, factors, strict=True))
