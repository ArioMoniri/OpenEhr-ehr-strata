"""Tests for the helpers every embedder backend shares (issue 21)."""

from __future__ import annotations

import math

import pytest

from ehr_strata.embed.base import MAX_DIM, check_dim, unit_vector


def test_unit_vector_scales_to_length_one() -> None:
    assert unit_vector([3.0, 4.0]) == [0.6, 0.8]


def test_unit_vector_accepts_any_real_numbers_and_returns_floats() -> None:
    vector = unit_vector([2, 0])
    assert vector == [1.0, 0.0]
    assert all(type(value) is float for value in vector)


def test_zero_vector_becomes_the_first_basis_vector() -> None:
    assert unit_vector([0.0, 0.0, 0.0]) == [1.0, 0.0, 0.0]
    assert unit_vector([-0.0, 0.0]) == [1.0, 0.0]


def test_tiny_vector_keeps_its_direction() -> None:
    # The squares of these values underflow to zero; the direction must not
    # be lost to that.
    vector = unit_vector([3e-200, 4e-200])
    assert vector == pytest.approx([0.6, 0.8])


def test_huge_vector_does_not_overflow() -> None:
    assert unit_vector([3e200, 4e200]) == pytest.approx([0.6, 0.8])


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_value_is_rejected(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        unit_vector([1.0, bad])


def test_empty_vector_is_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        unit_vector([])


def test_result_has_length_one() -> None:
    vector = unit_vector([0.1 * n for n in range(1, 300)])
    assert math.sqrt(sum(value * value for value in vector)) == pytest.approx(1.0, abs=1e-12)


def test_dimension_limit_is_the_halfvec_limit_of_adr_0003() -> None:
    assert MAX_DIM == 4000
    assert check_dim(1) == 1
    assert check_dim(MAX_DIM) == MAX_DIM


@pytest.mark.parametrize("dim", [0, -5, MAX_DIM + 1])
def test_dimension_out_of_range_is_rejected(dim: int) -> None:
    with pytest.raises(ValueError, match="dim"):
        check_dim(dim)


@pytest.mark.parametrize("dim", [True, 1.0, None])
def test_dimension_of_the_wrong_type_is_rejected(dim: object) -> None:
    with pytest.raises(TypeError, match="dim"):
        check_dim(dim)  # type: ignore[arg-type]
