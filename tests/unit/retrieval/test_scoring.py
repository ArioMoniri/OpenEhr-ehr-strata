"""Unit tests for the time weighting of retrieval scores (issue #34, ADR-0022)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from ehr_strata.contracts.retrieval import TimeWeighting
from ehr_strata.retrieval.scoring import (
    NEUTRAL_WEIGHT,
    earliest_entry_time,
    primacy_weight,
    recency_weight,
    time_factors,
    time_weighted_scores,
)

AS_OF = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
RECENCY = TimeWeighting(recency=1.0, primacy=0.0, half_life_days=30.0)
PRIMACY = TimeWeighting(recency=0.0, primacy=1.0, half_life_days=30.0)
NONE = TimeWeighting(recency=0.0, primacy=0.0, half_life_days=30.0)
BOTH = TimeWeighting(recency=1.0, primacy=1.0, half_life_days=30.0)


def days_before(days: float) -> datetime:
    return AS_OF - timedelta(days=days)


# --- Acceptance criterion 1: recency only, newer never below older ----------


def test_recency_only_ranks_a_newer_entry_above_an_older_one() -> None:
    older, newer = days_before(90), days_before(5)
    scores = time_weighted_scores([0.7, 0.7], [older, newer], AS_OF, RECENCY)
    assert scores[1] > scores[0]


def test_recency_is_exponential_decay_with_the_half_life() -> None:
    assert recency_weight(AS_OF, AS_OF, RECENCY) == 1.0
    assert recency_weight(days_before(30), AS_OF, RECENCY) == 0.5
    assert recency_weight(days_before(60), AS_OF, RECENCY) == 0.25
    assert recency_weight(days_before(15), AS_OF, RECENCY) == pytest.approx(2**-0.5)


def test_recency_factor_keeps_one_over_one_plus_weight_for_very_old_entries() -> None:
    # f = (1 + w * r) / (1 + w): an entry at as_of keeps its relevance, an
    # entry infinitely old keeps 1 / (1 + w) of it.
    weighting = TimeWeighting(recency=3.0, primacy=0.0, half_life_days=30.0)
    fresh, half, ancient = time_factors(
        [AS_OF, days_before(30), datetime(1, 1, 1, tzinfo=UTC)], AS_OF, weighting
    )
    assert fresh == 1.0
    assert half == pytest.approx((1 + 3 * 0.5) / 4)
    assert ancient == pytest.approx(0.25)


# --- Acceptance criterion 2: primacy only, the earliest scores highest -------


def test_primacy_only_ranks_the_earliest_entry_highest() -> None:
    times = [days_before(10), days_before(400), days_before(40), days_before(399)]
    scores = time_weighted_scores([0.5] * 4, times, AS_OF, PRIMACY)
    assert max(scores) == scores[1]
    assert all(scores[1] > score for i, score in enumerate(scores) if i != 1)


def test_primacy_decays_from_the_earliest_entry_of_the_candidate_set() -> None:
    earliest = days_before(400)
    assert primacy_weight(earliest, earliest, AS_OF, PRIMACY) == 1.0
    assert primacy_weight(days_before(370), earliest, AS_OF, PRIMACY) == 0.5
    assert primacy_weight(days_before(340), earliest, AS_OF, PRIMACY) == 0.25


def test_primacy_refuses_an_earliest_instant_after_the_entry() -> None:
    with pytest.raises(ValueError, match="earliest"):
        primacy_weight(days_before(10), days_before(5), AS_OF, PRIMACY)


def test_primacy_refuses_a_dated_entry_without_an_anchor() -> None:
    # A set that holds a dated entry has an earliest dated entry.
    with pytest.raises(ValueError, match="earliest"):
        primacy_weight(days_before(10), None, AS_OF, PRIMACY)


def test_earliest_entry_time_ignores_undated_entries_and_clamps_to_as_of() -> None:
    assert earliest_entry_time([None, days_before(3), days_before(8)], AS_OF) == days_before(8)
    assert earliest_entry_time([days_before(8), days_before(3)], AS_OF) == days_before(8)
    assert earliest_entry_time([None, None], AS_OF) is None
    assert earliest_entry_time([], AS_OF) is None
    assert earliest_entry_time([AS_OF + timedelta(days=4)], AS_OF) == AS_OF


def test_adding_a_later_entry_does_not_change_the_primacy_of_the_others() -> None:
    times = [days_before(100), days_before(50)]
    before = time_factors(times, AS_OF, BOTH)
    after = time_factors([*times, days_before(20)], AS_OF, BOTH)
    assert after[:2] == before


# --- Acceptance criterion 3: both zero, the time term is constant ------------


def test_with_both_weights_zero_the_time_factor_is_one_for_every_entry() -> None:
    times = [AS_OF, days_before(1), days_before(10_000), None, AS_OF + timedelta(days=9)]
    assert time_factors(times, AS_OF, NONE) == (1.0,) * len(times)


def test_with_both_weights_zero_scores_are_the_relevances() -> None:
    relevances = [0.3, 0.9, 0.0, 12.5]
    times = [days_before(1), None, days_before(700), AS_OF]
    assert time_weighted_scores(relevances, times, AS_OF, NONE) == tuple(relevances)


# --- Acceptance criterion 4: undated entries get a defined neutral weight ----


def test_neutral_weight_is_one_half() -> None:
    assert NEUTRAL_WEIGHT == 0.5


def test_an_undated_entry_has_the_neutral_component_weights() -> None:
    assert recency_weight(None, AS_OF, RECENCY) == NEUTRAL_WEIGHT
    assert primacy_weight(None, days_before(30), AS_OF, PRIMACY) == NEUTRAL_WEIGHT
    assert primacy_weight(None, None, AS_OF, PRIMACY) == NEUTRAL_WEIGHT


@pytest.mark.parametrize("weighting", [RECENCY, PRIMACY, BOTH])
def test_an_undated_entry_ranks_like_an_entry_one_half_life_from_the_anchor(
    weighting: TimeWeighting,
) -> None:
    # Recency: like an entry one half-life before as_of. Primacy: like an
    # entry one half-life after the earliest one. Neither on top nor at the
    # bottom of a spread of dated entries.
    earliest = days_before(400)
    times = [earliest, days_before(370), days_before(30), AS_OF, None]
    factors = time_factors(times, AS_OF, weighting)
    dated = factors[:4]
    assert min(dated) < factors[4] < max(dated)


def test_an_undated_entry_matches_a_dated_one_at_one_half_life_for_recency() -> None:
    factors = time_factors([days_before(30), None], AS_OF, RECENCY)
    assert factors[0] == factors[1]


def test_only_undated_entries_all_get_the_same_factor() -> None:
    factors = time_factors([None, None, None], AS_OF, BOTH)
    assert len(set(factors)) == 1
    assert factors[0] == pytest.approx((1 + 0.5 + 0.5) / 3)


# --- Entries after as_of are clamped to as_of ---------------------------------


def test_an_entry_after_as_of_is_weighted_as_if_at_as_of() -> None:
    later = AS_OF + timedelta(days=45)
    assert recency_weight(later, AS_OF, RECENCY) == 1.0
    assert time_factors([later], AS_OF, BOTH) == time_factors([AS_OF], AS_OF, BOTH)


def test_entries_after_as_of_tie_with_an_entry_at_as_of_and_beat_older_ones() -> None:
    times = [AS_OF + timedelta(days=1), AS_OF + timedelta(days=300), AS_OF, days_before(1)]
    factors = time_factors(times, AS_OF, RECENCY)
    assert factors[0] == factors[1] == factors[2] == 1.0
    assert factors[3] < 1.0


def test_primacy_of_entries_after_as_of_is_measured_from_their_clamped_instant() -> None:
    earliest = days_before(30)
    later = AS_OF + timedelta(days=500)
    assert primacy_weight(later, earliest, AS_OF, PRIMACY) == 0.5


# --- Edges --------------------------------------------------------------------


def test_identical_times_score_identically() -> None:
    t = days_before(12)
    for weighting in (RECENCY, PRIMACY, BOTH, NONE):
        factors = time_factors([t, t, t], AS_OF, weighting)
        assert len(set(factors)) == 1


def test_a_single_candidate_is_its_own_earliest_entry() -> None:
    assert time_factors([days_before(1000)], AS_OF, PRIMACY) == (1.0,)


def test_an_empty_candidate_set_gives_no_factors() -> None:
    assert time_factors([], AS_OF, BOTH) == ()
    assert time_weighted_scores([], [], AS_OF, BOTH) == ()


def test_the_same_instant_in_other_offsets_scores_the_same() -> None:
    plus_five = timezone(timedelta(hours=5, minutes=30))
    minus_eight = timezone(timedelta(hours=-8))
    entry = days_before(17)
    as_of_elsewhere = AS_OF.astimezone(minus_eight)
    entry_elsewhere = entry.astimezone(plus_five)
    for weighting in (RECENCY, PRIMACY, BOTH):
        here = time_factors([entry, days_before(90)], AS_OF, weighting)
        there = time_factors(
            [entry_elsewhere, days_before(90).astimezone(minus_eight)], as_of_elsewhere, weighting
        )
        assert here == there


@pytest.mark.parametrize(
    ("entry", "as_of"),
    [
        (datetime(1, 1, 1, tzinfo=UTC), datetime(9999, 12, 31, 23, 59, tzinfo=UTC)),
        (datetime(9999, 12, 31, 23, 59, tzinfo=UTC), datetime(1, 1, 1, tzinfo=UTC)),
        (
            datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=23, minutes=59))),
            datetime(9999, 12, 31, 23, 59, tzinfo=timezone(timedelta(hours=-23, minutes=-59))),
        ),
    ],
)
def test_extreme_ages_give_finite_weights_in_range(entry: datetime, as_of: datetime) -> None:
    for weighting in (RECENCY, PRIMACY, BOTH, NONE):
        for factor in time_factors([entry, as_of, None], as_of, weighting):
            assert math.isfinite(factor)
            assert 0.0 < factor <= 1.0
        assert 0.0 <= recency_weight(entry, as_of, weighting) <= 1.0


def test_a_very_old_entry_decays_to_zero_recency_without_error() -> None:
    assert recency_weight(datetime(1, 1, 1, tzinfo=UTC), AS_OF, RECENCY) == 0.0


@pytest.mark.parametrize("half_life", [5e-324, 1e-9, 1e-3])
def test_a_tiny_half_life_keeps_weights_finite_and_ordered(half_life: float) -> None:
    weighting = TimeWeighting(recency=1.0, primacy=0.0, half_life_days=half_life)
    assert recency_weight(AS_OF, AS_OF, weighting) == 1.0
    old, new = time_factors([days_before(1), days_before(0.5)], AS_OF, weighting)
    assert math.isfinite(old) and math.isfinite(new)
    assert old <= new


@pytest.mark.parametrize("half_life", [1e12, 1e300, 1.7976931348623157e308])
def test_a_huge_half_life_makes_every_dated_entry_nearly_fresh(half_life: float) -> None:
    weighting = TimeWeighting(recency=1.0, primacy=0.0, half_life_days=half_life)
    weight = recency_weight(datetime(1, 1, 1, tzinfo=UTC), AS_OF, weighting)
    assert weight == pytest.approx(1.0)
    assert weight <= 1.0


def test_extreme_weights_keep_the_factor_finite() -> None:
    biggest = 1.7976931348623157e308
    weighting = TimeWeighting(recency=biggest, primacy=biggest, half_life_days=30.0)
    factors = time_factors([AS_OF, days_before(30), days_before(400), None], AS_OF, weighting)
    assert all(math.isfinite(f) and 0.0 < f <= 1.0 for f in factors)
    scores = time_weighted_scores([biggest] * 4, [AS_OF, None, AS_OF, None], AS_OF, weighting)
    assert all(math.isfinite(s) for s in scores)


def test_scores_are_relevance_times_the_time_factor() -> None:
    times = [days_before(30), AS_OF]
    factors = time_factors(times, AS_OF, RECENCY)
    scores = time_weighted_scores([0.4, 0.2], times, AS_OF, RECENCY)
    assert scores == (0.4 * factors[0], 0.2 * factors[1])
    assert scores == (pytest.approx(0.3), 0.2)


def test_scores_are_floats() -> None:
    scores = time_weighted_scores([1, 0], [AS_OF, None], AS_OF, RECENCY)
    assert all(type(score) is float for score in scores)


# --- Refusals -----------------------------------------------------------------


def test_a_naive_as_of_is_refused() -> None:
    naive = datetime(2026, 6, 1, 12, 0)
    with pytest.raises(ValueError, match="UTC offset"):
        time_factors([AS_OF], naive, RECENCY)
    with pytest.raises(ValueError, match="UTC offset"):
        recency_weight(AS_OF, naive, RECENCY)
    with pytest.raises(ValueError, match="UTC offset"):
        time_weighted_scores([1.0], [AS_OF], naive, RECENCY)


def test_a_naive_entry_time_is_refused() -> None:
    naive = datetime(2026, 5, 1, 12, 0)
    with pytest.raises(ValueError, match="UTC offset"):
        time_factors([AS_OF, naive], AS_OF, RECENCY)
    with pytest.raises(ValueError, match="UTC offset"):
        recency_weight(naive, AS_OF, RECENCY)
    with pytest.raises(ValueError, match="UTC offset"):
        primacy_weight(AS_OF, naive, AS_OF, PRIMACY)
    with pytest.raises(ValueError, match="UTC offset"):
        earliest_entry_time([naive], AS_OF)


@pytest.mark.parametrize("relevance", [-0.1, math.nan, math.inf, -math.inf])
def test_a_negative_or_non_finite_relevance_is_refused(relevance: float) -> None:
    with pytest.raises(ValueError, match="relevance"):
        time_weighted_scores([0.5, relevance], [AS_OF, AS_OF], AS_OF, RECENCY)


def test_a_boolean_relevance_is_refused() -> None:
    with pytest.raises(ValueError, match="relevance"):
        time_weighted_scores([True], [AS_OF], AS_OF, RECENCY)


def test_relevances_and_times_of_different_lengths_are_refused() -> None:
    with pytest.raises(ValueError, match="length"):
        time_weighted_scores([0.5, 0.5], [AS_OF], AS_OF, RECENCY)


@pytest.mark.parametrize(
    "fields",
    [
        {"recency": math.nan, "primacy": 0.0, "half_life_days": 30.0},
        {"recency": 1.0, "primacy": math.inf, "half_life_days": 30.0},
        {"recency": -1.0, "primacy": 0.0, "half_life_days": 30.0},
        {"recency": 1.0, "primacy": -0.5, "half_life_days": 30.0},
        {"recency": 1.0, "primacy": 0.0, "half_life_days": -30.0},
        {"recency": 1.0, "primacy": 0.0, "half_life_days": 0.0},
        {"recency": 1.0, "primacy": 0.0, "half_life_days": math.inf},
    ],
)
def test_a_weighting_built_around_the_contract_is_refused_by_the_contract(
    fields: dict[str, float],
) -> None:
    # The contract refuses these values; one built without validation is
    # validated again by the contract itself, not by rules of this module.
    with pytest.raises(ValidationError):
        TimeWeighting(**fields)
    unchecked = TimeWeighting.model_construct(**fields)
    with pytest.raises(ValidationError):
        time_factors([AS_OF], AS_OF, unchecked)
    with pytest.raises(ValidationError):
        recency_weight(AS_OF, AS_OF, unchecked)
    with pytest.raises(ValidationError):
        primacy_weight(AS_OF, AS_OF, AS_OF, unchecked)
    with pytest.raises(ValidationError):
        time_weighted_scores([1.0], [AS_OF], AS_OF, unchecked)


def test_the_default_weighting_is_recency_only() -> None:
    default = TimeWeighting()
    older, newer = time_weighted_scores(
        [1.0, 1.0], [days_before(60), days_before(1)], AS_OF, default
    )
    assert older < newer


# --- Instants, not wall-clock times ---------------------------------------------

LONDON = ZoneInfo("Europe/London")


def test_a_newer_entry_in_the_autumn_fold_scores_above_an_older_one() -> None:
    # 2024-10-27 in London: 01:45 BST (fold=0) is 00:45 UTC, 01:15 GMT
    # (fold=1) is 01:15 UTC, so the second is newer although its wall clock
    # is earlier. One zone object: Python subtracts wall clocks unless told.
    # Wall clocks would make the older entry 1.25 h old and the newer 1.75 h.
    weighting = TimeWeighting(recency=1.0, primacy=0.0, half_life_days=1 / 24)
    as_of = datetime(2024, 10, 27, 3, 0, tzinfo=LONDON)
    older = datetime(2024, 10, 27, 1, 45, fold=0, tzinfo=LONDON)
    newer = datetime(2024, 10, 27, 1, 15, fold=1, tzinfo=LONDON)
    assert newer.astimezone(UTC) > older.astimezone(UTC)
    old_score, new_score = time_weighted_scores([1.0, 1.0], [older, newer], as_of, weighting)
    assert old_score < new_score
    primacy = TimeWeighting(recency=0.0, primacy=1.0, half_life_days=1 / 24)
    assert earliest_entry_time([newer, older], as_of) == older
    old_p, new_p = time_weighted_scores([1.0, 1.0], [older, newer], as_of, primacy)
    assert old_p > new_p


def test_the_same_instant_in_a_zone_and_in_utc_weighs_the_same() -> None:
    weighting = TimeWeighting(recency=1.0, primacy=1.0, half_life_days=1.0)
    as_of = datetime(2024, 10, 27, 3, 0, tzinfo=LONDON)
    entries = [datetime(2024, 10, 26, 12, 0, tzinfo=LONDON), datetime(2024, 7, 1, tzinfo=LONDON)]
    in_zone = time_factors(entries, as_of, weighting)
    in_utc = time_factors([t.astimezone(UTC) for t in entries], as_of.astimezone(UTC), weighting)
    assert in_zone == in_utc
    # 26 Oct 12:00 BST is 11:00 UTC, sixteen hours before 03:00 GMT.
    assert recency_weight(entries[0], as_of, weighting) == 2 ** (-16 / 24)
    assert recency_weight(entries[0].astimezone(UTC), as_of, weighting) == 2 ** (-16 / 24)


# --- The weighting is validated once per call -------------------------------------


@pytest.mark.parametrize("size", [0, 1, 5])
def test_the_weighting_is_validated_once_per_call(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    calls: list[object] = []
    original = TimeWeighting.model_validate

    def counting(obj: Any, *args: Any, **kwargs: Any) -> TimeWeighting:
        calls.append(obj)
        return original(obj, *args, **kwargs)

    monkeypatch.setattr(TimeWeighting, "model_validate", counting)
    times = [days_before(i) for i in range(size)]
    for call in (
        lambda: time_factors(times, AS_OF, BOTH),
        lambda: time_weighted_scores([1.0] * size, times, AS_OF, BOTH),
        lambda: recency_weight(AS_OF, AS_OF, BOTH),
        lambda: primacy_weight(AS_OF, AS_OF, AS_OF, BOTH),
    ):
        calls.clear()
        call()
        assert len(calls) == 1
