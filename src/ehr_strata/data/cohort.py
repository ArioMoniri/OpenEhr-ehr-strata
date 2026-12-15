"""Cohort recipes: build a reproducible synthetic cohort (issues 14 and 127).

**Recipe.** A YAML file under ``cohorts/`` (``ci50.yaml``, ``eval500.yaml``)
fixes the recipe name, the seed, the size, the reference instant, the
territory, the Synthea version and how many families the hereditary
generator makes. Only recipes are committed; what a build writes goes to
``cohorts/out/<recipe>/``, which git ignores.

**Design.** :func:`design_cohort` turns a recipe into a :class:`CohortDesign`:
the families and the IDs of every patient, a pure function of the recipe.
Each family (``ehr_strata.data.families``) is a trio or larger: two parents
and one to three children, at one locus of the variant catalogue. Families
whose proband would get no family history entry (no affected relative) are
skipped, so every family counts as a proband with family, variant and trio
entries. The remaining patients are unrelated.

**Plan.** :func:`plan_cohort` turns the design into the loader's
:class:`~ehr_strata.data.loader.CohortPlan`, with the "International Patient
Summary" builder (ADR-0024), the only committable template. Every patient,
family member or not, gets two compositions, each in its own episode:

- a past one, 90 to 720 days before the reference instant, with a problem in
  "Problem List" and one in "Past History of Illnesses" and a body weight
  (all Tier 0 past: the template carries no course label, so a problem such
  as asthma does not reach Tier 1), and for most patients an allergy (Tier 0
  past and Tier 1, the only way into Tier 1 with this template);
- a recent one, within the 14-day episode window, with a current problem and
  a body weight (Tier 0 current).

The proband also gets the family history compositions of
``ehr_strata.data.families``: one problem about each affected relative
(Tier 2, rule T2-RELATIVE-SUBJECT), filed in the past episode so that no
episode name tells a hereditary composition apart. Families go through the
plan, not through ``load_family``, so relatives get the loader's
deterministic EHR IDs (issue 127, ADR-0025). The template holds no family
history or genomic variant archetype, so the variant is in the manifest's
ground truth only.

The template's mandatory sections are filled where nothing else goes there,
with the medication absence statement and the ``NO_ALLERGY`` entry; the
loader lists them as filler entries.

**Project template (issue 125).** A recipe with ``generator:
project-builder`` (``ci50-v2.yaml``, ``eval500-v2.yaml``) builds every
patient on the project template ``ehr_strata.project_summary.v0``
(ADR-0026) instead, through :func:`project_contents`, with real entries only
and no filler (the template makes no entry mandatory):

- every patient: a chronic history (a Chronic, Ongoing problem, most often an
  allergy, a medication summary and a body weight; Tier 1 and Tier 0 past),
  with an indefinite order of the same medication, dated with the history so
  never before the problem's onset, and a past episode (a resolved problem;
  Tier 0 past) and a recent episode (an acute problem and a body
  weight; Tier 0 current);
- every member who carries the family's variant: a variant result in their
  own EHR with the catalogue name verbatim at at0101, and, when affected, a
  problem coded with the catalogue's MONDO condition
  (``ehr_strata.data.families.project``; Tier 2 and Tier 1);
- the proband: one ``EVALUATION.family_history`` composition per affected
  relative, about that relative (Tier 2).

The first recipes (``ci50.yaml``, ``eval500.yaml``) are unchanged.

**Synthea.** The Synthea runner (issue 10) does not exist yet, so a recipe
records the generator actually used, ``generator: ips-builder`` with
``synthea_patients: 0``, and leaves ``synthea_version`` unset (``null``)
until it does.

**Drift.** The loader keeps a composition it finds under its ID and does not
compare content. :func:`build_cohort` therefore first compares every planned
composition already in the CDR with the plan and raises
:class:`ContentDriftError` if one differs, so a recipe changed without a new
name or seed is refused instead of leaving stale content.

**Manifest.** :func:`build_cohort` uploads the templates, loads the plan and
returns a :class:`CohortManifest`: the loader's manifest, the families with
their ground truth, and the relative links rebuilt from the loaded
compositions. Building twice gives an equal manifest.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, field_validator, model_validator

from ehr_strata.canonical import flatten
from ehr_strata.contracts.eval import CohortRef
from ehr_strata.contracts.links import EntryRef, RelativeLink
from ehr_strata.contracts.records import CanonicalRecord
from ehr_strata.data.builders import (
    IPS_TEMPLATE_ID,
    PROJECT_TEMPLATE_ID,
    AdverseReaction,
    Allergy,
    BodyWeight,
    MedicationOrder,
    MedicationStatement,
    Problem,
    QualifiedProblem,
    WebTemplate,
    build_international_patient_summary,
    build_project_summary,
)
from ehr_strata.data.builders.terminology import OPENEHR, RELATIONSHIPS
from ehr_strata.data.families import Family, Locus, eligible_loci, generate_family
from ehr_strata.data.families.load import NO_ALLERGY, SECTIONS, family_history_problem
from ehr_strata.data.families.project import (
    condition_problem,
    family_history_entry,
    variant_result,
)
from ehr_strata.data.loader import (
    ID_PATTERN,
    CohortPlan,
    LoadManifest,
    PlannedComposition,
    PlannedPatient,
    composition_object_id,
    ehr_id_of,
    ips_filler_texts,
    load_cohort,
)
from ehr_strata.data.templates import DEFAULT_TEMPLATE_DIRECTORY, find_templates, upload_templates
from ehr_strata.data.variants import load_catalogue, load_conditions
from ehr_strata.openehr import OpenEhrClient
from ehr_strata.openehr.errors import NotFoundError
from ehr_strata.tiers import RuleSet, assign

__all__ = [
    "DEFAULT_OUTPUT_ROOT",
    "MEDICATIONS",
    "CohortDesign",
    "CohortManifest",
    "ContentDriftError",
    "FamilyPlan",
    "FamilyRecord",
    "FamilySettings",
    "ProjectComposition",
    "Recipe",
    "TierCounts",
    "build_cohort",
    "check_drift",
    "design_cohort",
    "family_plan",
    "load_recipe",
    "normal_text",
    "output_path",
    "patient_rng",
    "plan_cohort",
    "plan_project_cohort",
    "project_contents",
    "project_family",
    "relative_links",
    "tier_counts",
    "write_cohort_manifest",
]

DEFAULT_OUTPUT_ROOT = Path("cohorts/out")
"""Where built cohorts go, relative to the repository root; git ignores it."""

PAST_EPISODE = "episode-1"
RECENT_EPISODE = "episode-2"

# Free texts of the builder's entries; all marked synthetic, none coded.
_CHRONIC = (
    "SYNTHETIC asthma",
    "SYNTHETIC essential hypertension",
    "SYNTHETIC type 2 diabetes mellitus",
    "SYNTHETIC osteoarthritis of knee",
    "SYNTHETIC hypothyroidism",
    "SYNTHETIC migraine",
)
_PAST = (
    "SYNTHETIC appendicectomy",
    "SYNTHETIC fractured radius",
    "SYNTHETIC tonsillitis",
    "SYNTHETIC kidney stone",
)
_ACUTE = (
    "SYNTHETIC community-acquired pneumonia",
    "SYNTHETIC urinary tract infection",
    "SYNTHETIC cellulitis of leg",
    "SYNTHETIC acute bronchitis",
    "SYNTHETIC gastroenteritis",
)
_ALLERGIES = (
    "SYNTHETIC penicillin",
    "SYNTHETIC peanut",
    "SYNTHETIC latex",
    "SYNTHETIC shellfish",
    "SYNTHETIC sulfonamide",
)
# Project template (issue 125): the medication of each chronic problem, as a
# summary and as an order; free texts, all marked synthetic, none coded.
MEDICATIONS: Mapping[str, str] = {
    "SYNTHETIC asthma": "SYNTHETIC salbutamol inhaler",
    "SYNTHETIC essential hypertension": "SYNTHETIC amlodipine",
    "SYNTHETIC type 2 diabetes mellitus": "SYNTHETIC metformin",
    "SYNTHETIC osteoarthritis of knee": "SYNTHETIC paracetamol",
    "SYNTHETIC hypothyroidism": "SYNTHETIC levothyroxine",
    "SYNTHETIC migraine": "SYNTHETIC sumatriptan",
}
_CRITICALITIES = ("Low", "High")
_ALLERGY_RATE = 0.6
_MAX_ATTEMPTS_PER_FAMILY = 50


class FamilySettings(BaseModel, frozen=True, extra="forbid"):
    """How many families the hereditary generator makes, and their shape."""

    count: int = Field(ge=0)
    children_min: int = Field(ge=1)
    children_max: int = Field(ge=1)
    de_novo_rate: float = Field(ge=0.0, le=1.0)
    disclosure_rate: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _children(self) -> FamilySettings:
        if self.children_max < self.children_min:
            raise ValueError("children_max is below children_min")
        return self


class Recipe(BaseModel, frozen=True, extra="forbid"):
    """A cohort recipe: everything a build depends on, and nothing generated."""

    recipe: str
    seed: int = Field(ge=0)
    size: int = Field(ge=1)
    reference_instant: datetime
    """The fixed ``as_of`` of the cohort (SPEC section 7)."""
    territory: str = Field(pattern=r"^[A-Z]{2}$")
    generator: Literal["ips-builder", "project-builder"]
    """What makes the patients: the IPS draft builder (ADR-0024) or the
    project template builder (ADR-0026, issue 125); no Synthea until issue 10."""
    synthea_version: str | None
    """The Synthea version once the runner (issue 10) exists; ``None`` until then."""
    synthea_patients: Literal[0]
    """Patients from Synthea: none until issue 10."""
    families: FamilySettings
    source_sha256: str = ""
    """SHA-256 of the recipe file's text; set by :meth:`from_yaml`."""

    @field_validator("recipe")
    @classmethod
    def _name(cls, value: str) -> str:
        if not ID_PATTERN.match(value):
            raise ValueError(f"{value!r} is not a valid recipe name")
        return value

    @field_validator("reference_instant")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("reference_instant needs a UTC offset")
        return value

    @classmethod
    def from_yaml(cls, text: str) -> Recipe:
        """Parse a recipe from YAML text.

        Raises:
            ValueError: the text is not a mapping, or a field is missing or wrong.
        """
        document = yaml.safe_load(text)
        if not isinstance(document, dict):
            raise ValueError("a recipe is a YAML mapping")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return cls.model_validate({**document, "source_sha256": digest})

    @property
    def cohort(self) -> CohortRef:
        """The cohort reference the loader and evaluation use."""
        return CohortRef(recipe=self.recipe, seed=self.seed, size=self.size)


