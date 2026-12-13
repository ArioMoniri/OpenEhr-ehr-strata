"""Property tests for the time weighting of retrieval scores (issue #34, ADR-0022)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from ehr_strata.contracts.retrieval import TimeWeighting
from ehr_strata.retrieval.scoring import time_factors, time_weighted_scores

pytestmark = pytest.mark.property

# Offsets strictly inside the range ``timezone`` accepts.
OFFSETS = st.integers(min_value=-(24 * 60 - 1), max_value=24 * 60 - 1).map(
    lambda minutes: timezone(timedelta(minutes=minutes))
)
INSTANTS = st.datetimes(
    min_value=datetime(1, 1, 2), max_value=datetime(9999, 12, 30), timezones=OFFSETS
)
MAYBE_INSTANTS = st.none() | INSTANTS
WEIGHTS = st.floats(min_value=0.0, allow_nan=False, allow_infinity=False)
POSITIVE_WEIGHTS = st.floats(min_value=0.0, exclude_min=True, allow_nan=False, allow_infinity=False)
HALF_LIVES = st.floats(min_value=0.0, exclude_min=True, allow_nan=False, allow_infinity=False)
RELEVANCES = st.floats(min_value=0.0, allow_nan=False, allow_infinity=False)
WEIGHTINGS = st.builds(TimeWeighting, recency=WEIGHTS, primacy=WEIGHTS, half_life_days=HALF_LIVES)
# Ages that do not underflow at the default half-lives used below.
MODERATE = st.datetimes(
    min_value=datetime(2000, 1, 1), max_value=datetime(2030, 1, 1), timezones=OFFSETS
)


@settings(deadline=None)
@given(
    recency=POSITIVE_WEIGHTS,
    half_life=HALF_LIVES,
    relevance=RELEVANCES,
    as_of=INSTANTS,
    first=INSTANTS,
    second=INSTANTS,
    others=st.lists(MAYBE_INSTANTS, max_size=4),
)
def test_with_recency_only_a_newer_entry_never_scores_below_an_older_one(
    recency: float,
    half_life: float,
    relevance: float,
    as_of: datetime,
    first: datetime,
    second: datetime,
    others: list[datetime | None],
) -> None:
    older, newer = sorted([first, second])
    weighting = TimeWeighting(recency=recency, primacy=0.0, half_life_days=half_life)
    scores = time_weighted_scores(
        [relevance] * (2 + len(others)), [older, newer, *others], as_of, weighting
    )
    assert scores[0] <= scores[1]


@settings(deadline=None)
@given(
    recency=st.floats(min_value=0.01, max_value=100.0),
    half_life=st.floats(min_value=30.0, max_value=3650.0),
    relevance=st.floats(min_value=0.01, max_value=100.0),
    as_of=MODERATE,
    newer_age=st.floats(min_value=0.0, max_value=10.0),
    gap=st.floats(min_value=0.0, max_value=10.0),
    offsets=st.tuples(OFFSETS, OFFSETS),
)
def test_with_recency_only_a_clearly_newer_entry_before_as_of_scores_higher(
    recency: float,
    half_life: float,
    relevance: float,
    as_of: datetime,
    newer_age: float,
    gap: float,
    offsets: tuple[timezone, timezone],
) -> None:
    # Ages in half-lives: before as_of, at least an hour apart, and at most
    # about twenty half-lives old, so that the decay is not lost in rounding
    # against the constant part of the factor.
    newer = as_of - timedelta(days=newer_age * half_life)
    older = newer - max(timedelta(days=gap * half_life), timedelta(hours=1))
    weighting = TimeWeighting(recency=recency, primacy=0.0, half_life_days=half_life)
    old_score, new_score = time_weighted_scores(
        [relevance, relevance],
        [older.astimezone(offsets[0]), newer.astimezone(offsets[1])],
        as_of,
        weighting,
    )
    assert old_score < new_score


@settings(deadline=None)
@given(
    half_life=HALF_LIVES,
    relevance=RELEVANCES,
    as_of=INSTANTS,
    times=st.lists(MAYBE_INSTANTS, min_size=1, max_size=8),
)
def test_with_primacy_only_the_earliest_entry_scores_highest(
    half_life: float,
    relevance: float,
    as_of: datetime,
    times: list[datetime | None],
) -> None:
    dated = [t for t in times if t is not None]
    assume(dated)
    weighting = TimeWeighting(recency=0.0, primacy=1.0, half_life_days=half_life)
    scores = time_weighted_scores([relevance] * len(times), times, as_of, weighting)
    earliest = scores[times.index(min(dated))]
    assert all(earliest >= score for score in scores)


@settings(deadline=None)
@given(
    primacy=st.floats(min_value=0.01, max_value=100.0),
    half_life=st.floats(min_value=1.0, max_value=3650.0),
    as_of=MODERATE,
    times=st.lists(MODERATE, min_size=2, max_size=8, unique=True),
)
def test_with_primacy_only_a_clearly_earliest_entry_scores_strictly_highest(
    primacy: float, half_life: float, as_of: datetime, times: list[datetime]
) -> None:
    ordered = sorted(min(t, as_of) for t in times)
    assume(ordered[1] - ordered[0] >= timedelta(hours=1))
    weighting = TimeWeighting(recency=0.0, primacy=primacy, half_life_days=half_life)
    scores = time_weighted_scores([1.0] * len(times), times, as_of, weighting)
    best = scores[times.index(min(times))]
    assert sum(score == best for score in scores) == 1
    assert best == max(scores)


@settings(deadline=None)
@given(
    half_life=HALF_LIVES,
    as_of=INSTANTS,
    relevances_and_times=st.lists(st.tuples(RELEVANCES, MAYBE_INSTANTS), max_size=8),
)
def test_with_both_weights_zero_the_time_term_is_constant(
    half_life: float,
    as_of: datetime,
    relevances_and_times: list[tuple[float, datetime | None]],
) -> None:
    weighting = TimeWeighting(recency=0.0, primacy=0.0, half_life_days=half_life)
    relevances = [r for r, _ in relevances_and_times]
    times = [t for _, t in relevances_and_times]
    assert set(time_factors(times, as_of, weighting)) <= {1.0}
    assert time_weighted_scores(relevances, times, as_of, weighting) == tuple(relevances)


@settings(deadline=None)
@given(
    weighting=WEIGHTINGS,
    as_of=INSTANTS,
    relevances_and_times=st.lists(st.tuples(RELEVANCES, MAYBE_INSTANTS), max_size=8),
)
def test_weights_and_scores_are_finite_and_bounded(
    weighting: TimeWeighting,
    as_of: datetime,
    relevances_and_times: list[tuple[float, datetime | None]],
) -> None:
    relevances = [r for r, _ in relevances_and_times]
    times = [t for _, t in relevances_and_times]
    factors = time_factors(times, as_of, weighting)
    scores = time_weighted_scores(relevances, times, as_of, weighting)
    for factor, score, relevance in zip(factors, scores, relevances, strict=True):
        assert math.isfinite(factor)
        assert 0.0 < factor <= 1.0
        assert math.isfinite(score)
        assert 0.0 <= score <= relevance


@settings(deadline=None)
@given(
    weighting=WEIGHTINGS,
    as_of=INSTANTS,
    relevances_and_times=st.lists(st.tuples(RELEVANCES, MAYBE_INSTANTS), max_size=8),
    data=st.data(),
)
def test_scores_do_not_depend_on_the_order_of_the_candidates(
    weighting: TimeWeighting,
    as_of: datetime,
    relevances_and_times: list[tuple[float, datetime | None]],
    data: st.DataObject,
) -> None:
    order = data.draw(st.permutations(range(len(relevances_and_times))))
    shuffled = [relevances_and_times[i] for i in order]
    scores = time_weighted_scores(
        [r for r, _ in relevances_and_times], [t for _, t in relevances_and_times], as_of, weighting
    )
    shuffled_scores = time_weighted_scores(
        [r for r, _ in shuffled], [t for _, t in shuffled], as_of, weighting
    )
    assert shuffled_scores == tuple(scores[i] for i in order)


@settings(deadline=None)
@given(
    weighting=WEIGHTINGS,
    as_of=INSTANTS,
    times=st.lists(MAYBE_INSTANTS, min_size=1, max_size=6),
    data=st.data(),
)
def test_adding_an_entry_not_earlier_than_the_earliest_changes_no_other_factor(
    weighting: TimeWeighting,
    as_of: datetime,
    times: list[datetime | None],
    data: st.DataObject,
) -> None:
    # Primacy is relative to the candidate set, anchored at its earliest
    # dated entry; a record dated later (or undated) moves no other weight.
    # With no dated entry before, any added one becomes the anchor, and the
    # undated entries keep the neutral primacy whatever the anchor.
    dated = [min(t, as_of) for t in times if t is not None]
    floor = min(dated) if dated else None
    added = data.draw(
        st.none() | INSTANTS.filter(lambda t: floor is None or min(t, as_of) >= floor)
    )
    before = time_factors(times, as_of, weighting)
    after = time_factors([*times, added], as_of, weighting)
    assert after[: len(times)] == before


@settings(deadline=None)
@given(
    recency=WEIGHTS,
    primacy=st.floats(min_value=0.01, max_value=100.0),
    half_life=st.floats(min_value=1.0, max_value=3650.0),
    as_of=MODERATE,
    times=st.lists(MODERATE, min_size=2, max_size=6),
    later=st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=3650)),
)
def test_adding_a_later_dated_entry_changes_no_other_primacy(
    recency: float,
    primacy: float,
    half_life: float,
    as_of: datetime,
    times: list[datetime],
    later: timedelta,
) -> None:
    # The same invariance where primacy carries weight and every entry is
    # dated, so that a primacy normalised by the latest entry, or by the
    # spread of the set, is told apart.
    weighting = TimeWeighting(recency=recency, primacy=primacy, half_life_days=half_life)
    added = max(times) + later
    before = time_factors(times, as_of, weighting)
    after = time_factors([*times, added], as_of, weighting)
    assert after[: len(times)] == before


@settings(deadline=None)
@given(
    weighting=WEIGHTINGS,
    as_of=INSTANTS,
    times=st.lists(MAYBE_INSTANTS, max_size=6),
    shift=OFFSETS,
)
def test_the_same_instants_in_other_offsets_give_the_same_factors(
    weighting: TimeWeighting,
    as_of: datetime,
    times: list[datetime | None],
    shift: timezone,
) -> None:
    def moved(t: datetime) -> datetime:
        try:
            return t.astimezone(shift)
        except OverflowError:
            return t

    expected = time_factors(times, as_of, weighting)
    assert time_factors(
        [None if t is None else moved(t) for t in times], moved(as_of), weighting
    ) == (expected)


@settings(deadline=None)
@given(weighting=WEIGHTINGS, as_of=INSTANTS, times=st.lists(MAYBE_INSTANTS, max_size=6))
def test_entries_after_as_of_weigh_the_same_as_entries_at_as_of(
    weighting: TimeWeighting, as_of: datetime, times: list[datetime | None]
) -> None:
    clamped = [None if t is None else min(t, as_of) for t in times]
    assert time_factors(times, as_of, weighting) == time_factors(clamped, as_of, weighting)


@settings(deadline=None)
@given(
    weighting=WEIGHTINGS,
    as_of=INSTANTS,
    times=st.lists(MAYBE_INSTANTS, max_size=6),
)
def test_undated_entries_all_get_the_same_factor(
    weighting: TimeWeighting, as_of: datetime, times: list[datetime | None]
) -> None:
    factors = time_factors([*times, None, None], as_of, weighting)
    undated = {f for f, t in zip(factors, [*times, None, None], strict=True) if t is None}
    assert len(undated) == 1


# Zones with daylight saving time: wall-clock arithmetic on one zone object
# differs from arithmetic on instants (ADR-0022, "Time weighting").
ZONED = st.tuples(st.timezones(), st.integers(min_value=1950, max_value=2049)).flatmap(
    # One zone object and one year, so that ages stay within some tens of
    # half-lives and a daylight saving hour is not lost to underflow.
    lambda zone_year: st.tuples(
        st.just(zone_year[0]),
        st.lists(
            st.datetimes(
                min_value=datetime(zone_year[1], 1, 1),
                max_value=datetime(zone_year[1] + 1, 1, 1),
                timezones=st.just(zone_year[0]),
            ),
            min_size=2,
            max_size=6,
        ),
    )
)


# Weights and half-lives at which an hour is visible in the factor.
VISIBLE = st.builds(
    TimeWeighting,
    recency=st.floats(min_value=0.1, max_value=10.0),
    primacy=st.floats(min_value=0.1, max_value=10.0),
    half_life_days=st.floats(min_value=10.0, max_value=60.0),
)


@settings(deadline=None)
@given(weighting=VISIBLE, zoned=ZONED)
def test_instants_in_a_zone_weigh_as_the_same_instants_in_utc(
    weighting: TimeWeighting, zoned: tuple[ZoneInfo, list[datetime]]
) -> None:
    _, (as_of, *times) = zoned
    in_utc = [t.astimezone(UTC) for t in times]
    assert time_factors(times, as_of, weighting) == time_factors(
        in_utc, as_of.astimezone(UTC), weighting
    )


@settings(deadline=None)
@given(
    recency=st.floats(min_value=0.1, max_value=10.0),
    half_life=st.floats(min_value=10.0, max_value=60.0),
    zoned=ZONED,
)
def test_with_recency_only_a_newer_instant_in_a_zone_never_scores_below_an_older_one(
    recency: float, half_life: float, zoned: tuple[ZoneInfo, list[datetime]]
) -> None:
    _, (as_of, *times) = zoned
    ordered = sorted(times, key=lambda t: t.astimezone(UTC))
    weighting = TimeWeighting(recency=recency, primacy=0.0, half_life_days=half_life)
    scores = time_weighted_scores([1.0] * len(ordered), ordered, as_of, weighting)
    assert list(scores) == sorted(scores)
