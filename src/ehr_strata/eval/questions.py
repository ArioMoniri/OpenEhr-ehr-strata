"""The question generator: ward-style questions with known relevant entries (issue 47).

**What a question is.** A question asks what the record of one generated
patient says, at the cohort's reference instant (``as_of``): its current
problems, its allergies, its last body weight, what it records about a
relative. None asks for a diagnosis, a judgement or a treatment (project
rule 4). The question types are data, in ``eval/question_templates.yaml``.

**Where relevance comes from.** The relevant entries of a question come from
how the patient was generated, never from a retrieval run and never from a
model. :func:`facts_from_plan` reads the cohort plan of
``ehr_strata.data.cohort`` (the compositions the generator wrote, flattened
the way the index flattens them) and the loader's manifest, and describes
every entry as a :class:`Fact`. Each template names *roles* (:data:`ROLES`),
and :func:`roles_of` says which facts of a patient fill which role. Filler
entries, which only fill the template's mandatory sections, have no role, so
they are never relevant. Judgements name the composition by generator ID and
the entry by its path; ``resolve_ground_truth`` turns them into composition
UIDs through the manifest (project rule 2).

**Splits.** :func:`assign_splits` puts each *unit* (a family with all its
members, or an unrelated patient) in the development or the evaluation split
from the cohort and the unit ID alone, before any question exists, so no
patient is in both and no result can move one. Questions are then drawn per
type and split by a seeded hash of the question ID, and the rating subset is
drawn from the evaluation split the same way.

Everything is deterministic: the same plan and templates give byte-equal
files. All content is synthetic (project rule 3).
"""

from __future__ import annotations

import hashlib
import itertools
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, model_validator

from ehr_strata.canonical import flatten
from ehr_strata.contracts.eval import (
    CohortRef,
    GroundTruth,
    Judgement,
    Question,
    QuestionSet,
    Split,
    check_disjoint_splits,
)
from ehr_strata.contracts.index import QuantityPredicate, StructuredFilter
from ehr_strata.contracts.links import EntryRef
from ehr_strata.contracts.records import ensure_aware
from ehr_strata.data.builders import IPS_TEMPLATE_ID, PROJECT_TEMPLATE_ID, WebTemplate
from ehr_strata.data.cohort import (
    CohortManifest,
    Recipe,
    design_cohort,
    plan_cohort,
    plan_project_cohort,
)
from ehr_strata.data.families.project import MONDO
from ehr_strata.data.loader import CohortPlan, LoadManifest
from ehr_strata.data.templates import DEFAULT_TEMPLATE_DIRECTORY, find_templates, upload_templates
from ehr_strata.links.hereditary import GENOMIC_VARIANT_CLUSTER
from ehr_strata.openehr import OpenEhrClient

__all__ = [
    "DEFAULT_TEMPLATES",
    "ROLES",
    "Fact",
    "GeneratedQuestions",
    "PatientFacts",
    "QuestionTemplates",
    "QuestionType",
    "RoleGrade",
    "SplitFiles",
    "assign_splits",
    "check_no_filler",
    "facts_from_plan",
    "generate",
    "generate_for_cohort",
    "load_templates",
    "roles_of",
    "write_question_files",
]

DEFAULT_TEMPLATES = Path("eval/question_templates.yaml")
"""The committed templates, relative to the repository root."""

ROLES: frozenset[str] = frozenset(
    {
        "problem.recent",
        "problem.problem_list",
        "problem.past_history",
        "allergy",
        "weight.latest",
        "weight.earlier",
        "weight.recent",
        "weight.above_threshold",
        "family_history",
        "family_history.relative",
        "family_history.condition",
        "problem.chronic",
        "problem.resolved",
        "medication.summary",
        "medication.order",
        "medication.long_term",
        "variant_result",
    }
)
"""The kinds of generated entry a template can name as relevant.

- ``problem.recent``: a problem in the current episode's composition;
- ``problem.problem_list``: a problem in the "Problem List" section of an
  earlier composition;
- ``problem.past_history``: a problem in "Past History of Illnesses";
- ``allergy``: an allergy or intolerance that is not the no-allergy filler;
- ``weight.latest`` / ``weight.earlier``: the latest body weight, the others;
- ``weight.recent``: a body weight in the current episode's composition;
- ``weight.above_threshold``: a body weight whose magnitude, as a number, is
  above the question's threshold (same units);
- ``family_history``: an entry about a relative of the patient;
- ``family_history.relative``: an entry about the question's relative;
- ``family_history.condition``: a family history entry coded with the
  question's condition (its MONDO code);
- ``problem.chronic``: a problem whose course label is "Chronic";
- ``problem.resolved``: a problem with a date of resolution;
- ``medication.summary``: a medication summary entry;
- ``medication.order``: a medication order;
- ``medication.long_term``: a medication order whose direction duration is
  "Indefinite";
- ``variant_result``: a laboratory test result that holds a genomic variant
  result.

The last seven come from the project template (ADR-0026, issue 138); a cohort
on the IPS draft template has no fact that fills them.
"""

