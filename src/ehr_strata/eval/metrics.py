"""Retrieval metrics over stored runs, exactly as ``docs/eval/FORMATS.md`` defines them.

Relevance is graded: an entry's grade comes from the ground truth or from the
clinician ratings, 0 for an entry with no judgement, and an entry is relevant
when its grade is at least 1. Every metric reads the first ``k`` items of the
stored list. A question with no relevant item is not scored (each metric
returns ``None`` for it) and is left out of the means, but it is still timed.

Nothing here judges a record clinically (project rule 4): a grade says only
whether an item answers a retrieval question.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Final

from ehr_strata.contracts.eval import RatingRow, RelevanceSource, ResultRow, RunFile, RunItem

__all__ = [
    "DEFAULT_BOOTSTRAP_RESAMPLES",
    "QuestionScore",
    "bootstrap_ci",
    "grades_from_ratings",
    "ground_truth_key",
    "ndcg_at_k",
    "percentile",
    "precision_at_k",
    "rating_key",
    "recall_at_k",
    "reciprocal_rank",
    "result_row",
    "score_question",
]

DEFAULT_BOOTSTRAP_RESAMPLES: Final = 10_000

type Grades = Mapping[Hashable, int]


def _relevant(grades: Grades) -> set[Hashable]:
    return {key for key, grade in grades.items() if grade >= 1}


def recall_at_k(ranked: Sequence[Hashable], grades: Grades, k: int) -> float | None:
    """Relevant items in the top ``k`` over the question's relevant items; ``None`` if none."""
    relevant = _relevant(grades)
    if not relevant:
        return None
    return sum(1 for key in ranked[:k] if key in relevant) / len(relevant)


def precision_at_k(ranked: Sequence[Hashable], grades: Grades, k: int) -> float | None:
    """Relevant items in the top ``k`` over ``k`` (not the list length); ``None`` if none."""
    relevant = _relevant(grades)
    if not relevant:
        return None
    return sum(1 for key in ranked[:k] if key in relevant) / k


def _dcg(gains: Iterable[int]) -> float:
    return math.fsum((2**g - 1) / math.log2(rank + 1) for rank, g in enumerate(gains, start=1))


def ndcg_at_k(ranked: Sequence[Hashable], grades: Grades, k: int) -> float | None:
    """DCG@k (gain ``2^g - 1``, discount ``1/log2(rank + 1)``) over the ideal DCG@k.

    The ideal ranking is every judged entry in descending grade, cut at ``k``.
    ``None`` if the question has no relevant item.
    """
    if not _relevant(grades):
        return None
    ideal = _dcg(sorted(grades.values(), reverse=True)[:k])
    return _dcg(grades.get(key, 0) for key in ranked[:k]) / ideal


def reciprocal_rank(ranked: Sequence[Hashable], grades: Grades, k: int) -> float | None:
    """1 / rank of the first relevant item in the top ``k``, 0 if none; ``None`` if unscored."""
    relevant = _relevant(grades)
    if not relevant:
        return None
    for rank, key in enumerate(ranked[:k], start=1):
        if key in relevant:
            return 1 / rank
    return 0.0


@dataclass(frozen=True, slots=True)
class QuestionScore:
    """The four metrics of one scored question."""

    recall: float
    precision: float
    ndcg: float
    reciprocal_rank: float


def score_question(
    ranked: Sequence[Hashable],
    grades: Grades,
    k: int,
    *,
    exclude: Collection[Hashable] = frozenset(),
) -> QuestionScore | None:
    """Score one question, or return ``None`` if it has no relevant item.

    ``exclude`` names entries (the Tier 2 ones after ``without_tier2``) that
    are removed from the relevant set and the ideal ranking; ``k`` is unchanged.
    """
    kept = {key: g for key, g in grades.items() if key not in exclude}
    recall = recall_at_k(ranked, kept, k)
    precision = precision_at_k(ranked, kept, k)
    ndcg = ndcg_at_k(ranked, kept, k)
    rr = reciprocal_rank(ranked, kept, k)
    if recall is None or precision is None or ndcg is None or rr is None:
        return None
    return QuestionScore(recall, precision, ndcg, rr)


def grades_from_ratings(rows: Iterable[RatingRow]) -> dict[str, dict[Hashable, int]]:
    """Return, per question, each item's grade: the mean over raters, rounded half up.

    ``not_rated`` rows do not count; an item no rater rated has grade 0.
    Items are keyed by ``record_id`` (``RatingRow.item_id``).
    """
    values: dict[str, dict[Hashable, list[int]]] = defaultdict(dict)
    for row in rows:
        per_item = values[row.question_id].setdefault(row.item_id, [])
        if row.relevance is not None:
            per_item.append(row.relevance)
    return {
        qid: {
            item: math.floor(Fraction(sum(rs), len(rs)) + Fraction(1, 2)) if rs else 0
            for item, rs in items.items()
        }
        for qid, items in values.items()
    }


def percentile(values: Sequence[float], p: float) -> float:
    """The ``p``-th percentile (0 to 100) by Hyndman and Fan type 7 (NumPy's default)."""
    if not values:
        raise ValueError("percentile of no values")
    if not 0 <= p <= 100:
        raise ValueError("p is between 0 and 100")
    ordered = sorted(values)
    h = (len(ordered) - 1) * p / 100
    lower = math.floor(h)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (h - lower) * (ordered[upper] - ordered[lower])


