"""The cohort loader and its manifest against the real EHRbase 2.40.0 (issue 13).

Criteria:

1. Loading the same cohort twice creates no duplicate EHRs or compositions.
2. Event compositions are filed into one FOLDER per episode through the
   directory API.
3. The manifest maps every generator ID to EHR ID and composition UID, and is
   the only place evaluation ground truth gets UIDs from.
4. A composition rejected by EHRbase stops the load with the offending
   generator ID.

Every test uses its own recipe name, so its deterministic IDs are new on a
stack that has run the suite before. All content is synthetic.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.contracts.eval import CohortRef, Manifest
from ehr_strata.data.builders import (
    IPS_TEMPLATE_ID,
    Allergy,
    BodyWeight,
    Problem,
    WebTemplate,
    build_international_patient_summary,
)
from ehr_strata.data.families.load import NO_ALLERGY
from ehr_strata.data.loader import (
    EPISODE_PARENT,
    CohortPlan,
    CompositionRejected,
    LoadManifest,
    PlannedComposition,
    PlannedPatient,
    ips_filler_texts,
    load_cohort,
    read_manifest,
    write_manifest,
)
from ehr_strata.data.templates import find_templates, upload_templates
from ehr_strata.links.folder import folder_paths_by_composition
from ehr_strata.openehr import OpenEhrClient
from ehr_strata.openehr.errors import CompositionDeletedError

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATES = Path("third_party/ckm/templates")
NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def template(client: OpenEhrClient, repo_root: Path) -> WebTemplate:
    await upload_templates(client, find_templates(repo_root / TEMPLATES))
    return WebTemplate.from_json(await client.get_web_template(IPS_TEMPLATE_ID))


def _ips(template: WebTemplate, label: str, days_ago: int) -> dict[str, Any]:
    return build_international_patient_summary(
        template,
        start_time=NOW - timedelta(days=days_ago),
        problems=[Problem(f"SYNTHETIC problem {label}")],
        allergies=[Allergy(NO_ALLERGY)],
        body_weight=BodyWeight(70.0 + days_ago, "kg", NOW - timedelta(days=days_ago)),
        territory="GB",
    )


def _plan(template: WebTemplate, *, patients: int = 2) -> CohortPlan:
    filler = ips_filler_texts(template)
    recipe = f"test-loader-{uuid.uuid4().hex[:12]}"
    planned = []
    for p in range(patients):
        planned.append(
            PlannedPatient(
                generator_id=f"P{p}",
                compositions=(
                    PlannedComposition(f"P{p}-C0", _ips(template, f"{p}-0", 30), "e1", filler),
                    PlannedComposition(f"P{p}-C1", _ips(template, f"{p}-1", 29), "e1", filler),
                    PlannedComposition(f"P{p}-C2", _ips(template, f"{p}-2", 2), "e2", filler),
                ),
            )
        )
    return CohortPlan(
        cohort=CohortRef(recipe=recipe, seed=7, size=patients), patients=tuple(planned)
    )


async def _composition_count(client: OpenEhrClient, ehr_id: uuid.UUID) -> int:
    result = await client.query_all(
        "SELECT c/uid/value FROM EHR e CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id",
        {"ehr_id": str(ehr_id)},
    )
    return len(result.rows)


async def test_loading_the_same_cohort_twice_creates_no_duplicates(
    client: OpenEhrClient, template: WebTemplate
) -> None:
    plan = _plan(template)
    first = await load_cohort(client, plan)
    second = await load_cohort(client, plan)

    assert second == first
    assert len(set(first.patients.values())) == 2
    for ehr_id in first.patients.values():
        assert await _composition_count(client, ehr_id) == 3
        # One version only: the second load wrote nothing new.
        directory = await client.get_directory(ehr_id)
        assert directory.uid.endswith("::1")
    for entry in first.compositions.values():
        assert entry.composition_uid.endswith("::1")


async def test_event_compositions_are_filed_one_folder_per_episode(
    client: OpenEhrClient, template: WebTemplate
) -> None:
    plan = _plan(template, patients=1)
    manifest = await load_cohort(client, plan)
    ehr_id = manifest.patients["P0"]
    directory = await client.get_directory(ehr_id)
    assert directory.body is not None
    paths = folder_paths_by_composition(directory.body)

    def object_id(generator_id: str) -> uuid.UUID:
        return uuid.UUID(manifest.compositions[generator_id].composition_uid.split("::")[0])

    assert paths[object_id("P0-C0")] == (f"{EPISODE_PARENT}/e1",)
    assert paths[object_id("P0-C1")] == (f"{EPISODE_PARENT}/e1",)
    assert paths[object_id("P0-C2")] == (f"{EPISODE_PARENT}/e2",)
    for episode, members in (("e1", {"P0-C0", "P0-C1"}), ("e2", {"P0-C2"})):
        folder = await client.get_directory(ehr_id, path=f"{EPISODE_PARENT}/{episode}")
        assert folder.body is not None
        held = {str(i["id"]["value"]).split("::")[0] for i in folder.body.get("items", [])}
        assert held == {str(object_id(g)) for g in members}
    assert manifest.episodes == {"P0": {"e1": ("P0-C0", "P0-C1"), "e2": ("P0-C2",)}}


async def test_the_manifest_maps_every_generator_id_and_is_the_eval_view(
    client: OpenEhrClient, template: WebTemplate, tmp_path: Path
) -> None:
    plan = _plan(template)
    manifest = await load_cohort(client, plan)

    assert set(manifest.patients) == {"P0", "P1"}
    assert set(manifest.compositions) == {f"P{p}-C{c}" for p in range(2) for c in range(3)}
    for generator_id, entry in manifest.compositions.items():
        ehr_id = manifest.patients[generator_id.split("-")[0]]
        assert entry.ehr_id == ehr_id
        stored = await client.get_composition(ehr_id, entry.composition_uid)
        assert stored.uid == entry.composition_uid

    # The view the evaluation reads, with nothing more and nothing less.
    view = manifest.eval_view()
    assert isinstance(view, Manifest)
    assert view.cohort == plan.cohort
    assert dict(view.patients) == dict(manifest.patients)
    assert dict(view.compositions) == dict(manifest.compositions)

    # Filler entries: the medication absence statement and the no-allergy
    # entry of every composition, and nothing else.
    object_ids = {
        uuid.UUID(e.composition_uid.split("::")[0]) for e in manifest.compositions.values()
    }
    assert {ref.versioned_object_id for ref in manifest.filler_entries} == object_ids
    assert len(manifest.filler_entries) == 2 * len(object_ids)

    # The file round-trips, and the evaluation reads it as its Manifest.
    path = tmp_path / "manifest.json"
    write_manifest(path, manifest)
    assert read_manifest(path) == manifest
    assert Manifest.model_validate(LoadManifest.model_validate_json(path.read_text()).eval_view())


async def test_a_rejected_composition_stops_the_load_with_its_generator_id(
    client: OpenEhrClient, template: WebTemplate
) -> None:
    plan = _plan(template, patients=1)
    bad = dict(plan.patients[0].compositions[1].composition)
    del bad["composer"]
    patient = plan.patients[0]
    broken = CohortPlan(
        cohort=plan.cohort,
        patients=(
            PlannedPatient(
                patient.generator_id,
                (
                    patient.compositions[0],
                    PlannedComposition("P0-C1", bad, "e1", patient.compositions[1].filler_texts),
                    patient.compositions[2],
                ),
            ),
        ),
    )
    with pytest.raises(CompositionRejected) as caught:
        await load_cohort(client, broken)
    assert caught.value.generator_id == "P0-C1"
    assert "P0-C1" in str(caught.value)

    # Nothing after the rejected composition was written; a corrected plan resumes.
    first_ehr = await client.get_ehr_by_subject("P0", f"ehr-strata/{plan.cohort.recipe}/7")
    assert await _composition_count(client, first_ehr.ehr_id) == 1
    manifest = await load_cohort(client, plan)
    ehr_id = manifest.patients["P0"]
    assert ehr_id == first_ehr.ehr_id
    assert await _composition_count(client, ehr_id) == 3


async def test_a_composition_added_to_an_existing_episode_is_filed(
    client: OpenEhrClient, template: WebTemplate
) -> None:
    plan = _plan(template, patients=1)
    patient = plan.patients[0]
    first = CohortPlan(
        cohort=plan.cohort,
        patients=(
            PlannedPatient(
                patient.generator_id, (patient.compositions[0], patient.compositions[2])
            ),
        ),
    )
    # Both episode folders exist after the first load; the second only adds to e1.
    await load_cohort(client, first)
    manifest = await load_cohort(client, plan)

    ehr_id = manifest.patients["P0"]
    folder = await client.get_directory(ehr_id, path=f"{EPISODE_PARENT}/e1")
    assert folder.body is not None
    held = {str(i["id"]["value"]).split("::")[0] for i in folder.body.get("items", [])}
    assert held == {
        manifest.compositions[g].composition_uid.split("::")[0] for g in ("P0-C0", "P0-C1")
    }


async def test_a_deleted_composition_stops_the_load(
    client: OpenEhrClient, template: WebTemplate
) -> None:
    plan = _plan(template, patients=1)
    manifest = await load_cohort(client, plan)
    entry = manifest.compositions["P0-C1"]
    await client.delete_composition(entry.ehr_id, entry.composition_uid)

    with pytest.raises(CompositionDeletedError):
        await load_cohort(client, plan)