FactKind = Literal[
    "problem",
    "allergy",
    "weight",
    "family_history",
    "medication_summary",
    "medication_order",
    "variant_result",
    "filler",
]
CompositionRole = Literal["past", "recent", "family_history", "chronic", "genomic"]

_SECTION = re.compile(r"SECTION\.[^,\]]+,'([^']+)'")
_PROBLEM_LIST = "Problem List"
_PAST_HISTORY = "Past History of Illnesses"
_WEIGHT_UNITS = "kg"
_CHRONIC = "Chronic"
_INDEFINITE = "Indefinite"
_FAMILY_HISTORY_PREFIX = "SYNTHETIC family history: "
_MIN_THRESHOLD_GAP = 1.0


# Facts -----------------------------------------------------------------------


@dataclass(frozen=True)
class Fact:
    """One entry the generator wrote into a patient's record."""

    composition_id: str
    """The composition's generator ID (the manifest gives its UID)."""
    entry_path: str
    archetype_id: str
    kind: FactKind
    composition_role: CompositionRole
    """Which of the plan's compositions it is in: past, recent or family history."""
    time: datetime
    text: str | None = None
    magnitude: float | None = None
    units: str | None = None
    relationship: str | None = None
    """For a family history entry, the relationship's display text."""
    course: str | None = None
    """The course label of a problem ("Chronic", "Acute"), as its display text."""
    resolved: bool = False
    """A problem with a date of resolution."""
    duration: str | None = None
    """The direction duration of a medication order ("Indefinite")."""
    code: str | None = None
    """The MONDO code of a problem's or a family history entry's name."""
    condition: str | None = None
    """That code's display text."""

    @property
    def section(self) -> str | None:
        """The name of the template section the entry is in, from its path."""
        match = _SECTION.search(self.entry_path)
        return match.group(1) if match else None


@dataclass(frozen=True)
class PatientFacts:
    """Every generated entry of one patient, and the unit the split assigns."""

    patient_id: str
    unit: str
    """The family ID for a family member, else the patient ID."""
    facts: tuple[Fact, ...]


def _composition_role(generator_id: str, patient_id: str) -> CompositionRole:
    if generator_id == f"{patient_id}-past":
        return "past"
    if generator_id == f"{patient_id}-recent":
        return "recent"
    if generator_id.startswith(f"{patient_id}-family-history-"):
        return "family_history"
    if generator_id == f"{patient_id}-chronic":
        return "chronic"
    if generator_id == f"{patient_id}-genomic":
        return "genomic"
    raise ValueError(f"composition {generator_id} is not one the cohort plan writes")


def _qualified(record: Any) -> dict[str, Any]:
    """The course label, resolution, order duration and MONDO code of a record."""
    displays = {c.code: c.display for c in record.codes}

    def label(key: str) -> str | None:
        code = record.qualifiers.get(key)
        return displays.get(code) if code is not None else None

    mondo = next((c for c in record.codes if c.terminology == MONDO), None)
    return {
        "course": label("course_label"),
        "resolved": "resolution_date" in record.qualifiers,
        "duration": label("direction_duration"),
        "code": mondo.code if mondo is not None else None,
        "condition": mondo.display if mondo is not None else None,
    }