def load_recipe(path: Path) -> Recipe:
    """Read the recipe at ``path``."""
    return Recipe.from_yaml(path.read_text(encoding="utf-8"))


def output_path(recipe: Recipe, root: Path = DEFAULT_OUTPUT_ROOT) -> Path:
    """Where the manifest of ``recipe`` is written by default."""
    return root / recipe.recipe / "manifest.json"


def _affected_relatives(family: Family) -> tuple[str, ...]:
    return tuple(
        member.member_id
        for member in family.members
        if member.member_id != family.proband_id and family.is_affected(member.member_id)
    )


@dataclass(frozen=True)
class CohortDesign:
    """Families and patient IDs of a cohort: a pure function of the recipe."""

    recipe: Recipe
    families: tuple[Family, ...]
    patient_ids: tuple[str, ...]
    """Family members first, family by family, then the unrelated patients."""

    @property
    def cohort(self) -> CohortRef:
        """The cohort reference."""
        return self.recipe.cohort

    @staticmethod
    def affected_relatives(family: Family) -> tuple[str, ...]:
        """The relatives the proband gets a family history entry about."""
        return _affected_relatives(family)

    def summary(self) -> dict[str, int]:
        """Counts of the design."""
        members = sum(len(f.members) for f in self.families)
        return {
            "patients": len(self.patient_ids),
            "families": len(self.families),
            "family_members": members,
            "unrelated_patients": len(self.patient_ids) - members,
            "probands_with_family_variant_trio": sum(
                1 for f in self.families if _is_trio(f) and _affected_relatives(f)
            ),
            "family_history_entries": sum(len(_affected_relatives(f)) for f in self.families),
        }


