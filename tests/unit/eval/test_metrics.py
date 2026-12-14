"""Metrics of the evaluation, as docs/eval/FORMATS.md (Metric definitions) defines them."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ehr_strata.contracts.eval import (
    CohortRef,
    ProtocolRef,
    QuestionRun,
    RatingRow,
    ResultRow,
    RunFile,
    RunItem,
)
from ehr_strata.contracts.retrieval import IndexVersion
from ehr_strata.eval.metrics import (
    bootstrap_ci,
    grades_from_ratings,
    ndcg_at_k,
    percentile,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    result_row,
    score_question,
)

LOG3 = math.log2(3)

# Hand-computed worked example --------------------------------------------------
# ranked a, b, c; grades b=3, d=1 (a and c unjudged, grade 0); k = 3.
RANKED = ["a", "b", "c"]
GRADES = {"b": 3, "d": 1}


def test_recall_worked_example() -> None:
    assert recall_at_k(RANKED, GRADES, 3) == pytest.approx(1 / 2)


def test_precision_divides_by_k_not_list_length() -> None:
    assert precision_at_k(RANKED, GRADES, 3) == pytest.approx(1 / 3)
    assert precision_at_k(["b"], GRADES, 5) == pytest.approx(1 / 5)


def test_ndcg_worked_example() -> None:
    dcg = 7 / LOG3
    ideal = 7 / 1 + 1 / LOG3
    assert ndcg_at_k(RANKED, GRADES, 3) == pytest.approx(dcg / ideal)


def test_ndcg_ideal_cut_at_k() -> None:
    # k = 1: DCG 0 (a is grade 0); ideal is b alone at rank 1.
    assert ndcg_at_k(RANKED, GRADES, 1) == 0.0
    # b first: perfect at k = 1, ideal is cut to b.
    assert ndcg_at_k(["b", "a"], GRADES, 1) == pytest.approx(1.0)


def test_ndcg_graded_order_matters() -> None:
    # d (grade 1) before b (grade 3).
    dcg = 1 / 1 + 7 / LOG3
    ideal = 7 / 1 + 1 / LOG3
    assert ndcg_at_k(["d", "b"], GRADES, 2) == pytest.approx(dcg / ideal)


def test_reciprocal_rank_worked_example() -> None:
    assert reciprocal_rank(RANKED, GRADES, 3) == pytest.approx(1 / 2)
    assert reciprocal_rank(RANKED, GRADES, 1) == 0.0


def test_metrics_read_only_the_first_k() -> None:
    assert recall_at_k(["a", "c", "b", "d"], GRADES, 2) == 0.0
    assert recall_at_k(["a", "c", "b", "d"], GRADES, 4) == 1.0


def test_empty_list_scores_zero() -> None:
    assert recall_at_k([], GRADES, 3) == 0.0
    assert precision_at_k([], GRADES, 3) == 0.0
    assert ndcg_at_k([], GRADES, 3) == 0.0
    assert reciprocal_rank([], GRADES, 3) == 0.0


def test_all_relevant_scores_one() -> None:
    grades = {"a": 2, "b": 2, "c": 2}
    assert recall_at_k(RANKED, grades, 3) == 1.0
    assert precision_at_k(RANKED, grades, 3) == 1.0
    assert ndcg_at_k(RANKED, grades, 3) == pytest.approx(1.0)
    assert reciprocal_rank(RANKED, grades, 3) == 1.0


def test_question_with_no_relevant_item_is_not_scored() -> None:
    for metric in (recall_at_k, precision_at_k, ndcg_at_k, reciprocal_rank):
        assert metric(RANKED, {}, 3) is None
    assert score_question(RANKED, {}, 3) is None


def test_zero_grades_are_not_relevant() -> None:
    assert recall_at_k(RANKED, {"a": 0}, 3) is None


def test_tier2_exclusion_removes_from_relevant_set_and_ideal() -> None:
    # d is Tier 2: the relevant set is b alone, the ideal ranking b alone.
    scores = score_question(["b"], GRADES, 3, exclude={"d"})
    assert scores is not None
    assert scores.recall == 1.0
    assert scores.precision == pytest.approx(1 / 3)
    assert scores.ndcg == pytest.approx(1.0)
    assert scores.reciprocal_rank == 1.0
    # Only Tier 2 relevant: the question is not scored.
    assert score_question(["a"], {"d": 2}, 3, exclude={"d"}) is None


# Graded relevance from clinician ratings ----------------------------------------

_ITEM_A = "a" * 64
_ITEM_B = "b" * 64
_ITEM_C = "c" * 64


def _rating(rater: str, item: str, relevance: int | None, question: str = "q1") -> RatingRow:
    return RatingRow(
        rater_id=rater,
        rater_role="physician",
        question_id=question,
        item_id=item,
        blinded_label="A",
        status="rated" if relevance is not None else "not_rated",
        relevance=relevance,
    )


def test_grades_from_ratings_mean_rounded_half_up() -> None:
    rows = [
        _rating("R1", _ITEM_A, 1),
        _rating("R2", _ITEM_A, 2),  # mean 1.5 -> 2
        _rating("R1", _ITEM_B, 2),
        _rating("R2", _ITEM_B, 2),
        _rating("R3", _ITEM_B, 3),  # mean 2.33 -> 2
        _rating("R1", _ITEM_C, 0),
        _rating("R2", _ITEM_C, 1),  # mean 0.5 -> 1
    ]
    assert grades_from_ratings(rows) == {"q1": {_ITEM_A: 2, _ITEM_B: 2, _ITEM_C: 1}}


def test_not_rated_rows_do_not_count() -> None:
    rows = [_rating("R1", _ITEM_A, None), _rating("R2", _ITEM_A, 3), _rating("R1", _ITEM_B, None)]
    grades = grades_from_ratings(rows)
    assert grades == {"q1": {_ITEM_A: 3, _ITEM_B: 0}}
    assert recall_at_k([_ITEM_B, _ITEM_A], grades["q1"], 2) == 1.0


def test_ratings_feed_graded_ndcg() -> None:
    grades = grades_from_ratings([_rating("R1", _ITEM_A, 1), _rating("R1", _ITEM_B, 3)])["q1"]
    expected = (1 + 7 / LOG3) / (7 + 1 / LOG3)
    assert ndcg_at_k([_ITEM_A, _ITEM_B], grades, 2) == pytest.approx(expected)


# Latency percentiles ----------------------------------------------------------


def test_percentile_type7_worked_example() -> None:
    values = [10.0, 20.0, 30.0, 40.0]
    # h = (n - 1) p: p50 -> 1.5 -> 25; p95 -> 2.85 -> 38.5
    assert percentile(values, 50) == pytest.approx(25.0)
    assert percentile(values, 95) == pytest.approx(38.5)
    assert percentile([7.0], 95) == 7.0
    assert percentile([3.0, 1.0, 2.0], 0) == 1.0
    assert percentile([3.0, 1.0, 2.0], 100) == 3.0


def test_percentile_refuses_empty() -> None:
    with pytest.raises(ValueError):
        percentile([], 50)


# Bootstrap --------------------------------------------------------------------


def test_bootstrap_reproducible_with_seed() -> None:
    values = [((i * 37) % 101) / 101 for i in range(23)]
    first = bootstrap_ci(values, seed=7, resamples=2000)
    assert first == bootstrap_ci(values, seed=7, resamples=2000)
    assert first != bootstrap_ci(values, seed=8, resamples=2000)
    low, high = first
    assert 0.0 <= low <= sum(values) / len(values) <= high <= 1.0


def test_bootstrap_constant_values() -> None:
    assert bootstrap_ci([0.4] * 5, seed=1, resamples=100) == (pytest.approx(0.4),) * 2


def test_bootstrap_default_is_ten_thousand_resamples() -> None:
    assert bootstrap_ci.__kwdefaults__["resamples"] == 10_000


# Result rows ------------------------------------------------------------------

_UID = "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1"
_EHR = "7d44b88c-4199-4bad-97dc-d78268e01398"


def _item(rank: int, rid: str, path: str, tier: int) -> RunItem:
    return RunItem(
        rank=rank,
        record_id=rid,
        ehr_id=_EHR,
        composition_uid=_UID,
        entry_path=path,
        tiers=(tier,),
        band=None,
        score=1.0,
        is_entry=True,
        tier2=tier == 2,
    )


def _run() -> RunFile:
    iv = IndexVersion(
        rules_version="0.3",
        as_of=datetime(2026, 1, 1, tzinfo=UTC),
        embedding_model_id="m",
        fts_config="english",
        ingestion_watermark=datetime(2026, 1, 1, tzinfo=UTC),
    )

    def q(qid: str, latency: float, items: tuple[RunItem, ...]) -> QuestionRun:
        return QuestionRun(
            question_id=qid,
            mode="tiered",
            ablations=(),
            index_version=iv,
            latency_ms=latency,
            items=items,
        )

    return RunFile(
        run_kind="pilot",
        arm="tiered",
        ablation="none",
        protocol=ProtocolRef(version="1", commit="1" * 40, sha256="2" * 64),
        commit="3" * 40,
        question_set_sha256="4" * 64,
        split="development",
        cohort=CohortRef(recipe="r", seed=1, size=50),
        k=2,
        index_version=iv,
        questions=(
            q("q1", 10.0, (_item(1, _ITEM_A, "/a", 0), _item(2, _ITEM_B, "/b", 2))),
            q("q2", 20.0, (_item(1, _ITEM_C, "/c", 1),)),
            q("q3", 30.0, ()),  # nothing relevant: timed, not scored
        ),
    )


_GT = {
    "q1": {(_UID, "/b"): 3},
    "q2": {(_UID, "/c"): 1, (_UID, "/x"): 2},
    "q3": {},
}


def test_result_row_from_ground_truth() -> None:
    row = result_row(
        _run(),
        _GT,
        relevance_source="ground_truth",
        ground_truth_sha256="5" * 64,
        bootstrap_seed=3,
        bootstrap_resamples=500,
    )
    assert isinstance(row, ResultRow)
    assert row.question_count == 3
    assert row.scored_question_count == 2
    # q1: recall 1, precision 1/2, nDCG 7/log2(3)/7, rr 1/2
    # q2: recall 1/2, precision 1/2, nDCG 1/(3 + 1/log2(3)), rr 1
    assert row.recall_at_k == pytest.approx((1 + 0.5) / 2)
    assert row.precision_at_k == pytest.approx(0.5)
    assert row.ndcg_at_k == pytest.approx((1 / LOG3 + 1 / (3 + 1 / LOG3)) / 2)
    assert row.mrr == pytest.approx(0.75)
    assert row.latency_ms_p50 == pytest.approx(20.0)
    assert row.latency_ms_p95 == pytest.approx(29.0)
    assert row.k == 2
    assert row.tier2_included is True
    assert row.bootstrap_seed == 3
    assert row.recall_at_k_ci_low is not None
    assert row.recall_at_k_ci_low <= row.recall_at_k <= (row.recall_at_k_ci_high or 0)


def test_result_row_without_tier2_uses_index_tiers() -> None:
    run = _run().without_tier2()
    tier2 = {(_UID, "/b"), (_UID, "/x")}
    row = result_row(
        run, _GT, relevance_source="ground_truth", ground_truth_sha256="5" * 64, tier2_keys=tier2
    )
    # q1 has only a Tier 2 relevant entry and q3 none: only q2 is scored.
    assert row.scored_question_count == 1
    assert row.recall_at_k == 1.0
    assert row.precision_at_k == pytest.approx(0.5)
    assert row.ndcg_at_k == pytest.approx(1.0)
    assert row.k == 2
    assert row.tier2_included is False
    assert row.latency_ms_p50 == pytest.approx(20.0)
    assert row.recall_at_k_ci_low is None


def test_result_row_without_tier2_needs_the_index_tiers() -> None:
    with pytest.raises(ValueError, match="tier"):
        result_row(
            _run().without_tier2(),
            _GT,
            relevance_source="ground_truth",
            ground_truth_sha256="5" * 64,
        )


def test_result_row_refuses_when_nothing_is_scored() -> None:
    with pytest.raises(ValueError, match="no question"):
        result_row(_run(), {}, relevance_source="ground_truth", ground_truth_sha256="5" * 64)


# Properties -------------------------------------------------------------------

_keys = st.sampled_from(list("abcdefgh"))
_ranked = st.lists(_keys, unique=True, max_size=8)
_grades = st.dictionaries(_keys, st.integers(0, 3), max_size=8)
_k = st.integers(1, 10)


@given(_ranked, _grades, _k)
def test_metrics_lie_in_unit_interval(ranked: list[str], grades: dict[str, int], k: int) -> None:
    for metric in (recall_at_k, precision_at_k, ndcg_at_k, reciprocal_rank):
        value = metric(ranked, grades, k)
        assert value is None or 0.0 <= value <= 1.0 + 1e-12


@given(_ranked, _grades, _k)
def test_recall_is_monotonic_in_k(ranked: list[str], grades: dict[str, int], k: int) -> None:
    low, high = recall_at_k(ranked, grades, k), recall_at_k(ranked, grades, k + 1)
    assert (low is None) == (high is None)
    if low is not None and high is not None:
        assert low <= high


@given(_ranked, _grades, _k)
def test_reciprocal_rank_is_monotonic_in_k(
    ranked: list[str], grades: dict[str, int], k: int
) -> None:
    low, high = reciprocal_rank(ranked, grades, k), reciprocal_rank(ranked, grades, k + 1)
    if low is not None and high is not None:
        assert low <= high


@given(_ranked, _grades, _k)
def test_ideal_ranking_has_ndcg_one(ranked: list[str], grades: dict[str, int], k: int) -> None:
    ideal = sorted((key for key, g in grades.items() if g > 0), key=lambda key: -grades[key])
    value = ndcg_at_k(ideal, grades, k)
    assert value is None or value == pytest.approx(1.0)


@given(st.lists(st.floats(0, 1e6), min_size=1, max_size=30), st.floats(0, 100))
def test_percentile_between_min_and_max(values: list[float], p: float) -> None:
    assert min(values) <= percentile(values, p) <= max(values)


@given(
    st.lists(st.floats(0, 1e6), min_size=1, max_size=30),
    st.floats(0, 100),
    st.floats(0, 100),
)
def test_percentile_monotonic_in_p(values: list[float], p: float, q: float) -> None:
    lo, hi = sorted((p, q))
    assert percentile(values, lo) <= percentile(values, hi)


@given(st.lists(st.floats(0, 1), min_size=1, max_size=20), st.integers(0, 2**32))
def test_bootstrap_bounds_ordered_and_within_data(values: list[float], seed: int) -> None:
    low, high = bootstrap_ci(values, seed=seed, resamples=200)
    # The mean of resampled values carries one rounding step.
    assert min(values) - 1e-12 <= low <= high <= max(values) + 1e-12


def test_bootstrap_matches_an_independent_reference_loop() -> None:
    values = [((i * 37) % 101) / 101 for i in range(17)]
    seed, resamples = 11, 3000
    rng = random.Random(seed)
    n = len(values)
    means = sorted(
        math.fsum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples)
    )

    def type7(p: float) -> float:
        h = (len(means) - 1) * p
        lo = math.floor(h)
        hi = min(lo + 1, len(means) - 1)
        return means[lo] + (h - lo) * (means[hi] - means[lo])

    expected = (type7(0.025), type7(0.975))
    assert bootstrap_ci(values, seed=seed, resamples=resamples) == pytest.approx(expected)
