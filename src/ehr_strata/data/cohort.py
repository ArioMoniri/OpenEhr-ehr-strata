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
  "Problem List" and one in "Past History of Illnesses", a body weight, and
  for most patients an allergy (Tier 0 past and Tier 1);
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

**Synthea.** The recipe fixes ``synthea_version`` (SPEC section 13), but the
Synthea runner (issue 10) does not exist yet, so no patient comes from
Synthea; the unrelated patients come from the builder.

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
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, field_validator, model_validator

from ehr_strata.canonical import flatten
from ehr_strata.contracts.eval import CohortRef
from ehr_strata.contracts.links import EntryRef, RelativeLink
from ehr_strata.data.builders import (
    IPS_TEMPLATE_ID,
    Allergy,
    BodyWeight,
    Problem,
    WebTemplate,
    build_international_patient_summary,
)
from ehr_strata.data.builders.terminology import OPENEHR, RELATIONSHIPS
from ehr_strata.data.families import Family, Locus, eligible_loci, generate_family
from ehr_strata.data.families.load import NO_ALLERGY, SECTIONS, family_history_problem
from ehr_strata.data.loader import (
    ID_PATTERN,
    CohortPlan,
    LoadManifest,
    PlannedComposition,
    PlannedPatient,
    ips_filler_texts,
    load_cohort,
)
from ehr_strata.data.templates import DEFAULT_TEMPLATE_DIRECTORY, find_templates, upload_templates
from ehr_strata.data.variants import load_catalogue, load_conditions
from ehr_strata.openehr import OpenEhrClient
from ehr_strata.tiers import RuleSet, assign

__all__ = [
    "DEFAULT_OUTPUT_ROOT",
    "CohortDesign",
    "CohortManifest",
    "FamilyPlan",
    "FamilyRecord",
    "FamilySettings",
    "Recipe",
    "build_cohort",
    "design_cohort",
    "family_plan",
    "load_recipe",
    "output_path",
    "plan_cohort",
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
    synthea_version: str = Field(min_length=1)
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


def _rng(recipe: Recipe, patient_id: str) -> random.Random:
    return random.Random(f"{recipe.recipe}/{recipe.seed}/{patient_id}")


def _patient_compositions(
    recipe: Recipe, template: WebTemplate, patient_id: str, filler: frozenset[str]
) -> list[PlannedComposition]:
    """The past and the recent composition every patient gets."""
    rng = _rng(recipe, patient_id)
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
    synthea_version: str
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
    """
    await upload_templates(client, find_templates(template_directory))
    template = WebTemplate.from_json(await client.get_web_template(IPS_TEMPLATE_ID))
    design = design_cohort(recipe)
    plan, family_plans = plan_cohort(design, template)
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
        synthea_version=recipe.synthea_version,
        reference_instant=recipe.reference_instant,
        load=load,
        families=tuple(records),
        links=tuple(links),
    )


def write_cohort_manifest(path: Path, manifest: CohortManifest) -> None:
    """Write ``manifest`` to ``path`` as JSON, creating its directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")


async def tier_counts(
    client: OpenEhrClient, manifest: CohortManifest, rules: RuleSet
) -> dict[int, int]:
    """Count the cohort's records per tier at the reference instant, filler entries excluded.

    A record in two tiers counts in both.
    """
    filler = set(manifest.load.filler_entries)
    counts = {0: 0, 1: 0, 2: 0}
    for entry in manifest.load.compositions.values():
        version = await client.get_version(entry.ehr_id, entry.composition_uid)
        if version.data is None:
            raise RuntimeError(f"composition {entry.composition_uid} has no data")
        result = flatten(version.data, ehr_id=entry.ehr_id, time_committed=version.time_committed)
        for record in result.records:
            if EntryRef.of_record(record) in filler:
                continue
            for tier in assign(record, rules, manifest.reference_instant).tiers:
                counts[tier] += 1
    return counts
