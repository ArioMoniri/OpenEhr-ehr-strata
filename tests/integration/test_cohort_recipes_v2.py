"""The 50-patient recipe on the project template against EHRbase 2.40.0 (issue 125).

Criteria:

1. ``cohorts/ci50-v2.yaml`` loads 50 patients on the project template
   (ADR-0026) with no filler entry, twice alike.
2. Every member who carries the family's variant has, in their own EHR, an
   entry that contains ``CLUSTER.genomic_variant_result.v1`` with the
   catalogue ``name`` verbatim as the value of ELEMENT at0101 ("Variant").
3. The proband's family history entries are ``EVALUATION.family_history``
   about the relative, and the relative links name them.
4. Every tier holds real content: the non-filler record counts per tier.
5. The link builder gives ``condition_to_variant`` and ``patient_to_relative``
   edges on the loaded cohort.
6. A changed recipe under the same deterministic IDs is refused.

All content is synthetic.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.canonical import flatten
from ehr_strata.contracts.links import EntryRef
from ehr_strata.data.cohort import (
    ContentDriftError,
    Recipe,
    build_cohort,
    load_recipe,
    tier_counts,
)
from ehr_strata.embed import HashingEmbedder
from ehr_strata.links.builder import LinkBuilder, LinkConfig, run_linked_cycle
from ehr_strata.links.hereditary import GENOMIC_VARIANT_CLUSTER, VARIANT_ELEMENT_NAME
from ehr_strata.openehr import OpenEhrClient
from ehr_strata.tiers import load_rules
from support.index_database import index_databases

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

CI50_V2 = Path("cohorts/ci50-v2.yaml")
EVAL500_V2 = Path("cohorts/eval500-v2.yaml")
TEMPLATES = Path("third_party/ckm/templates")
FAMILY_HISTORY = "openEHR-EHR-EVALUATION.family_history.v2"


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


async def test_ci50_v2_loads_variants_family_history_and_every_tier(
    client: OpenEhrClient, repo_root: Path, index_dsn: str
) -> None:
    recipe = load_recipe(repo_root / CI50_V2)
    first = await build_cohort(client, recipe, template_directory=repo_root / TEMPLATES)
    second = await build_cohort(client, recipe, template_directory=repo_root / TEMPLATES)

    # 1. Fifty patients, no filler, the same manifest again.
    assert len(first.load.patients) == 50
    assert first.generator == "project-builder"
    assert len(first.load.filler_entries) == 0
    assert second == first

    # 2. Each carrier's own EHR holds the catalogue variant at at0101.
    records_by_patient: dict[str, list[Any]] = {}
    for generator_id, entry in first.load.compositions.items():
        version = await client.get_version(entry.ehr_id, entry.composition_uid)
        assert version.data is not None
        result = flatten(version.data, ehr_id=entry.ehr_id, time_committed=version.time_committed)
        patient = next(p for p, e in first.load.patients.items() if e == entry.ehr_id)
        records_by_patient.setdefault(patient, []).extend(result.records)
        assert generator_id
    for family in first.families:
        for member in family.ground_truth["members"]:
            variants = [
                value
                for record in records_by_patient[member["member_id"]]
                if any(GENOMIC_VARIANT_CLUSTER.match(a) for a in record.contained_archetypes)
                for element, value in record.text_items
                if element == VARIANT_ELEMENT_NAME
            ]
            expected = [family.variant_name] if member["carrier"] else []
            assert variants == expected, member["member_id"]

    # 3. Family history entries in the proband's EHR, about the relative.
    assert first.links
    for link in first.links:
        family_id, _ = link.link_id.split(":")
        family = next(f for f in first.families if f.family_id == family_id)
        assert link.proband_ehr_id == first.load.patients[family.proband_id]
        found = [
            record
            for record in records_by_patient[family.proband_id]
            if EntryRef.of_record(record) in link.proband_entries
        ]
        assert found
        for record in found:
            assert record.provenance.archetype_node_id == FAMILY_HISTORY
            assert record.subject_is_relative

    # 4. Real content in every tier.
    counts = await tier_counts(client, first, load_rules())
    print(f"ci50-v2 non-filler records: {counts}")
    assert counts.filler_skipped == 0
    assert all(counts.tiers[tier] > 0 for tier in (0, 1, 2)), counts
    assert all(counts.bands[band] > 0 for band in ("current", "past")), counts
    # Exact at the reference instant: the recipe fixes every value.
    assert counts.tiers == {0: 384, 1: 184, 2: 24}
    assert counts.bands == {"current": 100, "past": 284}

    # 5. The link builder's hereditary edges on the loaded cohort.
    cohort_ehrs = set(first.load.patients.values())
    embedder = HashingEmbedder()
    async with index_databases(index_dsn, embedder) as make:
        database = await make()
        writer = await database.open()
        try:
            await run_linked_cycle(
                client,
                writer,
                builder=LinkBuilder(LinkConfig(), relative_links=first.links, directory=client),
                rules=load_rules(),
                embedder=embedder,
                as_of=first.reference_instant,
            )
            found_edges: dict[str, list[Any]] = {}
            async for row in writer.iter_edges(
                edge_types=("condition_to_variant", "patient_to_relative")
            ):
                if row.ehr_id in cohort_ehrs:
                    found_edges.setdefault(row.edge.edge_type, []).append(row)
        finally:
            await writer.close()
    by_type = {kind: len({r.edge for r in rows}) for kind, rows in found_edges.items()}
    print(f"ci50-v2 hereditary edges: {by_type}")
    assert by_type.get("condition_to_variant", 0) > 0
    assert by_type.get("patient_to_relative", 0) > 0
    assert by_type == {"condition_to_variant": 36, "patient_to_relative": 5}
    for row in found_edges["patient_to_relative"]:
        assert row.src_tier == 2
        assert row.dst_tier == 2
        assert row.edge.evidence["disclosure"] == "allowed"
    for row in found_edges["condition_to_variant"]:
        assert row.dst_tier == 2


async def test_a_changed_v2_recipe_under_the_same_ids_is_refused(
    client: OpenEhrClient, repo_root: Path
) -> None:
    raw = (repo_root / CI50_V2).read_text(encoding="utf-8")
    name = f"drift-v2-{uuid.uuid4().hex[:10]}"
    small = raw.replace("recipe: ci50-v2", f"recipe: {name}").replace("size: 50", "size: 26")
    small = small.replace("count: 6", "count: 1")
    await build_cohort(client, Recipe.from_yaml(small), template_directory=repo_root / TEMPLATES)
    changed = small.replace("2026-12-01T12:00:00+00:00", "2026-12-08T12:00:00+00:00")
    with pytest.raises(ContentDriftError) as caught:
        await build_cohort(
            client, Recipe.from_yaml(changed), template_directory=repo_root / TEMPLATES
        )
    assert caught.value.generator_ids


async def test_eval500_v2_manifest_has_500_patients_and_50_family_variant_trio_probands(
    client: OpenEhrClient, repo_root: Path
) -> None:
    recipe = load_recipe(repo_root / EVAL500_V2)
    manifest = await build_cohort(client, recipe, template_directory=repo_root / TEMPLATES)
    summary = manifest.summary()
    print(f"eval500-v2: {summary}")
    assert summary["patients"] == 500
    assert summary["probands_with_family_variant_trio"] >= 50
    assert summary["filler_entries"] == 0
