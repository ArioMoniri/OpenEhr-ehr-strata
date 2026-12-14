"""The evaluation file formats: questions, ground truth, run outputs, ratings and results.

What each file is and why it looks as it does is in ADR-0023 and
``docs/eval/FORMATS.md``; ``tests/contract/test_eval_contract.py`` pins it.
This module is imported as ``ehr_strata.contracts.eval`` (a submodule of the
contracts package, not re-exported name by name).

Four guarantees run through every format:

* every retrieved item keeps its composition UID and entry path (project
  rule 2), and every run states the arm, ablation, index version, commit,
  cohort and protocol that produced it;
* question sets carry their split, their cohort and a content hash, and runs
  and results name the hash and the protocol they ran under, so that a run on
  evaluation questions cannot pass for development work;
* a pilot runs on development questions only and a final run on evaluation
  questions only, and ``report_kind`` refuses to present a pilot as final;
* "not rated" is a status, never a relevance value, and a rater is a code
  and a role, never a name.

Nothing here judges a record clinically (project rule 4): a grade or a
relevance value says whether an item answers a retrieval question.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import IO, Any, Final, Literal, Self, get_args
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from ehr_strata.contracts.index import StructuredFilter
from ehr_strata.contracts.records import OBJECT_VERSION_ID_PATTERN, ensure_aware
from ehr_strata.contracts.retrieval import (
    ABLATIONS_OF_THE_TIERED_MODE,
    K_PER_TIER_MAX,
    Ablation,
    IndexVersion,
    LayeredContext,
    RetrievalMode,
)
from ehr_strata.contracts.tiers import Band, Tier

__all__ = [
    "ARM_MODE",
    "FORMAT_VERSION",
    "K_MAX",
    "RATINGS_COLUMNS",
    "RESULTS_COLUMNS",
    "AblationLabel",
    "Arm",
    "BlindingEntry",
    "BlindingKey",
    "CohortRef",
    "GroundTruth",
    "Judgement",
    "Manifest",
    "ManifestEntry",
    "ProtocolRef",
    "Question",
    "QuestionRun",
    "QuestionSet",
    "RaterRole",
    "RatingRow",
    "RelevanceSource",
    "ResultRow",
    "RunFile",
    "RunItem",
    "RunKind",
    "Split",
    "check_disjoint_splits",
    "check_run_against",
    "read_ratings_csv",
    "read_results_csv",
    "report_kind",
    "report_title",
    "resolve_ground_truth",
    "write_ratings_csv",
    "write_results_csv",
]

FORMAT_VERSION: Final = "1"

K_MAX: Final[int] = 3 * K_PER_TIER_MAX
"""Largest total cut-off: three tiers of at most ``K_PER_TIER_MAX`` items."""

Split = Literal["development", "evaluation"]
"""Tuning uses only the development split; the evaluation split is scored once."""

RunKind = Literal["pilot", "final"]
"""``pilot``: automatic metrics on a synthetic cohort over the development
split only, no clinician ratings, not the evaluation. Preliminary results
are seen before the protocol is signed off, so they must not expose a single
evaluation question. ``final``: the evaluation run of the committed protocol
over the evaluation split."""

SPLIT_OF_RUN_KIND: Final[Mapping[str, Split]] = {"pilot": "development", "final": "evaluation"}

Arm = Literal["tiered", "flat_vector", "flat_aql", "flat_aql_order"]
"""The compared systems. ``flat_aql_order`` is the flat AQL mode with no
question filtering, the pure AQL order decided on issue 108."""

ARM_MODE: Final[Mapping[str, RetrievalMode]] = {
    "tiered": "tiered",
    "flat_vector": "flat_vector",
    "flat_aql": "flat_aql",
    "flat_aql_order": "flat_aql",
}
"""The retrieval mode each arm runs; a run's results must come from it."""

AblationLabel = Literal["none", "no_links", "no_time", "no_tier2"]
"""One ablation per run; ``none`` is the full arm."""

RaterRole = Literal["physician", "nurse", "pharmacist", "other_clinician"]

