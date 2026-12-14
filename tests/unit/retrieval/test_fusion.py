"""Unit tests for the fusion of ranked lists (issue 37; ADR-0022, amendment for #37).

Criterion 5: fusion is reciprocal rank fusion by default, with a weighted
alternative behind configuration. Both are pure functions over the lists
they are given: deterministic, independent of the order the lists or their
members are passed in, finite and not negative.
"""

from __future__ import annotations

import math

import pytest

from ehr_strata.retrieval.fusion import (
    RRF_K,
    FusionConfig,
    fuse,
    lexical_unit,
    reciprocal_rank_fusion,
    similarity_from_distance,
    weighted_fusion,
)


def test_rrf_is_the_default_with_the_usual_constant() -> None:
    config = FusionConfig()
    assert config.method == "rrf"
    assert config.rrf_k == RRF_K == 60


def test_rrf_sums_one_over_k_plus_rank_for_each_list() -> None:
    dense = {"a": 0.1, "b": 0.2, "c": 0.3}  # distances: lower is better
    lexical = {"c": 2.0, "a": 1.0}  # ranks: higher is better
    fused = reciprocal_rank_fusion([_better_low(dense), lexical], k=60, weights=(1.0, 1.0))
    assert fused["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert fused["b"] == pytest.approx(1 / 62)
    assert fused["c"] == pytest.approx(1 / 63 + 1 / 61)


def test_rrf_gives_tied_scores_the_same_rank() -> None:
    fused = reciprocal_rank_fusion([{"a": 1.0, "b": 1.0, "c": 0.5}], k=60, weights=(1.0,))
    assert fused["a"] == fused["b"] == pytest.approx(1 / 61)
    assert fused["c"] == pytest.approx(1 / 63)


def test_rrf_does_not_depend_on_the_order_of_members() -> None:
    one = reciprocal_rank_fusion([{"a": 3.0, "b": 2.0, "c": 1.0}], k=60, weights=(1.0,))
    two = reciprocal_rank_fusion([{"c": 1.0, "a": 3.0, "b": 2.0}], k=60, weights=(1.0,))
    assert one == two


def test_rrf_weights_scale_each_list() -> None:
    fused = reciprocal_rank_fusion([{"a": 1.0}, {"b": 1.0}], k=60, weights=(2.0, 0.5))
    assert fused["a"] == pytest.approx(2 / 61)
    assert fused["b"] == pytest.approx(0.5 / 61)


def test_weighted_fusion_is_a_weighted_sum_of_unit_scores() -> None:
    fused = weighted_fusion([{"a": 0.5, "b": 1.0}, {"a": 1.0}], weights=(0.25, 0.75))
    assert fused["a"] == pytest.approx(0.25 * 0.5 + 0.75 * 1.0)
    assert fused["b"] == pytest.approx(0.25 * 1.0)


def test_weighted_fusion_refuses_scores_outside_the_unit_interval() -> None:
    with pytest.raises(ValueError, match="unit"):
        weighted_fusion([{"a": 1.5}], weights=(1.0,))
    with pytest.raises(ValueError, match="unit"):
        weighted_fusion([{"a": math.nan}], weights=(1.0,))


def test_similarity_and_lexical_unit_map_into_the_unit_interval_monotonically() -> None:
    assert similarity_from_distance(0.0) == 1.0
    assert similarity_from_distance(2.0) == 0.0
    assert similarity_from_distance(2.5) == 0.0  # rounding beyond the cosine range
    assert similarity_from_distance(0.4) > similarity_from_distance(0.6)
    assert lexical_unit(0.0) == 0.0
    assert 0.0 < lexical_unit(0.1) < lexical_unit(1.0) < 1.0


def test_fuse_dispatches_on_the_configured_method() -> None:
    distances = {"a": 0.2, "b": 0.4}
    ranks = {"b": 0.5}
    rrf = fuse(distances, ranks, FusionConfig())
    assert rrf["b"] > rrf["a"]  # b is in both lists
    weighted = fuse(
        distances, ranks, FusionConfig(method="weighted", dense_weight=1.0, lexical_weight=0.0)
    )
    assert weighted["a"] == pytest.approx(similarity_from_distance(0.2))
    assert weighted["b"] == pytest.approx(similarity_from_distance(0.4))


@pytest.mark.parametrize(
    "changes",
    [
        {"method": "other"},
        {"rrf_k": 0},
        {"dense_weight": -1.0},
        {"lexical_weight": math.inf},
        {"dense_weight": 0.0, "lexical_weight": 0.0},
    ],
)
def test_config_refuses_values_that_have_no_meaning(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        FusionConfig(**changes)  # type: ignore[arg-type]


def test_scores_are_finite_and_not_negative() -> None:
    for config in (FusionConfig(), FusionConfig(method="weighted")):
        fused = fuse({"a": 0.0, "b": 2.0, "c": 1.0}, {"a": 10.0, "d": 0.0}, config)
        assert set(fused) == {"a", "b", "c", "d"}
        assert all(math.isfinite(v) and v >= 0 for v in fused.values())


def _better_low(distances: dict[str, float]) -> dict[str, float]:
    """Distances as higher-is-better values, for the list form ``reciprocal_rank_fusion`` reads."""
    return {key: -value for key, value in distances.items()}


@pytest.mark.parametrize("method", ["rrf", "weighted"])
def test_the_closer_vector_ranks_higher(method: str) -> None:
    fused = fuse({"near": 0.1, "far": 0.9}, {}, FusionConfig(method=method))  # type: ignore[arg-type]
    assert fused["near"] > fused["far"]
