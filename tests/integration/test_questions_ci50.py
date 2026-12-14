"""The question generator on the ci50 cohort in the real EHRbase (issue 47).

Builds ci50, generates both splits from the plan and the manifest, and checks
that every judgement resolves to a composition UID and entry path of the
question's patient (project rule 2), that none is a filler entry, that no
patient is in both splits, and that the split and question counts are as
printed. All content is synthetic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.contracts.eval import check_disjoint_splits, resolve_ground_truth
from ehr_strata.contracts.links import EntryRef
from ehr_strata.data.cohort import build_cohort, load_recipe
from ehr_strata.eval.questions import generate_for_cohort, load_templates
from ehr_strata.openehr import OpenEhrClient

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


async def test_ci50_questions_resolve_to_generated_entries(
    client: OpenEhrClient, repo_root: Path
) -> None:
    recipe = load_recipe(repo_root / "cohorts/ci50.yaml")
    templates_dir = repo_root / "third_party/ckm/templates"
    manifest = await build_cohort(client, recipe, template_directory=templates_dir)
    templates = load_templates(repo_root / "eval/question_templates.yaml")
    generated = await generate_for_cohort(
        client, manifest, recipe, templates=templates, template_directory=templates_dir
    )
    again = await generate_for_cohort(
        client, manifest, recipe, templates=templates, template_directory=templates_dir
    )
    print(f"ci50 questions: {generated.counts()}")

    check_disjoint_splits(generated.development.questions, generated.evaluation.questions)
    filler = set(manifest.load.filler_entries)
    view = manifest.load.eval_view()
    for files, other in (
        (generated.development, again.development),
        (generated.evaluation, again.evaluation),
    ):
        assert files.questions.content_sha256 == other.questions.content_sha256
        assert files.truth.content_sha256 == other.truth.content_sha256
        resolved = resolve_ground_truth(files.truth, files.questions, view)
        for question in files.questions.questions:
            assert question.as_of == manifest.reference_instant
            relevant = resolved[question.question_id]
            assert relevant, question.question_id
            for uid, path in relevant:
                ref = EntryRef(versioned_object_id=uid.split("::", 1)[0], entry_path=path)
                assert ref not in filler

    # Every member of a family lands in one split.
    split_of = {
        q.patient_generator_id: files.questions.split
        for files in (generated.development, generated.evaluation)
        for q in files.questions.questions
    }
    for family in manifest.families:
        assert len({split_of[m] for m in family.member_ids if m in split_of}) == 1, family.family_id

    counts = generated.counts()
    assert counts["evaluation"]["total"] >= 100
    assert len(counts["evaluation"]) - 2 >= 8
    assert counts["evaluation"]["for_rating"] == 30
    assert counts["development"]["for_rating"] == 0
    assert counts["development"]["total"] > 0