def _is_trio(family: Family) -> bool:
    roles = [m.role for m in family.members]
    return "mother" in roles and "father" in roles and "child" in roles


def design_cohort(recipe: Recipe, loci: Sequence[Locus] | None = None) -> CohortDesign:
    """Design the cohort of ``recipe``: its families and patient IDs.

    Args:
        recipe: the recipe.
        loci: the loci to draw from; default every eligible locus of the
            committed variant catalogue.

    Raises:
        ValueError: the families do not fit in the cohort's size, or the
            generator gives too few families with a family history entry.
    """
    if loci is None:
        loci = eligible_loci(load_catalogue(), load_conditions())
    settings = recipe.families
    rng = random.Random(recipe.seed)
    families: list[Family] = []
    seeds: set[int] = set()
    attempts = 0
    while len(families) < settings.count:
        attempts += 1
        if attempts > settings.count * _MAX_ATTEMPTS_PER_FAMILY:
            raise ValueError("too few families with an affected relative")
        seed = rng.randrange(2**31)
        n_children = rng.randint(settings.children_min, settings.children_max)
        if seed in seeds:
            continue
        family = generate_family(
            seed,
            loci,
            n_children=n_children,
            de_novo_rate=settings.de_novo_rate,
            disclosure_rate=settings.disclosure_rate,
        )
        if _affected_relatives(family):
            seeds.add(seed)
            families.append(family)
    members = [m.member_id for f in families for m in f.members]
    if len(members) > recipe.size:
        raise ValueError(f"{len(members)} family members do not fit in {recipe.size} patients")
    unrelated = [f"patient-{n:04d}" for n in range(1, recipe.size - len(members) + 1)]
    return CohortDesign(recipe=recipe, families=tuple(families), patient_ids=(*members, *unrelated))


