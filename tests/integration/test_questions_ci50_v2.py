"""The question generator on the ci50-v2 cohort in the real EHRbase (issue 138).

Builds ci50-v2 on the project template (ADR-0026), generates both splits
from the plan and the manifest, and checks that:

1. the development split has questions of every new type (chronic problems,
   resolved problems, current and long-term medications, family history of
   a condition, variant results);
2. every judgement resolves to a composition UID and entry path of the
   question's own patient (project rule 2), and generating twice gives the
   same files;
3. a variant question judges exactly the patient's variant results, the
   entries that hold the catalogue name at at0101;
4. ci50 on the IPS draft template still gives the question set and ground
   truth of pilot-2, byte for byte (their SHA-256 in
   ``docs/eval/PILOT_RESULTS.md``).

All content is synthetic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.contracts.eval import check_disjoint_splits, resolve_ground_truth
from ehr_strata.data.cohort import build_cohort, load_recipe
from ehr_strata.eval.questions import generate_for_cohort, load_templates
from ehr_strata.openehr import OpenEhrClient

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATES = Path("third_party/ckm/templates")
NEW_TYPES = {
    "chronic_problems",
    "resolved_problems",
    "current_medications",
    "long_term_medications",
    "family_history_condition",
    "variant_results",
}
# The pilot-2 question set and ground truth of ci50 (docs/eval/PILOT_RESULTS.md).
CI50_DEVELOPMENT_QUESTIONS = "18f35cd69d416034f52f2f5b6b6f1ee9da479b308338166d58e44db58b888ab6"
CI50_DEVELOPMENT_TRUTH = "35917f130c0a86e31b18d748a01338e6342268d0b4a7079ddf35438a912194b1"


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


async def test_ci50_v2_questions_cover_the_project_template(
    client: OpenEhrClient, repo_root: Path
) -> None:
    recipe = load_recipe(repo_root / "cohorts/ci50-v2.yaml")
    manifest = await build_cohort(client, recipe, template_directory=repo_root / TEMPLATES)
    templates = load_templates(repo_root / "eval/question_templates.yaml")
    generated = await generate_for_cohort(
        client, manifest, recipe, templates=templates, template_directory=repo_root / TEMPLATES
    )
    again = await generate_for_cohort(
        client, manifest, recipe, templates=templates, template_directory=repo_root / TEMPLATES
    )
    counts = generated.counts()
    print(f"ci50-v2 questions: {counts}")

    # 1. Every new type in the development split.
    assert set(counts["development"]) >= NEW_TYPES, counts["development"]
    assert counts["evaluation"]["for_rating"] == 30

    # 2. Judgements resolve to the question's own patient.
    check_disjoint_splits(generated.development.questions, generated.evaluation.questions)
    view = manifest.load.eval_view()
    by_uid = {e.composition_uid: gid for gid, e in manifest.load.compositions.items()}
    for files, other in (
        (generated.development, again.development),
        (generated.evaluation, again.evaluation),
    ):
        assert files.questions.content_sha256 == other.questions.content_sha256
        assert files.truth.content_sha256 == other.truth.content_sha256
        resolved = resolve_ground_truth(files.truth, files.questions, view)
        for question in files.questions.questions:
            relevant = resolved[question.question_id]
            assert relevant, question.question_id
            for uid, _ in relevant:
                assert by_uid[uid].startswith(question.patient_generator_id + "-")

    # 3. Variant questions judge the carriers' variant results only.
    carriers = {
        m["member_id"] for f in manifest.families for m in f.ground_truth["members"] if m["carrier"]
    }
    for files in (generated.development, generated.evaluation):
        for question in files.questions.questions:
            if question.question_type != "variant_results":
                continue
            assert question.patient_generator_id in carriers
            judged = [j for j in files.truth.judgements if j.question_id == question.question_id]
            assert [j.generator_id for j in judged] == [f"{question.patient_generator_id}-genomic"]
            assert judged[0].entry_path.startswith(
                "/content[openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
            )


async def test_ci50_keeps_the_pilot_2_question_set(client: OpenEhrClient, repo_root: Path) -> None:
    recipe = load_recipe(repo_root / "cohorts/ci50.yaml")
    manifest = await build_cohort(client, recipe, template_directory=repo_root / TEMPLATES)
    generated = await generate_for_cohort(
        client,
        manifest,
        recipe,
        templates=load_templates(repo_root / "eval/question_templates.yaml"),
        template_directory=repo_root / TEMPLATES,
    )
    assert generated.development.questions.content_sha256 == CI50_DEVELOPMENT_QUESTIONS
    assert generated.development.truth.content_sha256 == CI50_DEVELOPMENT_TRUTH
