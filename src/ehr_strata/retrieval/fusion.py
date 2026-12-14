"""Fusion of the dense and the lexical search of the tiered mode (issue 37, ADR-0022).

The tiered mode searches Tier 0 twice for the question: by vector (cosine
distance, lower is better) and by text (the index's lexical rank, higher is
better), each with the request's structured filters as hard conditions.
This module turns the two ranked lists into one relevance per record. Pure
functions: no clock, no I/O, no randomness; the result does not depend on
the order the records are given in.

* **Reciprocal rank fusion** (the default): ``sum_l w_l / (c + rank_l)``,
  where ``rank_l`` is the record's 1-based rank in list ``l`` and a record
  absent from a list gets nothing from it. Records with equal scores in a
  list share a rank (standard competition ranking: one more than the number
  of records strictly better), so a tie is never broken by record ID inside
  the fusion. ``c`` is 60, the constant of Cormack, Clarke and Buettcher
  (SIGIR 2009). RRF reads ranks only, so it needs no calibration between a
  cosine distance and a ``ts_rank_cd`` value.
* **Weighted fusion** (behind configuration): ``sum_l w_l * s_l`` with each
  ``s_l`` a score in ``[0, 1]``: the dense similarity ``1 - distance / 2``
  (cosine distance is in ``[0, 2]``) and the lexical rank mapped by
  ``r / (1 + r)``, monotone and scale-free.

Either relevance is finite and at least zero, as the time weighting
(``scoring.time_weighted_scores``) requires. It is a ranking signal and
nothing else (project rule 4).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "RRF_K",
    "FusionConfig",
    "FusionMethod",
    "fuse",
    "lexical_unit",
    "reciprocal_rank_fusion",
    "similarity_from_distance",
    "weighted_fusion",
]

RRF_K: Final[int] = 60
"""The rank constant of reciprocal rank fusion."""

FusionMethod = Literal["rrf", "weighted"]


def _weight(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a number, not {value!r}")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and not negative, not {value!r}")


@dataclass(frozen=True)
class FusionConfig:
    """How the two entry searches are fused.

    ``method`` is ``"rrf"`` (default) or ``"weighted"``; ``dense_weight`` and
    ``lexical_weight`` weigh the two lists in either method (both 1 by
    default, not both 0); ``rrf_k`` is the rank constant of RRF.

    Raises:
        ValueError: for an unknown method, a constant below 1, or a weight
            that is negative, not finite, or both weights zero.
    """

    method: FusionMethod = "rrf"
    rrf_k: int = RRF_K
    dense_weight: float = 1.0
    lexical_weight: float = 1.0

    def __post_init__(self) -> None:
        """Refuse settings without meaning."""
        if self.method not in ("rrf", "weighted"):
            raise ValueError(f"unknown fusion method {self.method!r}")
        if isinstance(self.rrf_k, bool) or not isinstance(self.rrf_k, int) or self.rrf_k < 1:
            raise ValueError(f"rrf_k must be an int of at least 1, not {self.rrf_k!r}")
        _weight("dense_weight", self.dense_weight)
        _weight("lexical_weight", self.lexical_weight)
        if self.dense_weight == 0 and self.lexical_weight == 0:
            raise ValueError("dense_weight and lexical_weight cannot both be zero")


def _ranks(scores: Mapping[str, float]) -> dict[str, int]:
    """Standard competition ranks of higher-is-better ``scores``: ties share a rank."""
    ordered = sorted(scores.values(), reverse=True)
    first: dict[float, int] = {}
    for position, value in enumerate(ordered, start=1):
        first.setdefault(value, position)
    return {key: first[value] for key, value in scores.items()}


def reciprocal_rank_fusion(
    lists: Sequence[Mapping[str, float]], *, k: int, weights: Sequence[float]
) -> dict[str, float]:
    """Fuse higher-is-better score lists by ``sum w / (k + rank)``.

    Raises:
        ValueError: if ``weights`` and ``lists`` differ in length.
    """
    if len(lists) != len(weights):
        raise ValueError("one weight per list")
    fused: dict[str, float] = {}
    for scores, weight in zip(lists, weights, strict=True):
        for key, rank in _ranks(scores).items():
            fused[key] = fused.get(key, 0.0) + weight / (k + rank)
    return fused


def weighted_fusion(
    lists: Sequence[Mapping[str, float]], *, weights: Sequence[float]
) -> dict[str, float]:
    """Fuse score lists in ``[0, 1]`` by ``sum w * s``; an absent record gets 0 from a list.

    Raises:
        ValueError: if ``weights`` and ``lists`` differ in length, or a score
            is not in the unit interval.
    """
    if len(lists) != len(weights):
        raise ValueError("one weight per list")
    fused: dict[str, float] = {}
    for scores, weight in zip(lists, weights, strict=True):
        for key, value in scores.items():
            if not 0.0 <= value <= 1.0:  # NaN fails too
                raise ValueError(f"a score for weighted fusion is in the unit interval: {value!r}")
            fused[key] = fused.get(key, 0.0) + weight * value
    return fused


def similarity_from_distance(distance: float) -> float:
    """Map a cosine distance (``[0, 2]``) to a similarity in ``[0, 1]``, 1 for identical."""
    return min(1.0, max(0.0, 1.0 - distance / 2.0))


def lexical_unit(rank: float) -> float:
    """Map a lexical rank of at least zero to ``[0, 1)`` by ``r / (1 + r)``."""
    rank = max(0.0, rank)
    return rank / (1.0 + rank)


def fuse(
    distances: Mapping[str, float], ranks: Mapping[str, float], config: FusionConfig
) -> dict[str, float]:
    """Fuse the dense list (record -> distance) and the lexical list (record -> rank).

    Returns a relevance for every record in either list, finite and not
    negative.
    """
    weights = (config.dense_weight, config.lexical_weight)
    if config.method == "rrf":
        dense = {key: -value for key, value in distances.items()}
        return reciprocal_rank_fusion([dense, dict(ranks)], k=config.rrf_k, weights=weights)
    dense = {key: similarity_from_distance(value) for key, value in distances.items()}
    lexical = {key: lexical_unit(value) for key, value in ranks.items()}
    return weighted_fusion([dense, lexical], weights=weights)