def patient_rng(recipe: Recipe, patient_id: str) -> random.Random:
    """The random source of one patient's content, seeded from the recipe and the patient."""
    return random.Random(f"{recipe.recipe}/{recipe.seed}/{patient_id}")


def _patient_compositions(
    recipe: Recipe, template: WebTemplate, patient_id: str, filler: frozenset[str]
) -> list[PlannedComposition]:
    """The past and the recent composition every patient gets."""
    rng = patient_rng(recipe, patient_id)
    ref = recipe.reference_instant
    past = ref - timedelta(days=rng.randint(90, 720))
    recent = ref - timedelta(days=rng.randint(1, 10), hours=rng.randint(0, 12))
    weight = round(rng.uniform(45.0, 110.0), 1)
    allergy = rng.choice(_ALLERGIES) if rng.random() < _ALLERGY_RATE else NO_ALLERGY
    past_body = build_international_patient_summary(
        template,
        start_time=past,
        problems=[
            Problem(rng.choice(_CHRONIC), onset=past - timedelta(days=rng.randint(30, 3000))),
            Problem(
                rng.choice(_PAST),
                onset=past - timedelta(days=rng.randint(400, 9000)),
                section="past_history_of_illnesses",
            ),
        ],
        allergies=[Allergy(allergy)],
        body_weight=BodyWeight(weight, "kg", past),
        territory=recipe.territory,
    )
    recent_body = build_international_patient_summary(
        template,
        start_time=recent,
        problems=[Problem(rng.choice(_ACUTE), onset=recent - timedelta(days=rng.randint(0, 3)))],
        allergies=[Allergy(NO_ALLERGY)],
        body_weight=BodyWeight(round(weight + rng.uniform(-3.0, 1.0), 1), "kg", recent),
        territory=recipe.territory,
    )
    return [
        PlannedComposition(f"{patient_id}-past", past_body, PAST_EPISODE, filler),
        PlannedComposition(f"{patient_id}-recent", recent_body, RECENT_EPISODE, filler),
    ]


def _groups(family: Family, relatives: Sequence[str]) -> list[list[str]]:
    """Relatives in order, at most one per section and one per relationship code."""
    groups: list[list[str]] = []
    for member_id in relatives:
        code = family.relationship_to_proband(member_id)
        for group in groups:
            if len(group) < len(SECTIONS) and all(
                family.relationship_to_proband(other) != code for other in group
            ):
                group.append(member_id)
                break
        else:
            groups.append([member_id])
    return groups


@dataclass(frozen=True)
class FamilyPlan:
    """A family as loader input (issue 127)."""

    patients: tuple[PlannedPatient, ...]
    """One per member, in the family's order; the proband's holds the history."""
    history: Mapping[str, tuple[str, ...]]
    """Family history composition generator ID to the relatives it is about."""


