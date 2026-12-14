"""The 50-patient cohort recipe against the real EHRbase 2.40.0 (issues 14 and 127).

Criteria:

1. ``cohorts/ci50.yaml`` loads 50 patients; the manifest says so, and names
   the families, their variant and their trios.
2. Building twice gives the same manifest (the loader's IDs are
   deterministic, ADR-0025), so nothing is written twice.
3. Families go through the loader plan (issue 127): every relative's EHR has
   the loader's deterministic ID, and the relative links are rebuilt from the
   manifest.
4. Every tier gets real content: records that are not filler entries in
   Tier 0, Tier 1 and Tier 2.

All content is synthetic.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.data.cohort import build_cohort, load_recipe, tier_counts
from ehr_strata.data.loader import ehr_id_of
from ehr_strata.openehr import OpenEhrClient
from ehr_strata.tiers import load_rules

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

CI50 = Path("cohorts/ci50.yaml")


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

    # 4. Every tier has real, non-filler records.
    counts = await tier_counts(client, first, load_rules())
    print(f"ci50 non-filler records per tier: {counts}")
    assert counts[0] > 0
    assert counts[1] > 0
    assert counts[2] > 0
