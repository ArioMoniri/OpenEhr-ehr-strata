"""The pilot-3 run on ci50-v2 (issue 138), with ``make eval-smoke``.

The same run as ``test_eval_smoke.py``, under the protocol
``docs/eval/PILOT_PROTOCOL_3.md`` (pilot-3): builds the ci50-v2 cohort in
the running EHRbase, generates its questions, ingests it into a fresh index
with the link builder, and runs every arm and ablation with ``run_harness``
from the checkout itself, which must be a clean commit. It then checks that
``results.csv`` passes its schema with one row per combination, that every
run file holds every development question (``support.eval_smoke``) and that
every row names pilot-3.

It asserts no score threshold: no metric is compared, so the run cannot be
used to tune. The measured duration is written to ``duration_seconds.txt``
in the output folder, ``$STRATA_PILOT_3_OUT`` or ``cohorts/out/pilot-3``
(not committed), and the inputs to its ``inputs`` folder. All content is
synthetic.
"""

from __future__ import annotations

import os
import secrets
import shutil
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.data.cohort import build_cohort, load_recipe
from ehr_strata.embed import HashingEmbedder
from ehr_strata.eval import harness
from ehr_strata.eval.questions import generate_for_cohort, load_templates
from ehr_strata.index import migrations
from ehr_strata.index.store import PostgresIndexStore
from ehr_strata.links.builder import LinkBuilder, LinkConfig, run_linked_cycle
from ehr_strata.openehr import OpenEhrClient
from ehr_strata.retrieval.flat_aql import FlatAqlRetriever, RuleTiering
from ehr_strata.retrieval.flat_vector import FlatVectorRetriever
from ehr_strata.retrieval.tiered import TieredRetriever
from ehr_strata.tiers import load_rules
from support.eval_smoke import check_smoke_outputs, record_duration
from support.index_database import dsn_for, index_databases

pytestmark = [pytest.mark.eval_smoke, pytest.mark.anyio]

# The index's embedder while the model decision of ADR-0006 is pending.
EMBEDDER = HashingEmbedder()


def _out_dir(repo_root: Path) -> Path:
    configured = os.environ.get("STRATA_PILOT_3_OUT")
    return Path(configured) if configured else repo_root / "cohorts/out/pilot-3"


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


async def test_pilot_3_runs_end_to_end_over_ci50_v2(
    client: OpenEhrClient, index_dsn: str, repo_root: Path
) -> None:
    started = time.monotonic()
    out = _out_dir(repo_root)
    if out.exists():
        shutil.rmtree(out)
    inputs = out / "inputs"
    inputs.mkdir(parents=True)

    recipe = load_recipe(repo_root / "cohorts/ci50-v2.yaml")
    templates_dir = repo_root / "third_party/ckm/templates"
    manifest = await build_cohort(client, recipe, template_directory=templates_dir)
    generated = await generate_for_cohort(
        client,
        manifest,
        recipe,
        templates=load_templates(repo_root / "eval/question_templates.yaml"),
        template_directory=templates_dir,
    )
    questions_path = inputs / "development_questions.json"
    truth_path = inputs / "development_truth.json"
    load_path = inputs / "load_manifest.json"
    questions_path.write_text(generated.development.questions.model_dump_json(), "utf-8")
    truth_path.write_text(generated.development.truth.model_dump_json(), "utf-8")
    load_path.write_text(manifest.load.model_dump_json(), "utf-8")
    print(f"ci50-v2 development questions: {generated.counts()['development']}")
    rules = load_rules()

    async with index_databases(index_dsn, EMBEDDER) as make:
        database = await make()
        # A login with the Tier 2 scope, as the protocol fixes (strata_reader_t2).
        login = f"strata_smoke_reader_t2_{secrets.token_hex(6)}"
        password = secrets.token_urlsafe(18)
        await database.admin.execute(
            await database.admin.fetchval(
                "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L IN ROLE %I', "
                "$1::text, $2::text, $3::text)",
                login,
                password,
                migrations.ROLE_READER_T2,
            )
        )
        writer = await database.open()
        reader = await PostgresIndexStore.connect(database.reader_dsn, min_size=1, max_size=4)
        reader_t2 = await PostgresIndexStore.connect(
            dsn_for(index_dsn, database.name, user=login, password=password),
            min_size=1,
            max_size=4,
        )
        try:
            await run_linked_cycle(
                client,
                writer,
                builder=LinkBuilder(LinkConfig(), relative_links=manifest.links, directory=client),
                rules=rules,
                embedder=EMBEDDER,
                as_of=manifest.reference_instant,
            )
            retrievers: dict[str, Any] = {
                "tiered": TieredRetriever(reader, EMBEDDER, tier2_reader=reader_t2),
                "flat_vector": FlatVectorRetriever(reader, EMBEDDER, tier2_reader=reader_t2),
                "flat_aql": FlatAqlRetriever(
                    client, RuleTiering(rules), as_of=manifest.reference_instant
                ),
            }
            await harness.run_harness(
                repo_root,
                retrievers,
                questions=questions_path,
                ground_truth=truth_path,
                load_manifest=load_path,
                out_dir=out,
                tier_source=reader_t2,
                protocol=harness.PILOT_3_PROTOCOL,
                protocol_version=harness.PILOT_3_PROTOCOL_VERSION,
            )
        finally:
            await reader_t2.close()
            await reader.close()
            await writer.close()
            await database.admin.execute(
                await database.admin.fetchval("SELECT format('DROP OWNED BY %I', $1::text)", login)
            )
            await database.admin.execute(
                await database.admin.fetchval("SELECT format('DROP ROLE %I', $1::text)", login)
            )

    rows = check_smoke_outputs(
        out,
        arms=set(retrievers),
        question_count=len(generated.development.questions.questions),
    )
    assert {row.protocol_version for row in rows} == {harness.PILOT_3_PROTOCOL_VERSION}
    duration = record_duration(out, time.monotonic() - started)
    print(f"{len(rows)} rows: {out / 'results.csv'}; duration {duration.read_text().strip()} s")