RelevanceSource = Literal["ground_truth", "ratings"]
"""Where a row's relevance comes from: the generator's ground truth or the
clinician ratings (final runs only)."""

_HEX40 = r"^[0-9a-f]{40}$"
_HEX64 = r"^[0-9a-f]{64}$"
_RECORD_ID = _HEX64
"""``record_id`` as ADR-0021 defines it."""
_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
_ENTRY_PATH = r"^/\S.*$"
_INDEX_FREE_ARMS: Final = frozenset({"flat_aql", "flat_aql_order"})


def _not_bool(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError(f"an integer is expected, not {value!r}")
    return value


def _ablation_fits(arm: str, ablation: str) -> None:
    if ablation in ABLATIONS_OF_THE_TIERED_MODE and ARM_MODE[arm] != "tiered":
        raise ValueError(f"ablation {ablation!r} exists only in the tiered mode, not in {arm!r}")


def _split_fits(kind: str, split: str) -> None:
    expected = SPLIT_OF_RUN_KIND[kind]
    if split != expected:
        raise ValueError(f"a {kind} run is on the {expected} split, not {split!r}")


def _sha256(payload: object) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CohortRef(BaseModel, frozen=True, extra="forbid"):
    """The generated cohort: recipe and seed, never the data itself."""

    kind: Literal["synthetic"] = "synthetic"
    recipe: str = Field(min_length=1)
    seed: int = Field(ge=0)
    size: int = Field(ge=1)


# Questions -------------------------------------------------------------------


class Question(BaseModel, frozen=True, extra="forbid"):
    """One ward-style question about one generated patient.

    ``text`` is stored in Unicode NFC and ``as_of`` in UTC, so that the
    question set's hash does not depend on how they were written.
    """

    question_id: str = Field(pattern=_ID)
    question_type: str = Field(pattern=_ID)
    patient_generator_id: str = Field(pattern=_ID)
    """The patient's generator ID; the manifest gives the EHR ID."""
    text: str = Field(min_length=1)
    as_of: datetime
    """Reference instant of the request."""
    filters: tuple[StructuredFilter, ...] = ()
    for_rating: bool = False
    """In the subset that goes to the clinician raters (evaluation split only)."""

    @field_validator("as_of")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_aware(value).astimezone(UTC)

    @field_validator("text")
    @classmethod
    def _nfc_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question text is blank")
        return unicodedata.normalize("NFC", value)


def _question_set_hash(split: str, cohort: CohortRef, questions: Sequence[Question]) -> str:
    return _sha256(
        {
            "split": split,
            "cohort": cohort.model_dump(mode="json"),
            "questions": [q.model_dump(mode="json") for q in questions],
        }
    )


class QuestionSet(BaseModel, frozen=True, extra="forbid"):
    """A question file: one split of one cohort, its questions and their content hash.

    The hash covers the split, the cohort and every question in order (the
    order is significant), so a question edited, reordered or moved between
    splits after a run no longer matches what the run names. Build one with
    ``QuestionSet.build``.
    """

    format_version: Literal["1"] = FORMAT_VERSION
    split: Split
    cohort: CohortRef
    questions: tuple[Question, ...]
    content_sha256: str = Field(pattern=_HEX64)

    @classmethod
    def build(cls, split: Split, cohort: CohortRef, questions: Iterable[Question]) -> QuestionSet:
        """Return the question set with its content hash computed."""
        qs = tuple(questions)
        return cls(
            split=split,
            cohort=cohort,
            questions=qs,
            content_sha256=_question_set_hash(split, cohort, qs),
        )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [q.question_id for q in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("every question ID appears once")
        if self.split != "evaluation" and any(q.for_rating for q in self.questions):
            raise ValueError("the rating subset is drawn from the evaluation split only")
        if self.content_sha256 != _question_set_hash(self.split, self.cohort, self.questions):
            raise ValueError("content_sha256 does not match the split, cohort and questions")
        return self

    def question(self, question_id: str) -> Question | None:
        """Return the question with ``question_id``, or ``None``."""
        return next((q for q in self.questions if q.question_id == question_id), None)


def check_disjoint_splits(development: QuestionSet, evaluation: QuestionSet) -> None:
    """Refuse a development and an evaluation set that share a patient.

    Raises:
        ValueError: if the splits are not development then evaluation, or a
            patient generator ID appears in both.
    """
    if development.split != "development" or evaluation.split != "evaluation":
        raise ValueError("expected the development split, then the evaluation split")
    shared = {q.patient_generator_id for q in development.questions} & {
        q.patient_generator_id for q in evaluation.questions
    }
    if shared:
        raise ValueError(f"patients in both splits: {sorted(shared)}")


# Ground truth -------------------------------------------------------------


class Judgement(BaseModel, frozen=True, extra="forbid"):
    """One relevant entry for one question, named by generator ID and entry path.

    Grades are 1 (partly relevant) to 3 (essential); an entry with no
    judgement has grade 0, not relevant. UIDs come only from the manifest.
    """

    question_id: str = Field(pattern=_ID)
    generator_id: str = Field(pattern=_ID)
    """The composition's generator ID, resolved through the manifest."""
    entry_path: str = Field(pattern=_ENTRY_PATH)
    grade: int = Field(ge=1, le=3)

    _grade_int = field_validator("grade", mode="before")(_not_bool)


def _ground_truth_hash(
    cohort: CohortRef, question_set_sha256: str, judgements: Sequence[Judgement]
) -> str:
    return _sha256(
        {
            "cohort": cohort.model_dump(mode="json"),
            "question_set_sha256": question_set_sha256,
            "judgements": [j.model_dump(mode="json") for j in judgements],
        }
    )


class GroundTruth(BaseModel, frozen=True, extra="forbid"):
    """The ground-truth file of one question set, derived from the generator.

    ``content_sha256`` covers the cohort, the question set's hash and every
    judgement in order. Build one with ``GroundTruth.build``.
    """

    format_version: Literal["1"] = FORMAT_VERSION
    cohort: CohortRef
    question_set_sha256: str = Field(pattern=_HEX64)
    judgements: tuple[Judgement, ...]
    content_sha256: str = Field(pattern=_HEX64)

    @classmethod
    def build(
        cls, cohort: CohortRef, question_set_sha256: str, judgements: Iterable[Judgement]
    ) -> GroundTruth:
        """Return the ground truth with its content hash computed."""
        js = tuple(judgements)
        return cls(
            cohort=cohort,
            question_set_sha256=question_set_sha256,
            judgements=js,
            content_sha256=_ground_truth_hash(cohort, question_set_sha256, js),
        )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        keys = [(j.question_id, j.generator_id, j.entry_path) for j in self.judgements]
        if len(keys) != len(set(keys)):
            raise ValueError("an entry is judged once per question")
        expected = _ground_truth_hash(self.cohort, self.question_set_sha256, self.judgements)
        if self.content_sha256 != expected:
            raise ValueError("content_sha256 does not match the ground truth")
        return self


class ManifestEntry(BaseModel, frozen=True, extra="forbid"):
    """What the loader's manifest says about one generated composition."""

    ehr_id: UUID
    composition_uid: str = Field(pattern=OBJECT_VERSION_ID_PATTERN)


class Manifest(BaseModel, frozen=True, extra="forbid"):
    """The view of the loader's manifest (issue 13) that the evaluation reads.

    The loader owns the manifest's file format; this is what it must provide.
    """

    cohort: CohortRef
    patients: Mapping[str, UUID]
    """Patient generator ID to EHR ID."""
    compositions: Mapping[str, ManifestEntry]
    """Composition generator ID to EHR ID and composition UID."""


def resolve_ground_truth(
    truth: GroundTruth, questions: QuestionSet, manifest: Manifest
) -> dict[str, dict[tuple[str, str], int]]:
    """Return, per question, the grade of each relevant (composition UID, entry path).

    Every question of the set has an entry, empty if nothing is relevant.

    Raises:
        ValueError: if the ground truth is for another question set, the
            three files name different cohorts, a judgement names a question
            that is not in the set, or an entry is not in the EHR of the
            question's patient.
        KeyError: if a generator ID is not in the manifest.
    """
    if truth.question_set_sha256 != questions.content_sha256:
        raise ValueError("the ground truth is for another question set")
    if not truth.cohort == questions.cohort == manifest.cohort:
        raise ValueError("the ground truth, question set and manifest name different cohorts")
    resolved: dict[str, dict[tuple[str, str], int]] = {
        q.question_id: {} for q in questions.questions
    }
    for j in truth.judgements:
        question = questions.question(j.question_id)
        if question is None:
            raise ValueError(f"question {j.question_id} is not in the question set")
        if j.generator_id not in manifest.compositions:
            raise KeyError(f"generator ID {j.generator_id} is not in the manifest")
        if question.patient_generator_id not in manifest.patients:
            raise KeyError(f"patient {question.patient_generator_id} is not in the manifest")
        entry = manifest.compositions[j.generator_id]
        if entry.ehr_id != manifest.patients[question.patient_generator_id]:
            raise ValueError(
                f"{j.generator_id} is not in the EHR of the patient of {j.question_id}"
            )
        resolved[j.question_id][(entry.composition_uid, j.entry_path)] = j.grade
    return resolved


# Runs -------------------------------------------------------------------------


class ProtocolRef(BaseModel, frozen=True, extra="forbid"):
    """The committed evaluation protocol (issue 46) a run follows."""

    version: str = Field(min_length=1)
    commit: str = Field(pattern=_HEX40)
    """Commit that holds the protocol; it must predate the run's commit."""
    sha256: str = Field(pattern=_HEX64)
    """SHA-256 of the protocol file's bytes."""


class RunItem(BaseModel, frozen=True, extra="forbid"):
    """One retrieved item at one rank, with its provenance."""

    rank: int = Field(ge=1)
    record_id: str = Field(pattern=_RECORD_ID)
    ehr_id: UUID
    composition_uid: str = Field(pattern=OBJECT_VERSION_ID_PATTERN)
    entry_path: str = Field(pattern=_ENTRY_PATH)
    tiers: tuple[Tier, ...] = Field(min_length=1)
    band: Band | None
    score: float = Field(allow_inf_nan=False)
    is_entry: bool
    tier2: bool
    """The item is in Tier 2; a report for a reader without the Tier 2 scope drops it."""

    @model_validator(mode="after")
    def _tier2_mark(self) -> Self:
        if list(self.tiers) != sorted(set(self.tiers)):
            raise ValueError("tiers are ascending, without repeats")
        if self.tier2 != (2 in self.tiers):
            raise ValueError("tier2 is set if and only if 2 is in tiers")
        return self


class QuestionRun(BaseModel, frozen=True, extra="forbid"):
    """The output of one arm for one question: ``ranked()`` cut at k."""

    question_id: str = Field(pattern=_ID)
    mode: RetrievalMode
    ablations: tuple[Ablation, ...]
    index_version: IndexVersion
    latency_ms: float = Field(ge=0, allow_inf_nan=False)
    items: tuple[RunItem, ...]

    @classmethod
    def from_context(
        cls, question_id: str, ctx: LayeredContext, *, k: int, latency_ms: float
    ) -> QuestionRun:
        """Return the first ``k`` items of ``ctx.ranked()`` with their provenance."""
        items = tuple(
            RunItem(
                rank=rank,
                record_id=item.record_id,
                ehr_id=item.provenance.ehr_id,
                composition_uid=item.provenance.composition_uid,
                entry_path=item.provenance.entry_path,
                tiers=tuple(sorted(item.tiers)),
                band=item.band,
                score=item.score,
                is_entry=item.is_entry,
                tier2=2 in item.tiers,
            )
            for rank, item in enumerate(ctx.ranked()[:k], start=1)
        )
        return cls(
            question_id=question_id,
            mode=ctx.mode,
            ablations=tuple(sorted(ctx.ablations)),
            index_version=ctx.index_version,
            latency_ms=latency_ms,
            items=items,
        )


class RunFile(BaseModel, frozen=True, extra="forbid"):
    """The stored output of one arm and ablation over one question set."""

    format_version: Literal["1"] = FORMAT_VERSION
    run_kind: RunKind
    arm: Arm
    ablation: AblationLabel
    protocol: ProtocolRef
    commit: str = Field(pattern=_HEX40)
    """Clean commit the run was made from; a dirty tree has none."""
    question_set_sha256: str = Field(pattern=_HEX64)
    split: Split
    """``development`` for a pilot, ``evaluation`` for a final run."""
    cohort: CohortRef
    k: int = Field(ge=1, le=K_MAX)
    """Total cut-off of ``ranked()``, the same for every arm. Unchanged by
    ``without_tier2``."""
    index_version: IndexVersion
    tier2_included: bool = True
    """False when Tier 2 items were removed for a reader without the scope."""
    questions: tuple[QuestionRun, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _ablation_fits(self.arm, self.ablation)
        _split_fits(self.run_kind, self.split)
        if self.ablation == "no_tier2" and self.tier2_included:
            raise ValueError("a no_tier2 run includes no Tier 2: set tier2_included false")
        expected = () if self.ablation == "none" else (self.ablation,)
        ids: set[str] = set()
        for q in self.questions:
            if q.question_id in ids:
                raise ValueError(f"question {q.question_id} appears twice")
            ids.add(q.question_id)
            if q.mode != ARM_MODE[self.arm]:
                raise ValueError(f"question {q.question_id}: mode {q.mode!r} is not {self.arm!r}'s")
            if q.ablations != expected:
                raise ValueError(f"question {q.question_id}: ablations are not the run's")
            if q.index_version != self.index_version:
                raise ValueError(f"question {q.question_id}: another index version")
            if len(q.items) > self.k:
                raise ValueError(f"question {q.question_id} has more than k items")
            if [i.rank for i in q.items] != list(range(1, len(q.items) + 1)):
                raise ValueError(f"question {q.question_id}: rank is not 1, 2, ...")
            if len({i.record_id for i in q.items}) != len(q.items):
                raise ValueError(f"question {q.question_id}: an item appears twice")
            if not self.tier2_included and any(i.tier2 for i in q.items):
                raise ValueError(f"question {q.question_id} holds a Tier 2 item")
        return self

    def without_tier2(self) -> RunFile:
        """Return the run with every Tier 2 item removed and the ranks closed up.

        ``k`` is unchanged, so a list may hold fewer than ``k`` items.
        """
        data = self.model_dump()
        for q in data["questions"]:
            kept = [i for i in q["items"] if not i["tier2"]]
            for rank, item in enumerate(kept, start=1):
                item["rank"] = rank
            q["items"] = kept
        data["tier2_included"] = False
        return RunFile.model_validate(data)


def check_run_against(run: RunFile, questions: QuestionSet) -> None:
    """Refuse a run that is not over ``questions``.

    Raises:
        ValueError: if the hash, split or cohort differ, or the run holds a
            question that is not in the set.
    """
    if run.question_set_sha256 != questions.content_sha256:
        raise ValueError("the run names another question set")
    if run.split != questions.split:
        raise ValueError(f"the run's split {run.split!r} is not the set's {questions.split!r}")
    if run.cohort != questions.cohort:
        raise ValueError("the run's cohort is not the question set's")
    known = {q.question_id for q in questions.questions}
    stray = sorted(q.question_id for q in run.questions if q.question_id not in known)
    if stray:
        raise ValueError(f"questions not in the question set: {stray}")


# Ratings -----------------------------------------------------------------------


class RatingRow(BaseModel, frozen=True, extra="forbid"):
    """One rater's judgement of one item for one question, blind to the arm.

    ``relevance`` is 0 (not relevant) to 3 (essential) when ``status`` is
    ``rated`` and empty when it is ``not_rated``; no value stands for "not
    rated". The rater is a code and a role, never a name.
    """

    rater_id: str = Field(pattern=r"^R[0-9]{1,3}$")
    rater_role: RaterRole
    question_id: str = Field(pattern=_ID)
    item_id: str = Field(pattern=_RECORD_ID)
    """The item's ``record_id`` (ADR-0021)."""
    blinded_label: str = Field(pattern=r"^[A-Z]$")
    """Stands for an arm; the key is in a separate ``BlindingKey`` file."""
    status: Literal["rated", "not_rated"]
    relevance: int | None = Field(ge=0, le=3)

    _relevance_int = field_validator("relevance", mode="before")(_not_bool)

    @model_validator(mode="after")
    def _status_matches(self) -> Self:
        if (self.status == "rated") != (self.relevance is not None):
            raise ValueError("relevance is given if and only if status is rated")
        return self


class BlindingEntry(BaseModel, frozen=True, extra="forbid"):
    """Which arm and ablation a blinded label stands for in one question."""

    question_id: str = Field(pattern=_ID)
    blinded_label: str = Field(pattern=r"^[A-Z]$")
    arm: Arm
    ablation: AblationLabel


class BlindingKey(BaseModel, frozen=True, extra="forbid"):
    """The key that unblinds a rating sheet; kept from the raters until they finish."""

    format_version: Literal["1"] = FORMAT_VERSION
    entries: tuple[BlindingEntry, ...]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        labels = [(e.question_id, e.blinded_label) for e in self.entries]
        arms = [(e.question_id, e.arm, e.ablation) for e in self.entries]
        if len(labels) != len(set(labels)) or len(arms) != len(set(arms)):
            raise ValueError("a label stands for one arm per question, and an arm has one label")
        return self


RATINGS_COLUMNS: Final[tuple[str, ...]] = tuple(RatingRow.model_fields)


# Results ----------------------------------------------------------------------


_Metric = Field(ge=0, le=1, allow_inf_nan=False)
_OptionalMetric = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class ResultRow(BaseModel, frozen=True, extra="forbid"):
    """One row of ``results.csv``: one arm and ablation over one question set.

    The metrics are defined in ``docs/eval/FORMATS.md`` (Metric definitions).
    """

    run_kind: RunKind
    cohort_kind: Literal["synthetic"]
    cohort_size: int = Field(ge=1)
    question_count: int = Field(ge=1)
    scored_question_count: int = Field(ge=0)
    """Questions with at least one relevant item; the means are over these."""
    split: Split
    mode: Arm
    ablation: AblationLabel
    commit: str = Field(pattern=_HEX40)
    protocol_version: str = Field(min_length=1)
    protocol_sha256: str = Field(pattern=_HEX64)
    question_set_sha256: str = Field(pattern=_HEX64)
    ground_truth_sha256: str = Field(pattern=_HEX64)
    relevance_source: RelevanceSource
    rules_version: str = Field(min_length=1)
    embedding_model_id: str | None = Field(min_length=1)
    index_as_of: datetime
    tier2_included: bool
    k: int = Field(ge=1, le=K_MAX)
    recall_at_k: float = _Metric
    precision_at_k: float = _Metric
    ndcg_at_k: float = _Metric
    mrr: float = _Metric
    latency_ms_p50: float = Field(ge=0, allow_inf_nan=False)
    latency_ms_p95: float = Field(ge=0, allow_inf_nan=False)
    bootstrap_seed: int | None = Field(default=None, ge=0)
    bootstrap_resamples: int | None = Field(default=None, ge=1)
    recall_at_k_ci_low: float | None = _OptionalMetric
    recall_at_k_ci_high: float | None = _OptionalMetric
    precision_at_k_ci_low: float | None = _OptionalMetric
    precision_at_k_ci_high: float | None = _OptionalMetric
    ndcg_at_k_ci_low: float | None = _OptionalMetric
    ndcg_at_k_ci_high: float | None = _OptionalMetric
    mrr_ci_low: float | None = _OptionalMetric
    mrr_ci_high: float | None = _OptionalMetric

    _aware = field_validator("index_as_of")(ensure_aware)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _ablation_fits(self.mode, self.ablation)
        _split_fits(self.run_kind, self.split)
        if self.ablation == "no_tier2" and self.tier2_included:
            raise ValueError("a no_tier2 row includes no Tier 2")
        if self.relevance_source == "ratings" and self.run_kind != "final":
            raise ValueError("relevance from clinician ratings exists only in a final run")
        if self.scored_question_count > self.question_count:
            raise ValueError("scored_question_count exceeds question_count")
        if (self.embedding_model_id is None) != (self.mode in _INDEX_FREE_ARMS):
            raise ValueError("embedding_model_id is empty for the flat AQL arms and only there")
        any_ci = False
        for metric in ("recall_at_k", "precision_at_k", "ndcg_at_k", "mrr"):
            low = getattr(self, f"{metric}_ci_low")
            high = getattr(self, f"{metric}_ci_high")
            if (low is None) != (high is None):
                raise ValueError(f"{metric}: give both ci bounds or neither")
            if low is not None:
                any_ci = True
                if not low <= getattr(self, metric) <= high:
                    raise ValueError(f"{metric}: the ci does not contain the value")
        if any_ci and (self.bootstrap_seed is None or self.bootstrap_resamples is None):
            raise ValueError("a bootstrap ci names its seed and number of resamples")
        return self


RESULTS_COLUMNS: Final[tuple[str, ...]] = tuple(ResultRow.model_fields)


# CSV ---------------------------------------------------------------------------

_INT = re.compile(r"-?(0|[1-9][0-9]*)")


def _column_kinds(model: type[BaseModel]) -> dict[str, str]:
    kinds: dict[str, str] = {}
    for name, info in model.model_fields.items():
        args = set(get_args(info.annotation)) or {info.annotation}
        if bool in args:
            kinds[name] = "bool"
        elif int in args:
            kinds[name] = "int"
    return kinds


def _parse(column: str, kind: str | None, cell: str) -> object:
    if cell == "":
        return None
    if kind == "bool":
        if cell not in ("true", "false"):
            raise ValueError(f"{column}: {cell!r} is not true or false")
        return cell == "true"
    if kind == "int":
        if _INT.fullmatch(cell) is None:
            raise ValueError(f"{column}: {cell!r} is not an integer")
        return int(cell)
    return cell


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _write(rows: Iterable[BaseModel], columns: Sequence[str], out: IO[str]) -> None:
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_cell(getattr(row, c)) for c in columns])


def _read(source: IO[str], model: type[BaseModel], columns: Sequence[str]) -> list[dict[str, Any]]:
    kinds = _column_kinds(model)
    reader = csv.reader(source)
    header = next(reader, None)
    if header is None or tuple(header) != tuple(columns):
        raise ValueError(f"the header is not {','.join(columns)}")
    rows: list[dict[str, Any]] = []
    for line in reader:
        if len(line) != len(columns):
            raise ValueError(f"row {reader.line_num} has {len(line)} cells, not {len(columns)}")
        rows.append({c: _parse(c, kinds.get(c), v) for c, v in zip(columns, line, strict=True)})
    return rows


def write_ratings_csv(rows: Iterable[RatingRow], out: IO[str]) -> None:
    """Write a ratings CSV; ``not_rated`` rows have an empty relevance cell."""
    _write(rows, RATINGS_COLUMNS, out)


def read_ratings_csv(source: IO[str]) -> list[RatingRow]:
    """Read and validate a ratings CSV; integers are plain decimal digits.

    Raises:
        ValueError: on another header, an invalid row, or the same rater,
            question and item twice.
    """
    rows = [RatingRow.model_validate(r) for r in _read(source, RatingRow, RATINGS_COLUMNS)]
    keys = [(r.rater_id, r.question_id, r.item_id) for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError("a rater rates an item of a question twice")
    return rows


def write_results_csv(rows: Iterable[ResultRow], out: IO[str]) -> None:
    """Write ``results.csv``."""
    _write(rows, RESULTS_COLUMNS, out)


def _result_key(row: ResultRow) -> tuple[object, ...]:
    return (
        row.run_kind,
        row.question_set_sha256,
        row.mode,
        row.ablation,
        row.k,
        row.tier2_included,
        row.relevance_source,
    )


def read_results_csv(source: IO[str]) -> list[ResultRow]:
    """Read and validate ``results.csv``; integers and booleans are parsed strictly.

    Raises:
        ValueError: on another header, an invalid row, or the same run kind,
            question set, mode, ablation, k, Tier 2 inclusion and relevance
            source twice.
    """
    rows = [ResultRow.model_validate(r) for r in _read(source, ResultRow, RESULTS_COLUMNS)]
    keys = [_result_key(r) for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError("a combination of mode, ablation and k appears twice")
    return rows


# Reports -----------------------------------------------------------------------


_TITLES: Final[Mapping[str, str]] = {
    "pilot": (
        "PILOT run on development questions: synthetic cohort, automatic metrics only, "
        "no clinician ratings. Not the evaluation."
    ),
    "final": "Evaluation results",
}

_SHARED_FIELDS: Final = (
    "run_kind",
    "commit",
    "protocol_version",
    "protocol_sha256",
    "cohort_kind",
    "cohort_size",
    "tier2_included",
    "question_set_sha256",
    "ground_truth_sha256",
    "rules_version",
    "index_as_of",
)


def report_title(kind: RunKind) -> str:
    """Return the heading a report of ``kind`` must carry."""
    return _TITLES[kind]


def report_kind(
    rows: Sequence[ResultRow],
    *,
    claim: RunKind,
    question_sets: Iterable[QuestionSet],
    ratings: Sequence[RatingRow] | None = None,
) -> RunKind:
    """Return the kind of report ``rows`` make, refusing anything that is not sound.

    The rows must share run kind, commit, protocol, cohort, Tier 2 inclusion,
    question set, ground truth, rules version and index ``as_of``, and match
    their question set (one of
    ``question_sets``) in split, size and cohort. ``claim`` must be the rows'
    kind. A pilot has no ratings; a final report has at least one rated item,
    and every rating names a question of its evaluation question set.

    Raises:
        ValueError: if any of this does not hold.
    """
    if not rows:
        raise ValueError("no results: the report would be empty")
    if len({r.run_kind for r in rows}) > 1:
        raise ValueError("the results mix pilot and final runs (run_kind)")
    for field in _SHARED_FIELDS:
        if len({getattr(r, field) for r in rows}) > 1:
            raise ValueError(f"the results mix values of {field}")
    first = rows[0]
    kind: RunKind = first.run_kind
    if claim != kind:
        raise ValueError(f"a {kind} run cannot be presented as {claim}")
    sets = {qs.content_sha256: qs for qs in question_sets}
    qs = sets.get(first.question_set_sha256)
    if qs is None:
        raise ValueError("the results' question set was not given")
    if first.split != qs.split:
        raise ValueError("the results' split is not their question set's")
    if first.cohort_size != qs.cohort.size or first.cohort_kind != qs.cohort.kind:
        raise ValueError("the results' cohort is not their question set's")
    for row in rows:
        if row.question_count != len(qs.questions):
            raise ValueError(f"question_count {row.question_count} is not {len(qs.questions)}")
    if kind == "pilot":
        if ratings:
            raise ValueError("a pilot run has no clinician ratings")
        return kind
    if not ratings or not any(r.status == "rated" for r in ratings):
        raise ValueError("a final report needs the clinician ratings; none is rated")
    if qs.split != "evaluation":
        raise ValueError("ratings belong to the evaluation question set")
    known = {q.question_id for q in qs.questions}
    stray = sorted({r.question_id for r in ratings if r.question_id not in known})
    if stray:
        raise ValueError(f"ratings name questions not in the question set: {stray}")
    return kind
