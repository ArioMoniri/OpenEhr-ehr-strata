"""The evaluation harness over the ci50 cohort in the real EHRbase (issue 49).

Builds ci50, generates its questions, ingests it into a fresh index with the
link builder, and runs every arm and ablation of the pilot protocol through
the real modes (tiered and flat vector over the index, flat AQL over
EHRbase) with one call of ``run_harness``. This is the run the tests need,
not the pilot: the outputs go to a temporary directory and are not kept.

Checked: one ``results.csv`` row per combination with cohort size, question
count and commit; per-question outputs stored as run files whose items carry
composition UID and entry path within the question's EHR; the protocol SHA
the run records is that of ``docs/eval/PILOT_PROTOCOL.md``; and the ground
truth is unreadable while any retrieval runs: an audit hook refuses every
open of the file until the last retrieval has returned, and records when it
was opened. All content is synthetic.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.contracts import LayeredContext, RetrievalRequest, Scope
from ehr_strata.contracts.eval import RunFile, read_results_csv, report_kind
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
from support.index_database import dsn_for, index_databases

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

EMBEDDER = HashingEmbedder()


class TruthGuard:
    """Refuses to open the ground truth while a retrieval runs; records each open."""

    def __init__(self, path: Path) -> None:
        self.path = os.path.realpath(path)
        self.retrieving = 0
        self.retrievals = 0
        self.opens_during_retrieval = 0
        self.opens_after: list[int] = []
        sys.addaudithook(self._hook)

    def _hook(self, event: str, args: tuple[Any, ...]) -> None:
        if event != "open" or not args or not isinstance(args[0], str | Path):
            return
        if os.path.realpath(args[0]) != self.path:
            return
        if self.retrieving:
            self.opens_during_retrieval += 1
            raise PermissionError("the ground truth is unreadable during retrieval")
        self.opens_after.append(self.retrievals)

    def close(self) -> None:
        self.path = "\0closed"


class Guarded:
    """A retriever that marks the time it runs for the guard."""

    def __init__(self, inner: Any, guard: TruthGuard) -> None:
        self.inner = inner
        self.guard = guard
        self.mode = inner.mode

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        self.guard.retrieving += 1
        try:
            result: LayeredContext = await self.inner.retrieve(req, scope)
            return result
        finally:
            self.guard.retrieving -= 1
            self.guard.retrievals += 1


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return out.stdout.strip()


def _clean_repo(root: Path, repo_root: Path) -> Path:
    """A clean repository: the protocol in one commit, then a code commit after it."""
    (root / "docs/eval").mkdir(parents=True)
    (root / harness.PILOT_PROTOCOL).write_bytes((repo_root / harness.PILOT_PROTOCOL).read_bytes())
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "protocol")
    (root / "harness.txt").write_text("harness\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "harness")
    return root


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


async def test_the_harness_runs_every_arm_over_ci50(
    client: OpenEhrClient, index_dsn: str, repo_root: Path, tmp_path: Path
) -> None:
    recipe = load_recipe(repo_root / "cohorts/ci50.yaml")
    templates_dir = repo_root / "third_party/ckm/templates"
    manifest = await build_cohort(client, recipe, template_directory=templates_dir)
    generated = await generate_for_cohort(
        client,
        manifest,
        recipe,
        templates=load_templates(repo_root / "eval/question_templates.yaml"),
        template_directory=templates_dir,
    )
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    questions_path = inputs / "development_questions.json"
    truth_path = inputs / "development_truth.json"
    load_path = inputs / "load_manifest.json"
    questions_path.write_text(generated.development.questions.model_dump_json(), "utf-8")
    truth_path.write_text(generated.development.truth.model_dump_json(), "utf-8")
    load_path.write_text(manifest.load.model_dump_json(), "utf-8")
    repo = _clean_repo(tmp_path / "repo", repo_root)
    rules = load_rules()

    async with index_databases(index_dsn, EMBEDDER) as make:
        database = await make()
        login = f"strata_test_reader_t2_{secrets.token_hex(6)}"
        password = secrets.token_urlsafe(18)
        statement = await database.admin.fetchval(
            "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L IN ROLE %I', "
            "$1::text, $2::text, $3::text)",
            login,
            password,
            migrations.ROLE_READER_T2,
        )
        await database.admin.execute(statement)
        writer = await database.open()
        reader = await PostgresIndexStore.connect(database.reader_dsn, min_size=1, max_size=4)
        reader_t2 = await PostgresIndexStore.connect(
            dsn_for(index_dsn, database.name, user=login, password=password),
            min_size=1,
            max_size=4,
        )
        guard = TruthGuard(truth_path)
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
            out = tmp_path / "out"
            rows = await harness.run_harness(
                repo,
                {arm: Guarded(r, guard) for arm, r in retrievers.items()},
                questions=questions_path,
                ground_truth=truth_path,
                load_manifest=load_path,
                out_dir=out,
                tier_source=reader_t2,
            )
        finally:
            guard.close()
            await reader_t2.close()
            await reader.close()
            await writer.close()
            await database.admin.execute(
                await database.admin.fetchval("SELECT format('DROP OWNED BY %I', $1::text)", login)
            )
            await database.admin.execute(
                await database.admin.fetchval("SELECT format('DROP ROLE %I', $1::text)", login)
            )

    questions = generated.development.questions
    combos = harness.combinations(set(retrievers))
    assert guard.opens_during_retrieval == 0
    assert guard.opens_after, "the ground truth was never read for scoring"
    assert min(guard.opens_after) == guard.retrievals == len(combos) * len(questions.questions)

    with (out / "results.csv").open(encoding="utf-8") as handle:
        stored = read_results_csv(handle)
    assert stored == rows
    assert [(r.mode, r.ablation) for r in rows] == combos
    commit = _git(repo, "rev-parse", "HEAD")
    protocol_sha = hashlib.sha256((repo_root / harness.PILOT_PROTOCOL).read_bytes()).hexdigest()
    for row in rows:
        assert row.run_kind == "pilot"
        assert row.split == "development"
        assert row.cohort_size == recipe.size == 50
        assert row.question_count == len(questions.questions)
        assert row.commit == commit
        assert row.protocol_sha256 == protocol_sha
        assert row.k == harness.PILOT_K
    print({(r.mode, r.ablation): round(r.ndcg_at_k, 3) for r in rows})
    assert report_kind(rows, claim="pilot", question_sets=[questions]) == "pilot"
    assert {r.tier2_included for r in rows} == {True}

    ehr_of = {
        q.question_id: manifest.load.patients[q.patient_generator_id] for q in questions.questions
    }
    uids = {e.composition_uid for e in manifest.load.compositions.values()}
    for arm, ablation in combos:
        path = out / "runs" / "pilot" / f"{arm}__{ablation}.json"
        run = RunFile.model_validate_json(path.read_text(encoding="utf-8"))
        assert run.protocol.sha256 == protocol_sha
        assert run.protocol.commit == _git(repo, "rev-list", "--max-parents=0", "HEAD")
        assert len(run.questions) == len(questions.questions)
        for q in run.questions:
            for item in q.items:
                assert item.ehr_id == ehr_of[q.question_id]
                assert item.composition_uid in uids
                assert item.entry_path.startswith("/")
                if ablation == "no_tier2":
                    assert not item.tier2