def family_plan(recipe: Recipe, template: WebTemplate, family: Family) -> FamilyPlan:
    """Turn ``family`` into planned patients for :func:`load_cohort`.

    Every member is a patient with the generator ID of its member ID, so the
    loader gives it a deterministic EHR ID. The proband's family history
    compositions are filed in the past episode, 60 days before the reference
    instant.
    """
    filler = ips_filler_texts(template)
    start = recipe.reference_instant - timedelta(days=60)
    history: dict[str, tuple[str, ...]] = {}
    history_compositions: list[PlannedComposition] = []
    for number, group in enumerate(_groups(family, _affected_relatives(family)), start=1):
        generator_id = f"{family.proband_id}-family-history-{number}"
        body = build_international_patient_summary(
            template,
            start_time=start,
            problems=[
                family_history_problem(family, member_id, section)
                for member_id, section in zip(group, SECTIONS, strict=False)
            ],
            allergies=[Allergy(NO_ALLERGY)],
            territory=recipe.territory,
        )
        history_compositions.append(PlannedComposition(generator_id, body, PAST_EPISODE, filler))
        history[generator_id] = tuple(group)
    patients = []
    for member in family.members:
        compositions = _patient_compositions(recipe, template, member.member_id, filler)
        if member.member_id == family.proband_id:
            compositions = [compositions[0], *history_compositions, compositions[1]]
        patients.append(PlannedPatient(member.member_id, tuple(compositions)))
    return FamilyPlan(patients=tuple(patients), history=history)


def plan_cohort(
    design: CohortDesign, template: WebTemplate
) -> tuple[CohortPlan, dict[str, FamilyPlan]]:
    """Return the loader plan of ``design`` and each family's plan by family ID."""
    recipe = design.recipe
    filler = ips_filler_texts(template)
    family_plans = {f.family_id: family_plan(recipe, template, f) for f in design.families}
    in_families = {p.generator_id for fp in family_plans.values() for p in fp.patients}
    patients = [p for fp in family_plans.values() for p in fp.patients]
    for patient_id in design.patient_ids:
        if patient_id not in in_families:
            compositions = _patient_compositions(recipe, template, patient_id, filler)
            patients.append(PlannedPatient(patient_id, tuple(compositions)))
    return CohortPlan(cohort=design.cohort, patients=tuple(patients)), family_plans


@dataclass(frozen=True)
class ProjectComposition:
    """One composition of a patient on the project template, before it is built (issue 125).

    ``entries`` holds the keyword arguments of
    :func:`~ehr_strata.data.builders.build_project_summary` that name entries
    (``problem``, ``variant_result``, ...), each a builder value.
    """

    generator_id: str
    episode: str
    start_time: datetime
    entries: Mapping[str, Any]


def _project_patient(recipe: Recipe, patient_id: str) -> list[ProjectComposition]:
    """The chronic history, past episode and recent episode every patient gets."""
    rng = patient_rng(recipe, patient_id)
    ref = recipe.reference_instant
    chronic_at = ref - timedelta(days=rng.randint(90, 720))
    past_at = ref - timedelta(days=rng.randint(400, 2000))
    recent = ref - timedelta(days=rng.randint(1, 10), hours=rng.randint(0, 12))
    weight = round(rng.uniform(45.0, 110.0), 1)
    chronic = rng.choice(_CHRONIC)
    medication = MEDICATIONS[chronic]
    history: dict[str, Any] = {
        "problem": QualifiedProblem(
            chronic,
            onset=chronic_at - timedelta(days=rng.randint(30, 3000)),
            active="Active",
            course_label="Chronic",
            episodicity="Ongoing",
        ),
        "medication_statement": MedicationStatement(medication),
        # Dated with the chronic history, after the onset of what it treats.
        "medication_order": MedicationOrder(medication, direction_duration="Indefinite"),
        "body_weight": BodyWeight(weight, "kg", chronic_at),
    }
    if rng.random() < _ALLERGY_RATE:
        history["adverse_reaction"] = AdverseReaction(
            rng.choice(_ALLERGIES), criticality=rng.choice(_CRITICALITIES)
        )
    onset = past_at - timedelta(days=rng.randint(1, 20))
    past = {
        "problem": QualifiedProblem(
            rng.choice(_PAST),
            onset=onset,
            resolution=past_at + timedelta(days=rng.randint(7, 60)),
            active="Inactive",
            course_label="Acute",
        ),
    }
    current = {
        "problem": QualifiedProblem(
            rng.choice(_ACUTE),
            onset=recent - timedelta(days=rng.randint(0, 3)),
            active="Active",
            course_label="Acute",
            episodicity="New",
        ),
        "body_weight": BodyWeight(round(weight + rng.uniform(-3.0, 1.0), 1), "kg", recent),
    }
    return [
        ProjectComposition(f"{patient_id}-chronic", PAST_EPISODE, chronic_at, history),
        ProjectComposition(f"{patient_id}-past", PAST_EPISODE, past_at, past),
        ProjectComposition(f"{patient_id}-recent", RECENT_EPISODE, recent, current),
    ]