def facts_from_plan(
    plan: CohortPlan,
    load: LoadManifest,
    family_members: Mapping[str, str],
    time_committed: datetime,
) -> tuple[PatientFacts, ...]:
    """Describe every entry of a cohort plan as generator facts.

    Args:
        plan: the ``CohortPlan`` of ``ehr_strata.data.cohort.plan_cohort``.
        load: the loader's ``LoadManifest`` of that plan (EHR IDs,
            composition UIDs and filler entries).
        family_members: patient generator ID to family ID, for family members.
        time_committed: any aware instant; flattening needs one, the facts do
            not depend on it.

    Raises:
        ValueError: an entry is neither filler nor a kind the generator writes,
            or a composition of the plan is not in the manifest.
    """
    if plan.cohort != load.cohort:
        raise ValueError("the plan and the manifest name different cohorts")
    filler = set(load.filler_entries)
    at = ensure_aware(time_committed)
    patients: list[PatientFacts] = []
    for patient in plan.patients:
        facts: list[Fact] = []
        for planned in patient.compositions:
            entry = load.compositions.get(planned.generator_id)
            if entry is None:
                raise ValueError(f"composition {planned.generator_id} is not in the manifest")
            body = {
                **planned.composition,
                "uid": {"_type": "OBJECT_VERSION_ID", "value": entry.composition_uid},
            }
            result = flatten(body, ehr_id=entry.ehr_id, time_committed=at)
            role = _composition_role(planned.generator_id, patient.generator_id)
            for record in result.records:
                path = record.provenance.entry_path
                archetype = record.provenance.archetype_node_id
                texts = [value for _, value in record.text_items]
                time = record.entry_time or record.composition_start
                if time is None:
                    raise ValueError(f"{planned.generator_id}{path} has no time")
                kind: FactKind
                text: str | None = texts[0] if texts else None
                magnitude: float | None = None
                units: str | None = None
                relationship: str | None = None
                if EntryRef.of_record(record) in filler or any(
                    t in planned.filler_texts for t in texts
                ):
                    kind = "filler"
                elif record.subject_is_relative:
                    kind = "family_history"
                    relationship = (
                        record.relationship.display if record.relationship is not None else None
                    )
                elif ".body_weight." in archetype and record.quantities:
                    kind = "weight"
                    magnitude = record.quantities[0].magnitude
                    units = record.quantities[0].units
                elif ".adverse_reaction_risk." in archetype:
                    kind = "allergy"
                elif ".problem_diagnosis." in archetype:
                    kind = "problem"
                elif ".medication_summary." in archetype:
                    kind = "medication_summary"
                elif ".medication_order." in archetype:
                    kind = "medication_order"
                elif ".laboratory_test_result." in archetype and any(
                    GENOMIC_VARIANT_CLUSTER.match(a) for a in record.contained_archetypes
                ):
                    kind = "variant_result"
                else:
                    raise ValueError(f"entry {planned.generator_id}{path} has no known kind")
                facts.append(
                    Fact(
                        planned.generator_id,
                        path,
                        archetype,
                        kind,
                        role,
                        time,
                        text=text,
                        magnitude=magnitude,
                        units=units,
                        relationship=relationship,
                        **_qualified(record),
                    )
                )
        unit = family_members.get(patient.generator_id, patient.generator_id)
        patients.append(PatientFacts(patient.generator_id, unit, tuple(facts)))
    return tuple(patients)


# Templates ---------------------------------------------------------------------


class RoleGrade(BaseModel, frozen=True, extra="forbid"):
    """A role whose facts are relevant, and their grade."""

    role: str
    grade: int = Field(ge=1, le=3)

    @model_validator(mode="after")
    def _known(self) -> RoleGrade:
        if self.role not in ROLES:
            raise ValueError(f"unknown role {self.role!r}")
        return self


class QuestionType(BaseModel, frozen=True, extra="forbid"):
    """One question type: its text and which roles are relevant."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    text: str = Field(min_length=1)
    relevant: tuple[RoleGrade, ...] = Field(min_length=1)

    @property
    def binds_relative(self) -> bool:
        """One question per relative the record has an entry about."""
        return any(r.role == "family_history.relative" for r in self.relevant)

    @property
    def binds_threshold(self) -> bool:
        """The question carries a weight threshold."""
        return any(r.role == "weight.above_threshold" for r in self.relevant)

    @property
    def binds_condition(self) -> bool:
        """One question per condition the record's family history is coded with."""
        return any(r.role == "family_history.condition" for r in self.relevant)

    @model_validator(mode="after")
    def _placeholders(self) -> QuestionType:
        if self.binds_relative != ("{relationship}" in self.text):
            raise ValueError(f"{self.id}: {{relationship}} goes with family_history.relative")
        if self.binds_threshold != ("{threshold}" in self.text):
            raise ValueError(f"{self.id}: {{threshold}} goes with weight.above_threshold")
        if self.binds_condition != ("{condition}" in self.text):
            raise ValueError(f"{self.id}: {{condition}} goes with family_history.condition")
        if sum((self.binds_relative, self.binds_threshold, self.binds_condition)) > 1:
            raise ValueError(f"{self.id}: a question type binds one placeholder at most")
        return self

    def render(
        self,
        relationship: str | None = None,
        threshold: float | None = None,
        condition: str | None = None,
    ) -> str:
        """The question text with its bindings filled in."""
        text = self.text
        if relationship is not None:
            text = text.replace("{relationship}", relationship)
        if condition is not None:
            text = text.replace("{condition}", condition)
        if threshold is not None:
            text = text.replace("{threshold}", f"{threshold:g}")
        return text


