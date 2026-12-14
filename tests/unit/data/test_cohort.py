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
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ehr_strata.cli import build_parser
from ehr_strata.data.cohort import (
    DEFAULT_OUTPUT_ROOT,
    CohortDesign,
    patient_rng,
    Recipe,
    design_cohort,
    load_recipe,
    output_path,
)
from ehr_strata.data.loader import ID_PATTERN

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