def project_family(
    recipe: Recipe, family: Family
) -> tuple[dict[str, list[ProjectComposition]], dict[str, tuple[str, ...]]]:
    """The family's members' compositions, and the proband's history compositions.

    The second value maps each family history composition's generator ID to
    the one relative it is about. The proband's history compositions are
    filed in the past episode, 60 days before the reference instant.
    """
    ref = recipe.reference_instant
    contents: dict[str, list[ProjectComposition]] = {}
    for member in family.members:
        compositions = _project_patient(recipe, member.member_id)
        rng = random.Random(f"{recipe.recipe}/{recipe.seed}/{member.member_id}/genomic")
        tested = ref - timedelta(days=rng.randint(30, 365))
        genomic: dict[str, Any] = {}
        result = variant_result(family, member.member_id, tested)
        if result is not None:
            genomic["variant_result"] = result
        problem = condition_problem(
            family, member.member_id, tested - timedelta(days=rng.randint(30, 3000))
        )
        if problem is not None:
            genomic["problem"] = problem
        if genomic:
            compositions.append(
                ProjectComposition(f"{member.member_id}-genomic", PAST_EPISODE, tested, genomic)
            )
        contents[member.member_id] = compositions
    history: dict[str, tuple[str, ...]] = {}
    start = ref - timedelta(days=60)
    for number, relative in enumerate(_affected_relatives(family), start=1):
        generator_id = f"{family.proband_id}-family-history-{number}"
        contents[family.proband_id].append(
            ProjectComposition(
                generator_id,
                PAST_EPISODE,
                start,
                {"family_history": family_history_entry(family, relative)},
            )
        )
        history[generator_id] = (relative,)
    return contents, history


def project_contents(design: CohortDesign) -> dict[str, tuple[ProjectComposition, ...]]:
    """Every patient's compositions on the project template, by patient ID (issue 125).

    A pure function of the design: no template and no CDR. Every entry is
    real content; nothing fills a mandatory section.
    """
    contents: dict[str, tuple[ProjectComposition, ...]] = {}
    for family in design.families:
        members, _ = project_family(design.recipe, family)
        contents.update({pid: tuple(c) for pid, c in members.items()})
    for patient_id in design.patient_ids:
        if patient_id not in contents:
            contents[patient_id] = tuple(_project_patient(design.recipe, patient_id))
    return contents


def _built(recipe: Recipe, template: WebTemplate, item: ProjectComposition) -> PlannedComposition:
    body = build_project_summary(
        template, start_time=item.start_time, territory=recipe.territory, **item.entries
    )
    return PlannedComposition(item.generator_id, body, item.episode)


def plan_project_cohort(
    design: CohortDesign, template: WebTemplate
) -> tuple[CohortPlan, dict[str, FamilyPlan]]:
    """The loader plan of ``design`` on the project template, and each family's plan."""
    recipe = design.recipe
    contents = project_contents(design)
    family_plans: dict[str, FamilyPlan] = {}
    for family in design.families:
        _, history = project_family(recipe, family)
        family_plans[family.family_id] = FamilyPlan(
            patients=tuple(
                PlannedPatient(
                    m.member_id,
                    tuple(_built(recipe, template, c) for c in contents[m.member_id]),
                )
                for m in family.members
            ),
            history=history,
        )
    in_families = {p.generator_id: p for fp in family_plans.values() for p in fp.patients}
    patients = [
        in_families.get(pid)
        or PlannedPatient(pid, tuple(_built(recipe, template, c) for c in contents[pid]))
        for pid in design.patient_ids
    ]
    return CohortPlan(cohort=design.cohort, patients=tuple(patients)), family_plans


class FamilyRecord(BaseModel, frozen=True, extra="forbid"):
    """One family of the cohort, as the manifest records it."""

    family_id: str
    proband_id: str
    member_ids: tuple[str, ...]
    trio: bool
    """Both parents and the proband are patients of the cohort."""
    variation_id: int
    gene_symbol: str
    variant_name: str
    condition: str
    history_compositions: tuple[str, ...]
    """Generator IDs of the proband's family history compositions."""
    ground_truth: dict[str, Any]
    """Who carries what (``Family.ground_truth``); the variant is here only."""