class SplitSettings(BaseModel, frozen=True, extra="forbid"):
    """How units are split."""

    development_fraction: float = Field(gt=0.0, lt=1.0)


class Selection(BaseModel, frozen=True, extra="forbid"):
    """How many questions are drawn."""

    evaluation_per_type: int = Field(ge=1)
    development_per_type: int = Field(ge=1)
    rating_subset: int = Field(ge=0)


class QuestionTemplates(BaseModel, frozen=True, extra="forbid"):
    """The contents of ``eval/question_templates.yaml``."""

    version: str
    split: SplitSettings
    selection: Selection
    types: tuple[QuestionType, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> QuestionTemplates:
        ids = [t.id for t in self.types]
        if len(ids) != len(set(ids)):
            raise ValueError("every question type appears once")
        return self


def load_templates(path: Path = DEFAULT_TEMPLATES) -> QuestionTemplates:
    """Read and check the question templates."""
    return QuestionTemplates.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


# Roles -------------------------------------------------------------------------


def _weights(patient: PatientFacts) -> list[Fact]:
    return sorted(
        (f for f in patient.facts if f.kind == "weight" and f.magnitude is not None),
        key=lambda f: (f.time, f.composition_id, f.entry_path),
    )


def _base_roles(patient: PatientFacts) -> dict[str, tuple[Fact, ...]]:
    facts = patient.facts
    weights = _weights(patient)
    return {
        "problem.recent": tuple(
            f for f in facts if f.kind == "problem" and f.composition_role == "recent"
        ),
        "problem.problem_list": tuple(
            f
            for f in facts
            if f.kind == "problem" and f.composition_role == "past" and f.section == _PROBLEM_LIST
        ),
        "problem.past_history": tuple(
            f
            for f in facts
            if f.kind == "problem" and f.composition_role == "past" and f.section == _PAST_HISTORY
        ),
        "allergy": tuple(f for f in facts if f.kind == "allergy"),
        "weight.latest": tuple(weights[-1:]),
        "weight.earlier": tuple(weights[:-1]),
        "weight.recent": tuple(f for f in weights if f.composition_role == "recent"),
        "family_history": tuple(f for f in facts if f.kind == "family_history"),
        "problem.chronic": tuple(f for f in facts if f.kind == "problem" and f.course == _CHRONIC),
        "problem.resolved": tuple(f for f in facts if f.kind == "problem" and f.resolved),
        "medication.summary": tuple(f for f in facts if f.kind == "medication_summary"),
        "medication.order": tuple(f for f in facts if f.kind == "medication_order"),
        "medication.long_term": tuple(
            f for f in facts if f.kind == "medication_order" and f.duration == _INDEFINITE
        ),
        "variant_result": tuple(f for f in facts if f.kind == "variant_result"),
    }


def _threshold(patient: PatientFacts) -> float | None:
    """A threshold strictly between the two lowest distinct weights in kg, if far enough apart."""
    floats = sorted(
        {
            f.magnitude
            for f in _weights(patient)
            if f.units == _WEIGHT_UNITS and f.magnitude is not None
        }
    )
    for low, high in itertools.pairwise(floats):
        if high - low >= _MIN_THRESHOLD_GAP:
            threshold = round((low + high) / 2, 1)
            if low < threshold < high:
                return threshold
    return None


def _relationships(patient: PatientFacts) -> list[str]:
    return sorted({f.relationship for f in patient.facts if f.relationship is not None})


def _condition_label(fact: Fact) -> str:
    """The condition of a family history entry as a question names it.

    The display text of its MONDO code, without the generator's "family
    history" prefix and the code it repeats.
    """
    label = fact.condition or fact.code or ""
    label = label.removeprefix(_FAMILY_HISTORY_PREFIX)
    return label.removesuffix(f" ({fact.code})").strip()


def _conditions(patient: PatientFacts) -> list[tuple[str, str]]:
    """The (code, label) of every condition the patient's family history is coded with."""
    return sorted(
        {
            (f.code, _condition_label(f))
            for f in patient.facts
            if f.kind == "family_history" and f.code is not None
        }
    )


def _bound_roles(
    patient: PatientFacts,
    relationship: str | None,
    threshold: float | None,
    condition: str | None = None,
) -> dict[str, tuple[Fact, ...]]:
    roles = _base_roles(patient)
    if condition is not None:
        roles["family_history.condition"] = tuple(
            f for f in roles["family_history"] if f.code == condition
        )
    if relationship is not None:
        roles["family_history.relative"] = tuple(
            f for f in roles["family_history"] if f.relationship == relationship
        )
    if threshold is not None:
        roles["weight.above_threshold"] = tuple(
            f
            for f in _weights(patient)
            if f.units == _WEIGHT_UNITS and f.magnitude is not None and f.magnitude > threshold
        )
    return roles


def roles_of(
    patient: PatientFacts, question: Question, templates: QuestionTemplates | None = None
) -> dict[str, tuple[Fact, ...]]:
    """Which facts of ``patient`` fill which role for ``question``.

    The question's bindings are read back from it: the threshold from its
    quantity filter, the relative and the condition from its text.
    """
    templates = templates or load_templates()
    qtype = next(t for t in templates.types if t.id == question.question_type)
    threshold: float | None = None
    relationship: str | None = None
    if qtype.binds_threshold:
        quantity = question.filters[0].quantity if question.filters else None
        threshold = quantity.magnitude if quantity is not None else None
    if qtype.binds_relative:
        relationship = next(
            (r for r in _relationships(patient) if qtype.render(relationship=r) == question.text),
            None,
        )
    condition: str | None = None
    if qtype.binds_condition:
        condition = next(
            (
                c
                for c, label in _conditions(patient)
                if qtype.render(condition=label) == question.text
            ),
            None,
        )
    return _bound_roles(patient, relationship, threshold, condition)


# Splits and selection ------------------------------------------------------------


def _key(cohort: CohortRef, purpose: str, name: str) -> str:
    return hashlib.sha256(f"{cohort.recipe}/{cohort.seed}/{purpose}/{name}".encode()).hexdigest()


def assign_splits(cohort: CohortRef, units: Iterable[str], fraction: float) -> dict[str, Split]:
    """Assign each unit to the development or the evaluation split.

    Only the cohort and the unit IDs decide. Units are stratified by the
    prefix of their ID (``family`` or ``patient`` in the cohort plan), so both
    splits get families when there are two or more; within a stratum they are
    ordered by a seeded hash, and the first ``fraction`` (rounded, at least one
    and never all, when the stratum has two or more) go to development.
    """
    strata: dict[str, list[str]] = {}
    for unit in sorted(set(units)):
        strata.setdefault(unit.split("-", 1)[0], []).append(unit)
    splits: dict[str, Split] = {}
    for members in strata.values():
        ordered = sorted(members, key=lambda u: _key(cohort, "split", u))
        count = round(fraction * len(ordered))
        if len(ordered) >= 2:
            count = min(max(count, 1), len(ordered) - 1)
        for n, unit in enumerate(ordered):
            splits[unit] = "development" if n < count else "evaluation"
    return splits


@dataclass(frozen=True)
class _Candidate:
    question_id: str
    qtype: QuestionType
    patient: PatientFacts
    text: str
    filters: tuple[StructuredFilter, ...]
    relevant: dict[tuple[str, str], int]


def _candidates(patient: PatientFacts, qtype: QuestionType) -> list[_Candidate]:
    # (relationship, threshold, (condition code, label), question ID suffix)
    bindings: list[tuple[str | None, float | None, tuple[str, str] | None, str]] = []
    if qtype.binds_relative:
        for n, rel in enumerate(_relationships(patient), start=1):
            bindings.append((rel, None, None, f".r{n}"))
    elif qtype.binds_threshold:
        threshold = _threshold(patient)
        if threshold is not None:
            bindings.append((None, threshold, None, ""))
    elif qtype.binds_condition:
        for n, coded in enumerate(_conditions(patient), start=1):
            bindings.append((None, None, coded, f".c{n}"))
    else:
        bindings.append((None, None, None, ""))
    found: list[_Candidate] = []
    for relationship, threshold, cond, suffix in bindings:
        code, label = cond if cond is not None else (None, None)
        roles = _bound_roles(patient, relationship, threshold, code)
        relevant: dict[tuple[str, str], int] = {}
        for rg in qtype.relevant:
            for fact in roles.get(rg.role, ()):
                key = (fact.composition_id, fact.entry_path)
                relevant[key] = max(relevant.get(key, 0), rg.grade)
        if not relevant:
            continue
        filters: tuple[StructuredFilter, ...] = ()
        if threshold is not None:
            archetype = _weights(patient)[0].archetype_id
            filters = (
                StructuredFilter(
                    archetype_node_id=archetype,
                    quantity=QuantityPredicate(
                        name="Weight", operator=">", magnitude=threshold, units=_WEIGHT_UNITS
                    ),
                ),
            )
        found.append(
            _Candidate(
                question_id=f"{qtype.id}.{patient.patient_id}{suffix}",
                qtype=qtype,
                patient=patient,
                text=qtype.render(relationship=relationship, threshold=threshold, condition=label),
                filters=filters,
                relevant=relevant,
            )
        )
    return found


@dataclass(frozen=True)
class SplitFiles:
    """The question set and the ground truth of one split."""

    questions: QuestionSet
    truth: GroundTruth

    @property
    def split(self) -> Split:
        """The split of the question set."""
        return self.questions.split


@dataclass(frozen=True)
class GeneratedQuestions:
    """Both splits."""

    development: SplitFiles
    evaluation: SplitFiles

    def counts(self) -> dict[str, dict[str, int]]:
        """Questions per split and type, and the size of the rating subset."""
        out: dict[str, dict[str, int]] = {}
        for files in (self.development, self.evaluation):
            row: dict[str, int] = {}
            for q in files.questions.questions:
                row[q.question_type] = row.get(q.question_type, 0) + 1
            row["total"] = len(files.questions.questions)
            row["for_rating"] = sum(q.for_rating for q in files.questions.questions)
            out[files.questions.split] = dict(sorted(row.items()))
        return out


def _files(
    split: Split,
    cohort: CohortRef,
    as_of: datetime,
    chosen: Sequence[_Candidate],
    rated: set[str],
) -> SplitFiles:
    ordered = sorted(chosen, key=lambda c: c.question_id)
    questions = QuestionSet.build(
        split,
        cohort,
        (
            Question(
                question_id=c.question_id,
                question_type=c.qtype.id,
                patient_generator_id=c.patient.patient_id,
                text=c.text,
                as_of=as_of,
                filters=c.filters,
                for_rating=c.question_id in rated,
            )
            for c in ordered
        ),
    )
    judgements = sorted(
        (
            Judgement(question_id=c.question_id, generator_id=gid, entry_path=path, grade=grade)
            for c in ordered
            for (gid, path), grade in c.relevant.items()
        ),
        key=lambda j: (j.question_id, j.generator_id, j.entry_path),
    )
    return SplitFiles(questions, GroundTruth.build(cohort, questions.content_sha256, judgements))


def generate(
    cohort: CohortRef,
    as_of: datetime,
    patients: Sequence[PatientFacts],
    templates: QuestionTemplates,
) -> GeneratedQuestions:
    """Generate both splits' questions and ground truth from generator facts.

    Args:
        cohort: the cohort the facts are of.
        as_of: the reference instant of every question (the cohort's).
        patients: the generator facts of every patient.
        templates: the question templates.

    Raises:
        ValueError: a patient ID repeats, or the evaluation split has fewer
            questions than the rating subset needs.
    """
    ids = [p.patient_id for p in patients]
    if len(ids) != len(set(ids)):
        raise ValueError("every patient appears once")
    as_of = ensure_aware(as_of)
    splits = assign_splits(cohort, (p.unit for p in patients), templates.split.development_fraction)
    caps: dict[Split, int] = {
        "development": templates.selection.development_per_type,
        "evaluation": templates.selection.evaluation_per_type,
    }
    chosen: dict[Split, list[_Candidate]] = {"development": [], "evaluation": []}
    by_type: dict[str, list[_Candidate]] = {}
    for qtype in templates.types:
        pools: dict[Split, list[_Candidate]] = {"development": [], "evaluation": []}
        for patient in patients:
            pools[splits[patient.unit]].extend(_candidates(patient, qtype))
        for split, pool in pools.items():
            pool.sort(key=lambda c: _key(cohort, "select", c.question_id))
            chosen[split].extend(pool[: caps[split]])
            if split == "evaluation":
                by_type[qtype.id] = pool[: caps[split]]
    wanted = templates.selection.rating_subset
    if len(chosen["evaluation"]) < wanted:
        raise ValueError(
            f"{len(chosen['evaluation'])} evaluation questions, fewer than the"
            f" {wanted} of the rating subset"
        )
    rated: set[str] = set()
    depth = 0
    while len(rated) < wanted:
        for qtype in templates.types:
            pool = by_type[qtype.id]
            if depth < len(pool) and len(rated) < wanted:
                rated.add(pool[depth].question_id)
        depth += 1
    development = _files("development", cohort, as_of, chosen["development"], set())
    evaluation = _files("evaluation", cohort, as_of, chosen["evaluation"], rated)
    check_disjoint_splits(development.questions, evaluation.questions)
    return GeneratedQuestions(development=development, evaluation=evaluation)


async def generate_for_cohort(
    client: OpenEhrClient,
    manifest: CohortManifest,
    recipe: Recipe,
    *,
    templates: QuestionTemplates | None = None,
    template_directory: Path | None = None,
) -> GeneratedQuestions:
    """Generate the questions of a built cohort.

    Rebuilds the cohort plan of ``recipe`` on the template its generator
    uses (the IPS draft template, or the project template for
    ``project-builder``; the web template comes from the CDR), reads the
    facts from it and the manifest of its build, and refuses any judgement
    that names a filler entry.

    Args:
        client: an open ``OpenEhrClient`` of the CDR the cohort was built in.
        manifest: the ``CohortManifest`` that ``build_cohort`` returned.
        recipe: the cohort's ``Recipe``.
        templates: the question templates; default the committed ones.
        template_directory: where the operational templates are; default the
            cohort builder's.
    """
    if manifest.recipe_sha256 != recipe.source_sha256:
        raise ValueError("the manifest was built from another recipe")
    await upload_templates(client, find_templates(template_directory or DEFAULT_TEMPLATE_DIRECTORY))
    design = design_cohort(recipe)
    if recipe.generator == "project-builder":
        project = WebTemplate.from_json(await client.get_web_template(PROJECT_TEMPLATE_ID))
        plan, _ = plan_project_cohort(design, project)
    else:
        ips = WebTemplate.from_json(await client.get_web_template(IPS_TEMPLATE_ID))
        plan, _ = plan_cohort(design, ips)
    members = {m: f.family_id for f in manifest.families for m in f.member_ids}
    patients = facts_from_plan(plan, manifest.load, members, manifest.reference_instant)
    generated = generate(
        manifest.load.cohort, manifest.reference_instant, patients, templates or load_templates()
    )
    check_no_filler(generated, manifest.load)
    return generated


def check_no_filler(generated: GeneratedQuestions, load: LoadManifest) -> None:
    """Refuse ground truth that judges a filler entry of the manifest.

    Raises:
        ValueError: a judgement names a filler entry.
    """
    filler = {(str(r.versioned_object_id), r.entry_path) for r in load.filler_entries}
    for files in (generated.development, generated.evaluation):
        for j in files.truth.judgements:
            uid = load.compositions[j.generator_id].composition_uid
            if (uid.split("::", 1)[0], j.entry_path) in filler:
                raise ValueError(f"{j.question_id} judges a filler entry")


def write_question_files(root: Path, generated: GeneratedQuestions) -> list[Path]:
    """Write ``questions/<split>.json`` and ``ground_truth/<split>.json`` under ``root``."""
    written: list[Path] = []
    for files in (generated.development, generated.evaluation):
        split = files.questions.split
        for folder, model in (("questions", files.questions), ("ground_truth", files.truth)):
            path = root / folder / f"{split}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(model.model_dump_json(indent=2) + "\n", encoding="utf-8")
            written.append(path)
    return written
