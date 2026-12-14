"""The 50-patient cohort recipe against the real EHRbase 2.40.0 (issues 14 and 127).

Criteria:

1. ``cohorts/ci50.yaml`` loads 50 patients; the manifest says so, and names
   the families, their variant and their trios.
2. Building twice gives the same manifest (the loader's IDs are
   deterministic, ADR-0025), so nothing is written twice.
3. Families go through the loader plan (issue 127): every relative's EHR has
   the loader's deterministic ID, and the relative links are rebuilt from the
   manifest.
4. Every tier gets real content: exact counts of records that are not
   filler entries in Tier 0, Tier 1 and Tier 2, and the band split.
5. A rebuild whose content differs under the same deterministic IDs is
   refused (ContentDriftError), never silently kept stale.
6. ``strata cohort build`` works end to end.

The web template comes from the stack: no web template is committed, and a
CKM-derived one could only go in ``third_party/ckm/``.

All content is synthetic.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.cli import main
from ehr_strata.data.builders import IPS_TEMPLATE_ID, WebTemplate
from ehr_strata.data.cohort import (
    CohortManifest,
    ContentDriftError,
    Recipe,
    build_cohort,
    design_cohort,
    load_recipe,
    plan_cohort,
    tier_counts,
)
from ehr_strata.data.templates import find_templates, upload_templates
from ehr_strata.data.loader import ehr_id_of
from ehr_strata.openehr import OpenEhrClient
from ehr_strata.tiers import load_rules

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

CI50 = Path("cohorts/ci50.yaml")
TEMPLATES = Path("third_party/ckm/templates")


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


async def test_the_ci_recipe_loads_50_patients_twice_alike_with_every_tier(
    client: OpenEhrClient, repo_root: Path
) -> None:
    recipe = load_recipe(repo_root / CI50)
    started = time.monotonic()
    first = await build_cohort(
        client, recipe, template_directory=repo_root / "third_party/ckm/templates"
    )
    elapsed = time.monotonic() - started
    print(f"ci50 built in {elapsed:.1f} s")
    second = await build_cohort(
        client, recipe, template_directory=repo_root / "third_party/ckm/templates"
    )

    # 1. Fifty patients, and the families with variant and trio.
    assert first.load.cohort.size == 50
    assert len(first.load.patients) == 50
    assert len(set(first.load.patients.values())) == 50
    assert first.summary()["probands_with_family_variant_trio"] >= 1
    for family in first.families:
        assert family.trio
        assert family.variation_id
        assert family.history_compositions

    # 2. The same manifest again.
    assert second == first

    # 3. Relatives have deterministic EHR IDs; the links come from the manifest.
    for family in first.families:
        for member_id in family.member_ids:
            assert first.load.patients[member_id] == ehr_id_of(first.load.cohort, member_id)
    assert first.links
    for link in first.links:
        family_id, member_id = link.link_id.split(":")
        family = next(f for f in first.families if f.family_id == family_id)
        assert link.proband_ehr_id == first.load.patients[family.proband_id]
        assert link.relative_ehr_id == first.load.patients[member_id]
        for ref in link.proband_entries:
            assert ref not in first.load.filler_entries

    # 4. Every tier has real, non-filler records: exact counts at the
    # reference instant, filler entries not counted, and the band split.
    counts = await tier_counts(client, first, load_rules())
    print(f"ci50 non-filler records: {counts}")
    assert counts.tiers == {0: 278, 1: 28, 2: 8}
    assert counts.bands == {"current": 100, "past": 178}
    assert counts.filler_skipped == len(first.load.filler_entries)
    assert first.generator == "ips-builder"
    assert first.synthea_version is None
    assert first.synthea_patients == 0


async def test_planning_twice_gives_the_same_plan(client: OpenEhrClient, repo_root: Path) -> None:
    await upload_templates(client, find_templates(repo_root / TEMPLATES))
    template = WebTemplate.from_json(await client.get_web_template(IPS_TEMPLATE_ID))
    design = design_cohort(load_recipe(repo_root / CI50))
    first, _ = plan_cohort(design, template)
    second, _ = plan_cohort(design_cohort(load_recipe(repo_root / CI50)), template)
    assert first == second


async def test_a_changed_recipe_under_the_same_ids_is_refused(
    client: OpenEhrClient, repo_root: Path, tmp_path: Path
) -> None:
    # A fresh recipe name, so the first build writes on any stack.
    raw = (repo_root / CI50).read_text(encoding="utf-8")
    name = f"drift-{uuid.uuid4().hex[:10]}"
    small = raw.replace("recipe: ci50", f"recipe: {name}").replace("size: 50", "size: 26")
    small = small.replace("count: 6", "count: 1")
    await build_cohort(client, Recipe.from_yaml(small), template_directory=repo_root / TEMPLATES)
    # Same name and seed, different content: the loader would keep the old
    # compositions, so the build must stop and say so instead.
    changed = small.replace("2026-12-01T12:00:00+00:00", "2026-12-08T12:00:00+00:00")
    with pytest.raises(ContentDriftError) as caught:
        await build_cohort(
            client, Recipe.from_yaml(changed), template_directory=repo_root / TEMPLATES
        )
    assert caught.value.generator_ids


def test_strata_cohort_build_end_to_end(stack: Any, repo_root: Path, tmp_path: Path) -> None:
    out = tmp_path / "manifest.json"
    status = main(
        [
            "cohort",
            "build",
            str(repo_root / CI50),
            "--output",
            str(out),
            "--directory",
            str(repo_root / TEMPLATES),
            "--ehrbase-url",
            str(stack.ehrbase_url),
        ]
    )
    assert status == 0
    manifest = CohortManifest.model_validate_json(out.read_text(encoding="utf-8"))
    assert manifest.summary()["patients"] == 50