class CohortManifest(BaseModel, frozen=True, extra="forbid"):
    """What a cohort build wrote (format version 1)."""

    format_version: Literal["1"] = "1"
    recipe_sha256: str
    generator: str
    synthea_version: str | None
    synthea_patients: int
    reference_instant: datetime
    load: LoadManifest
    families: tuple[FamilyRecord, ...]
    links: tuple[RelativeLink, ...]

    def summary(self) -> dict[str, int]:
        """Counts asserted by the acceptance tests and printed by the CLI."""
        return {
            "patients": len(self.load.patients),
            "compositions": len(self.load.compositions),
            "families": len(self.families),
            "probands_with_family_variant_trio": sum(
                1 for f in self.families if f.trio and f.variation_id and f.history_compositions
            ),
            "relative_links": len(self.links),
            "filler_entries": len(self.load.filler_entries),
        }


async def relative_links(
    client: OpenEhrClient, family: Family, plan: FamilyPlan, manifest: LoadManifest
) -> tuple[RelativeLink, ...]:
    """Rebuild the relative links of ``family`` from the loaded compositions.

    Each family history composition is read back and flattened; its entry
    about a relative is told apart from the other by relationship code.

    Raises:
        RuntimeError: a composition does not hold exactly one entry about a relative.
    """
    proband_ehr = manifest.patients[family.proband_id]
    links = []
    for generator_id, relatives in plan.history.items():
        uid = manifest.compositions[generator_id].composition_uid
        version = await client.get_version(proband_ehr, uid)
        if version.data is None:
            raise RuntimeError(f"composition {uid} has no data")
        result = flatten(version.data, ehr_id=proband_ehr, time_committed=version.time_committed)
        by_code: dict[str, set[EntryRef]] = {}
        for record in result.records:
            if record.subject_is_relative and record.relationship is not None:
                by_code.setdefault(record.relationship.code, set()).add(EntryRef.of_record(record))
        for member_id in relatives:
            code = RELATIONSHIPS[family.relationship_to_proband(member_id)]
            entries = by_code.get(code, set())
            if len(entries) != 1:
                raise RuntimeError(f"expected one entry about {member_id}, found {len(entries)}")
            links.append(
                RelativeLink(
                    link_id=f"{family.family_id}:{member_id}",
                    proband_ehr_id=proband_ehr,
                    relative_ehr_id=manifest.patients[member_id],
                    proband_entries=frozenset(entries),
                    relationship_terminology=OPENEHR,
                    relationship_code=code,
                    disclosure_allowed=family.disclosure_allowed[member_id],
                )
            )
    return tuple(links)


async def build_cohort(
    client: OpenEhrClient,
    recipe: Recipe,
    *,
    template_directory: Path = DEFAULT_TEMPLATE_DIRECTORY,
) -> CohortManifest:
    """Upload the templates, load the cohort of ``recipe`` and return its manifest.

    Idempotent: building again writes nothing new and returns an equal manifest.

    Raises:
        ContentDriftError: compositions already in the CDR under the plan's
            IDs hold other content (the recipe changed but kept its name and
            seed); nothing is written.
    """
    await upload_templates(client, find_templates(template_directory))
    design = design_cohort(recipe)
    if recipe.generator == "project-builder":
        template = WebTemplate.from_json(await client.get_web_template(PROJECT_TEMPLATE_ID))
        plan, family_plans = plan_project_cohort(design, template)
    else:
        template = WebTemplate.from_json(await client.get_web_template(IPS_TEMPLATE_ID))
        plan, family_plans = plan_cohort(design, template)
    await check_drift(client, plan)
    load = await load_cohort(client, plan)
    links: list[RelativeLink] = []
    records = []
    for family in design.families:
        fplan = family_plans[family.family_id]
        links.extend(await relative_links(client, family, fplan, load))
        members = tuple(m.member_id for m in family.members)
        records.append(
            FamilyRecord(
                family_id=family.family_id,
                proband_id=family.proband_id,
                member_ids=members,
                trio=_is_trio(family) and all(m in load.patients for m in members),
                variation_id=family.locus.variant.variation_id,
                gene_symbol=family.locus.variant.gene_symbol,
                variant_name=family.locus.variant.name,
                condition=family.locus.condition.disease_curie,
                history_compositions=tuple(fplan.history),
                ground_truth=family.ground_truth(),
            )
        )
    return CohortManifest(
        recipe_sha256=recipe.source_sha256,
        generator=recipe.generator,
        synthea_version=recipe.synthea_version,
        synthea_patients=recipe.synthea_patients,
        reference_instant=recipe.reference_instant,
        load=load,
        families=tuple(records),
        links=tuple(links),
    )


