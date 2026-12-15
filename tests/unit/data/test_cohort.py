"""Cohort recipes: 50 patients for CI, 500 for evaluation (issue 14), no services.

Criteria:

1. ``strata cohort build cohorts/ci50.yaml`` yields 50 patients; the 500
   recipe yields 500, at least 50 of them probands with family, variant and
   trio entries.
2. A recipe fixes seeds, the Synthea version and the reference instant;
   building twice gives the same design.
3. No generated cohort data is committed.

What the loaded manifest holds is checked against EHRbase in
``tests/integration/test_cohort_recipes.py``; here the design the plan is
made from is checked, which needs no template and no CDR.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.cli import build_parser
from ehr_strata.data.builders import QualifiedProblem
from ehr_strata.data.cohort import (
    DEFAULT_OUTPUT_ROOT,
    MEDICATIONS,
    PAST_EPISODE,
    RECENT_EPISODE,
    CohortDesign,
    ProjectComposition,
    Recipe,
    _fingerprint,
    design_cohort,
    load_recipe,
    normal_text,
    output_path,
    patient_rng,
    project_contents,
    project_family,
)
from ehr_strata.data.families.load import NO_ALLERGY
from ehr_strata.data.loader import ID_PATTERN
from ehr_strata.data.variants import load_catalogue
from support.index_examples import make_record

CI50 = Path("cohorts/ci50.yaml")
EVAL500 = Path("cohorts/eval500.yaml")


def _design(repo_root: Path, recipe: Path) -> CohortDesign:
    return design_cohort(load_recipe(repo_root / recipe))


def test_the_ci_recipe_yields_50_patients(repo_root: Path) -> None:
    design = _design(repo_root, CI50)
    assert design.recipe.recipe == "ci50"
    assert design.cohort.size == 50
    assert len(design.patient_ids) == 50
    assert len(set(design.patient_ids)) == 50
    assert all(ID_PATTERN.match(pid) for pid in design.patient_ids)
    # Every family member is a patient of the cohort, with its own EHR.
    members = {m.member_id for f in design.families for m in f.members}
    assert members <= set(design.patient_ids)
    assert design.summary()["probands_with_family_variant_trio"] >= 1


def test_the_evaluation_recipe_yields_500_with_50_family_variant_trio_probands(
    repo_root: Path,
) -> None:
    design = _design(repo_root, EVAL500)
    assert design.cohort.size == 500
    assert len(set(design.patient_ids)) == 500
    summary = design.summary()
    assert summary["patients"] == 500
    assert summary["probands_with_family_variant_trio"] >= 50
    for family in design.families:
        roles = {m.role for m in family.members}
        assert {"mother", "father", "child"} <= roles  # a trio
        assert family.locus.variant.variation_id  # a catalogue variant
        assert design.affected_relatives(family)  # at least one family history entry


def test_a_recipe_fixes_seed_synthea_version_and_reference_instant(repo_root: Path) -> None:
    recipe = load_recipe(repo_root / CI50)
    assert recipe.seed == 14050
    # No Synthea patient until issue 10: the version is fixed as unset, and
    # the generator actually used is recorded.
    assert recipe.synthea_version is None
    assert recipe.generator == "ips-builder"
    assert recipe.synthea_patients == 0
    assert recipe.reference_instant == datetime(2026, 12, 1, 12, tzinfo=UTC)
    raw = (repo_root / CI50).read_text(encoding="utf-8")
    for key in ("seed", "synthea_version", "generator", "reference_instant"):
        stripped = "\n".join(line for line in raw.splitlines() if not line.startswith(key))
        with pytest.raises(ValueError):
            Recipe.from_yaml(stripped)


def test_a_naive_reference_instant_is_refused(repo_root: Path) -> None:
    raw = (repo_root / CI50).read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        Recipe.from_yaml(raw.replace("12:00:00+00:00", "12:00:00"))


def test_more_family_members_than_patients_is_refused(repo_root: Path) -> None:
    raw = (repo_root / CI50).read_text(encoding="utf-8").replace("size: 50", "size: 5")
    with pytest.raises(ValueError):
        design_cohort(Recipe.from_yaml(raw))


def test_designing_twice_gives_the_same_design(repo_root: Path) -> None:
    for path in (CI50, EVAL500):
        first, second = _design(repo_root, path), _design(repo_root, path)
        assert first.patient_ids == second.patient_ids
        assert [f.ground_truth() for f in first.families] == [
            f.ground_truth() for f in second.families
        ]
        assert first.summary() == second.summary()


def test_the_cli_has_cohort_build() -> None:
    args = build_parser().parse_args(["cohort", "build", str(CI50)])
    assert args.command == "cohort"
    assert args.cohort_command == "build"
    assert args.recipe == CI50


def test_no_generated_cohort_data_is_committed(repo_root: Path) -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "cohorts"], cwd=repo_root, capture_output=True, text=True, check=True
    ).stdout.split()
    assert tracked, "the recipes are committed"
    assert all(path.endswith(".yaml") for path in tracked), tracked
    out = output_path(load_recipe(repo_root / CI50))
    assert out.is_relative_to(DEFAULT_OUTPUT_ROOT)
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", str(out)], cwd=repo_root, check=False
    ).returncode
    assert ignored == 0, f"{out} is not ignored by git"


def test_per_patient_randomness_is_a_function_of_the_recipe_and_patient(repo_root: Path) -> None:
    recipe = load_recipe(repo_root / CI50)
    draws = [patient_rng(recipe, "patient-0001").random() for _ in range(2)]
    assert draws[0] == draws[1]
    assert patient_rng(recipe, "patient-0002").random() != draws[0]


def test_the_recipe_cannot_claim_synthea_patients(repo_root: Path) -> None:
    raw = (repo_root / CI50).read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        Recipe.from_yaml(raw.replace("synthea_patients: 0", "synthea_patients: 5"))


# --- Recipes on the project template (issue 125) --------------------------------

CI50_V2 = Path("cohorts/ci50-v2.yaml")
EVAL500_V2 = Path("cohorts/eval500-v2.yaml")
CATALOGUE_NAMES = {v.name for v in load_catalogue()}


def test_the_old_recipes_are_untouched_and_the_v2_recipes_use_the_project_template(
    repo_root: Path,
) -> None:
    assert load_recipe(repo_root / CI50).generator == "ips-builder"
    assert load_recipe(repo_root / EVAL500).generator == "ips-builder"
    ci = _design(repo_root, CI50_V2)
    assert ci.recipe.recipe == "ci50-v2"
    assert ci.recipe.generator == "project-builder"
    assert len(set(ci.patient_ids)) == 50
    assert ci.summary()["probands_with_family_variant_trio"] >= 1
    big = _design(repo_root, EVAL500_V2)
    assert big.recipe.recipe == "eval500-v2"
    assert big.recipe.generator == "project-builder"
    assert len(set(big.patient_ids)) == 500
    assert big.summary()["probands_with_family_variant_trio"] >= 50


def _entries(contents: Sequence[ProjectComposition]) -> list[tuple[str, Any]]:
    return [(kind, value) for c in contents for kind, value in c.entries.items()]


@pytest.mark.parametrize("recipe", [CI50_V2, EVAL500_V2])
def test_every_v2_patient_has_only_real_entries(repo_root: Path, recipe: Path) -> None:
    design = _design(repo_root, recipe)
    contents = project_contents(design)
    assert set(contents) == set(design.patient_ids)
    for patient_id, compositions in contents.items():
        assert compositions, patient_id
        ids = [c.generator_id for c in compositions]
        assert len(ids) == len(set(ids))
        for composition in compositions:
            assert composition.entries, composition.generator_id
            assert composition.episode in {PAST_EPISODE, RECENT_EPISODE}
            assert composition.start_time <= design.recipe.reference_instant
        for kind, value in _entries(compositions):
            # No filler: nothing stands in for a mandatory section.
            assert NO_ALLERGY not in repr(value), (patient_id, kind)
            assert kind in {
                "problem",
                "adverse_reaction",
                "medication_statement",
                "medication_order",
                "body_weight",
                "family_history",
                "variant_result",
            }


def test_unrelated_v2_patients_get_acute_and_chronic_problems_allergies_medication_weights(
    repo_root: Path,
) -> None:
    design = _design(repo_root, CI50_V2)
    contents = project_contents(design)
    members = {m.member_id for f in design.families for m in f.members}
    unrelated = [p for p in design.patient_ids if p not in members]
    assert unrelated
    kinds: dict[str, int] = {}
    courses: set[str | None] = set()
    for patient_id in unrelated:
        entries = _entries(contents[patient_id])
        for kind, value in entries:
            kinds[kind] = kinds.get(kind, 0) + 1
            if isinstance(value, QualifiedProblem):
                courses.add(value.course_label)
        assert "family_history" not in dict(entries)
        assert "variant_result" not in dict(entries)
    assert {"Acute", "Chronic"} <= courses
    for kind in (
        "problem",
        "adverse_reaction",
        "medication_statement",
        "medication_order",
        "body_weight",
    ):
        assert kinds.get(kind, 0) > 0, kind


@pytest.mark.parametrize("recipe", [CI50_V2, EVAL500_V2])
def test_v2_families_get_history_in_the_proband_ehr_and_variants_in_each_carrier_ehr(
    repo_root: Path, recipe: Path
) -> None:
    design = _design(repo_root, recipe)
    contents = project_contents(design)
    for family in design.families:
        truth = {m["member_id"]: m for m in family.ground_truth()["members"]}
        for member in family.members:
            entries = _entries(contents[member.member_id])
            variants = [v for k, v in entries if k == "variant_result"]
            if truth[member.member_id]["carrier"]:
                assert len(variants) == 1, member.member_id
                assert variants[0].variant == family.locus.variant.name
                assert variants[0].variant in CATALOGUE_NAMES
            else:
                assert variants == []
            histories = [v for k, v in entries if k == "family_history"]
            if member.member_id == family.proband_id:
                about = sorted(h.about.relationship for h in histories)
                expected = sorted(
                    family.relationship_to_proband(r) for r in design.affected_relatives(family)
                )
                assert about == expected
                for history in histories:
                    assert history.code == ("MONDO", family.locus.condition.disease_curie)
            else:
                assert histories == []
            coded = [
                v
                for k, v in entries
                if k == "problem" and v.code == ("MONDO", family.locus.condition.disease_curie)
            ]
            assert len(coded) == (1 if truth[member.member_id]["affected"] else 0)


def test_v2_contents_are_a_function_of_the_recipe(repo_root: Path) -> None:
    first = project_contents(_design(repo_root, CI50_V2))
    second = project_contents(_design(repo_root, CI50_V2))
    assert first == second


def test_v2_affected_problems_are_chronic_and_orders_indefinite(repo_root: Path) -> None:
    design = _design(repo_root, CI50_V2)
    contents = project_contents(design)
    orders = [v for c in contents.values() for k, v in _entries(c) if k == "medication_order"]
    assert len(orders) == len(design.patient_ids)
    assert {o.direction_duration for o in orders} == {"Indefinite"}
    for family in design.families:
        code = ("MONDO", family.locus.condition.disease_curie)
        for member in family.members:
            for kind, value in _entries(contents[member.member_id]):
                if kind == "problem" and value.code == code:
                    assert value.course_label == "Chronic"
                    assert value.episodicity == "Ongoing"
                    assert value.active == "Active"


@pytest.mark.parametrize("recipe", [CI50_V2, EVAL500_V2])
def test_no_indefinite_order_is_dated_before_the_problem_it_treats(
    repo_root: Path, recipe: Path
) -> None:
    contents = project_contents(_design(repo_root, recipe))
    for patient_id, compositions in contents.items():
        onsets = {
            v.name: v.onset
            for c in compositions
            for k, v in c.entries.items()
            if k == "problem" and v.course_label == "Chronic" and v.code is None
        }
        assert onsets, patient_id
        for composition in compositions:
            order = composition.entries.get("medication_order")
            if order is None:
                continue
            treated = [name for name, med in MEDICATIONS.items() if med == order.medication]
            assert treated, order
            for name in treated:
                if name in onsets:
                    assert onsets[name] is not None
                    assert composition.start_time >= onsets[name], patient_id


def test_v2_history_names_the_relative_and_is_dated_60_days_back(repo_root: Path) -> None:
    design = _design(repo_root, CI50_V2)
    contents = project_contents(design)
    for family in design.families:
        _, history = project_family(design.recipe, family)
        relatives = design.affected_relatives(family)
        assert list(history.values()) == [(r,) for r in relatives]
        by_id = {c.generator_id: c for c in contents[family.proband_id]}
        for generator_id, (relative,) in history.items():
            assert generator_id.startswith(f"{family.proband_id}-family-history-")
            composition = by_id[generator_id]
            entry = composition.entries["family_history"]
            assert entry.about.relationship == family.relationship_to_proband(relative)
            assert composition.start_time == design.recipe.reference_instant - timedelta(days=60)
            assert composition.episode == PAST_EPISODE


def test_the_drift_fingerprint_treats_utc_offset_and_z_alike() -> None:
    assert normal_text("2021-12-09T12:00:00+00:00") == normal_text("2021-12-09T12:00:00Z")
    assert normal_text("2021-12-09T13:00:00+01:00") == normal_text("2021-12-09T12:00:00Z")
    assert normal_text("2021-12-09T12:00:00+00:00") != normal_text("2021-12-09T12:00:01Z")
    assert normal_text("SYNTHETIC asthma") == "SYNTHETIC asthma"


@pytest.mark.parametrize("field", ["qualifiers", "text_items"])
def test_fingerprints_of_records_differing_only_in_z_versus_utc_offset_are_equal(
    field: str,
) -> None:
    base = make_record()

    def written(moment: str) -> Any:
        if field == "qualifiers":
            return base.model_copy(update={"qualifiers": {"resolution_date": moment}})
        return base.model_copy(update={"text_items": (("Date of resolution", moment),)})

    offset = written("2021-12-09T12:00:00+00:00")
    zulu = written("2021-12-09T12:00:00Z")
    later = written("2021-12-09T12:00:01Z")
    assert _fingerprint([offset]) == _fingerprint([zulu])
    assert _fingerprint([offset]) != _fingerprint([later])