def _mean(values: Sequence[float]) -> float:
    return math.fsum(values) / len(values)


def _bootstrap(
    columns: Sequence[Sequence[float]], *, seed: int, resamples: int
) -> list[tuple[float, float]]:
    """Joint percentile bootstrap of the mean of each column, the row as the unit."""
    n = len(columns[0])
    rng = random.Random(seed)
    means: list[list[float]] = [[] for _ in columns]
    for _ in range(resamples):
        picks = [rng.randrange(n) for _ in range(n)]
        for column, out in zip(columns, means, strict=True):
            out.append(_mean([column[i] for i in picks]))
    return [(percentile(m, 2.5), percentile(m, 97.5)) for m in means]


def bootstrap_ci(
    values: Sequence[float], *, seed: int, resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES
) -> tuple[float, float]:
    """Two-sided 95 % percentile bootstrap interval of the mean, seeded."""
    if not values:
        raise ValueError("bootstrap of no values")
    if resamples < 1:
        raise ValueError("resamples is at least 1")
    return _bootstrap([values], seed=seed, resamples=resamples)[0]


def ground_truth_key(item: RunItem) -> Hashable:
    """An item's key in the resolved ground truth: (composition UID, entry path)."""
    return (item.composition_uid, item.entry_path)


def rating_key(item: RunItem) -> Hashable:
    """An item's key in the ratings: its ``record_id``."""
    return item.record_id


_KEYS: Final[Mapping[str, Callable[[RunItem], Hashable]]] = {
    "ground_truth": ground_truth_key,
    "ratings": rating_key,
}


def result_row(
    run: RunFile,
    grades: Mapping[str, Grades],
    *,
    relevance_source: RelevanceSource,
    ground_truth_sha256: str,
    tier2_keys: Collection[Hashable] | None = None,
    bootstrap_seed: int | None = None,
    bootstrap_resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES,
) -> ResultRow:
    """Score a stored run into one ``results.csv`` row.

    ``grades`` maps each question to its graded entries: the output of
    ``resolve_ground_truth`` (keyed by composition UID and entry path) or of
    ``grades_from_ratings`` (keyed by ``record_id``), as ``relevance_source``
    says. A question missing from ``grades`` has no relevant item.

    For a run without Tier 2, ``tier2_keys`` names the judged entries the
    index assigns to Tier 2, retrieved or not; they leave the relevant set
    and the ideal ranking. Bootstrap intervals are computed only when
    ``bootstrap_seed`` is given.

    Raises:
        ValueError: if a run without Tier 2 has no ``tier2_keys``, or no
            question has a relevant item, or (through ``ResultRow``) a
            bootstrap interval misses its point estimate, which can happen
            with very few resamples; such a row is refused, never clamped.
    """
    if not run.tier2_included and tier2_keys is None:
        raise ValueError("a run without Tier 2 needs the index's tier assignment (tier2_keys)")
    exclude: Collection[Hashable] = (
        frozenset() if run.tier2_included else frozenset(tier2_keys or ())
    )
    key = _KEYS[relevance_source]
    scores = [
        s
        for q in run.questions
        if (
            s := score_question(
                [key(i) for i in q.items], grades.get(q.question_id, {}), run.k, exclude=exclude
            )
        )
        is not None
    ]
    if not scores:
        raise ValueError("no question has a relevant item: nothing to score")
    columns = [
        [s.recall for s in scores],
        [s.precision for s in scores],
        [s.ndcg for s in scores],
        [s.reciprocal_rank for s in scores],
    ]
    names = ("recall_at_k", "precision_at_k", "ndcg_at_k", "mrr")
    metrics: dict[str, float | int | None] = {
        name: _mean(column) for name, column in zip(names, columns, strict=True)
    }
    if bootstrap_seed is not None:
        cis = _bootstrap(columns, seed=bootstrap_seed, resamples=bootstrap_resamples)
        for name, (low, high) in zip(names, cis, strict=True):
            metrics[f"{name}_ci_low"] = low
            metrics[f"{name}_ci_high"] = high
        metrics["bootstrap_seed"] = bootstrap_seed
        metrics["bootstrap_resamples"] = bootstrap_resamples
    latencies = [q.latency_ms for q in run.questions]
    iv = run.index_version
    return ResultRow.model_validate(
        {
            "run_kind": run.run_kind,
            "cohort_kind": run.cohort.kind,
            "cohort_size": run.cohort.size,
            "question_count": len(run.questions),
            "scored_question_count": len(scores),
            "split": run.split,
            "mode": run.arm,
            "ablation": run.ablation,
            "commit": run.commit,
            "protocol_version": run.protocol.version,
            "protocol_sha256": run.protocol.sha256,
            "question_set_sha256": run.question_set_sha256,
            "ground_truth_sha256": ground_truth_sha256,
            "relevance_source": relevance_source,
            "rules_version": iv.rules_version,
            "embedding_model_id": iv.embedding_model_id,
            "index_as_of": iv.as_of,
            "tier2_included": run.tier2_included,
            "k": run.k,
            "latency_ms_p50": percentile(latencies, 50),
            "latency_ms_p95": percentile(latencies, 95),
            **metrics,
        }
    )