def write_cohort_manifest(path: Path, manifest: CohortManifest) -> None:
    """Write ``manifest`` to ``path`` as JSON, creating its directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class TierCounts:
    """Records of a cohort per tier, and Tier 0 records per band."""

    tiers: dict[int, int]
    bands: dict[str, int]
    filler_skipped: int
    """Records not counted because they are filler entries."""


async def tier_counts(
    client: OpenEhrClient, manifest: CohortManifest, rules: RuleSet
) -> TierCounts:
    """Count the cohort's records per tier at the reference instant, filler entries excluded.

    A record in two tiers counts in both.
    """
    filler = set(manifest.load.filler_entries)
    tiers = {0: 0, 1: 0, 2: 0}
    bands = {"current": 0, "past": 0}
    skipped = 0
    for entry in manifest.load.compositions.values():
        version = await client.get_version(entry.ehr_id, entry.composition_uid)
        if version.data is None:
            raise RuntimeError(f"composition {entry.composition_uid} has no data")
        result = flatten(version.data, ehr_id=entry.ehr_id, time_committed=version.time_committed)
        for record in result.records:
            if EntryRef.of_record(record) in filler:
                skipped += 1
                continue
            assignment = assign(record, rules, manifest.reference_instant)
            for tier in assignment.tiers:
                tiers[tier] += 1
            if assignment.band is not None:
                bands[assignment.band] += 1
    return TierCounts(tiers=tiers, bands=bands, filler_skipped=skipped)


class ContentDriftError(Exception):
    """Compositions in the CDR under the plan's IDs hold content the plan does not."""

    def __init__(self, generator_ids: Sequence[str]) -> None:
        """Record the generator IDs whose stored content differs from the plan."""
        shown = ", ".join(generator_ids[:5])
        more = f" and {len(generator_ids) - 5} more" if len(generator_ids) > 5 else ""
        super().__init__(
            f"{len(generator_ids)} compositions in the CDR differ from the recipe"
            f" ({shown}{more}); the recipe changed but kept its name and seed:"
            " give it a new name or seed, or rebuild on a fresh CDR"
        )
        self.generator_ids = tuple(generator_ids)


def normal_text(value: str) -> str:
    """Return ``value``, with a date-time written the one way (EHRbase writes UTC as ``Z``)."""
    if "T" not in value:
        return value
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return value
    return parsed.astimezone(UTC).isoformat() if parsed.tzinfo is not None else parsed.isoformat()


def _fingerprint(records: Sequence[CanonicalRecord]) -> list[tuple[Any, ...]]:
    """What a composition's records say, without provenance or IDs."""
    return sorted(
        (
            r.provenance.entry_path,
            r.rm_type,
            r.name,
            r.composition_start,
            r.entry_time,
            r.subject_is_relative,
            repr(r.relationship),
            repr(r.codes),
            repr(r.quantities),
            tuple((key, normal_text(value)) for key, value in r.text_items),
            tuple(sorted((key, normal_text(value)) for key, value in r.qualifiers.items())),
        )
        for r in records
    )


async def check_drift(client: OpenEhrClient, plan: CohortPlan) -> None:
    """Refuse a plan whose compositions already in the CDR hold other content.

    The loader keeps a composition it finds under its deterministic ID and
    never compares content (ADR-0025). This reads every planned composition
    that is already there and compares what its records say, flattened, with
    the plan's.

    Raises:
        ContentDriftError: one or more stored compositions differ; names them.
    """
    drifted: list[str] = []
    for patient in plan.patients:
        ehr_id = ehr_id_of(plan.cohort, patient.generator_id)
        for planned in patient.compositions:
            object_id = composition_object_id(
                plan.cohort, patient.generator_id, planned.generator_id
            )
            try:
                stored = await client.get_composition(ehr_id, object_id)
            except NotFoundError:
                continue
            version = await client.get_version(ehr_id, stored.uid)
            if version.data is None:
                raise RuntimeError(f"composition {stored.uid} has no data")
            body = {
                **planned.composition,
                "uid": {"_type": "OBJECT_VERSION_ID", "value": stored.uid},
            }
            at = version.time_committed
            ours = flatten(body, ehr_id=ehr_id, time_committed=at, composition_uid=stored.uid)
            theirs = flatten(version.data, ehr_id=ehr_id, time_committed=at)
            if _fingerprint(ours.records) != _fingerprint(theirs.records):
                drifted.append(planned.generator_id)
    if drifted:
        raise ContentDriftError(drifted)
