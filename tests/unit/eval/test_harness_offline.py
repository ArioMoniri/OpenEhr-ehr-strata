"""The evaluation harness without services (issue 49).

The modes are the test doubles of ``support.fake_retriever`` over its
standard corpus: what is checked here is the harness, not the modes. The
real modes over a cohort in EHRbase are in
``tests/integration/test_harness.py``. Every name and text is synthetic.
"""

from __future__ import annotations

import csv
import hashlib
import subprocess
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.contracts import (
    LayeredContext,
    QuantityPredicate,
    RetrievalRequest,
    Scope,
    StructuredFilter,
    Tier,
)
from ehr_strata.contracts.eval import (
    CohortRef,
    GroundTruth,
    Judgement,
    ManifestEntry,
    Question,
    QuestionSet,
    RunFile,
    read_results_csv,
    report_kind,
)
from ehr_strata.contracts.links import EntryRef
from ehr_strata.data.loader import LoadManifest
from ehr_strata.eval import harness
from support.fake_retriever import (
    EHR_B,
    TROPONIN,
    FakeFlatAqlRetriever,
    FakeFlatRetriever,
    FakeTieredRetriever,
    standard_corpus,
)
from support.index_examples import AS_OF, EHR_A, versioned_object_id

pytestmark = pytest.mark.anyio

CORPUS = standard_corpus()
COHORT = CohortRef(recipe="unit", seed=1, size=2)
FILTER = StructuredFilter(
    quantity=QuantityPredicate(code=TROPONIN, operator=">", magnitude=40.0, units="ng/L")
)


def _questions(split: str = "development") -> QuestionSet:
    return QuestionSet.build(
        split,  # type: ignore[arg-type]
        COHORT,
        [
            Question(
                question_id="q1",
                question_type="pain",
                patient_generator_id="pA",
                text="chest pain",
                as_of=AS_OF,
            ),
            Question(
                question_id="q2",
                question_type="troponin",
                patient_generator_id="pA",
                text="troponin chest pain",
                as_of=AS_OF,
                filters=(FILTER,),
            ),
        ],
    )


def _load() -> LoadManifest:
    compositions = {
        f"c{r.record_id[:6]}": ManifestEntry(
            ehr_id=r.provenance.ehr_id, composition_uid=r.provenance.composition_uid
        )
        for r in CORPUS.records
    }
    return LoadManifest(
        cohort=COHORT, patients={"pA": EHR_A, "pB": EHR_B}, compositions=compositions
    )


def _gid(n: int, load: LoadManifest) -> str:
    uid_prefix = versioned_object_id(n)
    return next(g for g, e in load.compositions.items() if e.composition_uid.startswith(uid_prefix))


def _truth(questions: QuestionSet, load: LoadManifest) -> GroundTruth:
    path = CORPUS.records[0].provenance.entry_path
    return GroundTruth.build(
        COHORT,
        questions.content_sha256,
        [
            Judgement(question_id="q1", generator_id=_gid(1, load), entry_path=path, grade=3),
            Judgement(question_id="q1", generator_id=_gid(7, load), entry_path=path, grade=2),
            Judgement(question_id="q2", generator_id=_gid(1, load), entry_path=path, grade=3),
        ],
    )


@dataclass
class Recording:
    """Wraps a retriever and keeps every request and scope it was given."""

    inner: Any
    calls: list[tuple[RetrievalRequest, Scope]]

    @property
    def mode(self) -> Any:
        return self.inner.mode

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        self.calls.append((req, scope))
        result: LayeredContext = await self.inner.retrieve(req, scope)
        return result


def _retrievers(calls: list[tuple[RetrievalRequest, Scope]]) -> dict[str, Any]:
    return {
        "tiered": Recording(FakeTieredRetriever(CORPUS), calls),
        "flat_vector": Recording(FakeFlatRetriever(CORPUS), calls),
        "flat_aql": Recording(
            FakeFlatAqlRetriever(CORPUS, rules_version="test-0", as_of=AS_OF), calls
        ),
    }


class Tier2Records:
    """The index's Tier 2 assignment of the corpus, as a store with the scope reads it."""

    tier2_scope = True

    async def iter_records(
        self, *, ehr_id: UUID | None = None, tier: Tier | None = None, batch_size: int = 500
    ) -> AsyncIterator[Any]:
        for record in CORPUS.records:
            tiers = CORPUS.assignments[record.record_id].tiers
            if (ehr_id is None or record.provenance.ehr_id == ehr_id) and (
                tier is None or tier in tiers
            ):
                yield _Stored(record)


@dataclass
class _Stored:
    record: Any


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, repo_root: Path) -> Path:
    """A clean git repository holding a copy of the pilot protocol, committed."""
    root = tmp_path / "repo"
    (root / "docs/eval").mkdir(parents=True)
    (root / harness.PILOT_PROTOCOL).write_bytes((repo_root / harness.PILOT_PROTOCOL).read_bytes())
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "protocol")
    (root / "code.txt").write_text("code\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "code")
    return root


# The pilot protocol ---------------------------------------------------------------


def test_the_pilot_protocol_exists_and_states_what_the_owner_decided(repo_root: Path) -> None:
    text = (repo_root / harness.PILOT_PROTOCOL).read_text(encoding="utf-8")
    assert f"Version: {harness.PILOT_PROTOCOL_VERSION}" in text
    for arm in ("tiered", "flat_vector", "flat_aql", "flat_aql_order"):
        assert f"`{arm}`" in text
    for ablation in ("no_links", "no_time", "no_tier2"):
        assert f"`{ablation}`" in text
    for metric in ("Recall@k", "Precision@k", "nDCG@k", "MRR"):
        assert metric in text
    assert f"k = {harness.PILOT_K}" in text
    assert "ci50" in text
    assert "development split only" in text
    assert "No tuning" in text
    assert "preliminary" in text
    assert "not the evaluation" in text
    assert "reported whatever they show" in text


def test_the_harness_defaults_are_the_protocol_s() -> None:
    assert harness.PILOT_K == harness.PILOT_K_PER_TIER * 3
    assert harness.REQUIRED_ARMS == ("tiered", "flat_vector", "flat_aql")


# Commit and protocol ------------------------------------------------------------------


def test_a_clean_tree_gives_its_commit(repo: Path) -> None:
    assert harness.clean_commit(repo) == _git(repo, "rev-parse", "HEAD")


def test_a_dirty_working_tree_is_refused(repo: Path) -> None:
    (repo / "code.txt").write_text("changed\n")
    with pytest.raises(harness.DirtyTreeError):
        harness.clean_commit(repo)


def test_an_untracked_file_makes_the_tree_dirty(repo: Path) -> None:
    (repo / "stray.txt").write_text("x\n")
    with pytest.raises(harness.DirtyTreeError):
        harness.clean_commit(repo)


def test_the_protocol_ref_holds_the_sha_of_the_committed_file(repo: Path) -> None:
    commit = harness.clean_commit(repo)
    ref = harness.protocol_ref(repo, harness.PILOT_PROTOCOL, harness.PILOT_PROTOCOL_VERSION, commit)
    data = (repo / harness.PILOT_PROTOCOL).read_bytes()
    assert ref.sha256 == hashlib.sha256(data).hexdigest()
    assert ref.commit == _git(repo, "log", "-1", "--format=%H", "--", str(harness.PILOT_PROTOCOL))
    assert ref.commit != commit
    assert ref.version == harness.PILOT_PROTOCOL_VERSION


def test_a_protocol_that_was_never_committed_is_refused(repo: Path) -> None:
    (repo / "docs/eval/OTHER.md").write_text("draft\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "other")
    (repo / "docs/eval/OTHER.md").unlink()
    _git(repo, "commit", "-qam", "gone")
    with pytest.raises(ValueError, match="protocol"):
        harness.protocol_ref(repo, Path("docs/eval/OTHER.md"), "x", harness.clean_commit(repo))


# Combinations -------------------------------------------------------------------------


def test_every_arm_and_the_three_ablations_are_combined() -> None:
    assert harness.combinations({"tiered", "flat_vector", "flat_aql"}) == [
        ("tiered", "none"),
        ("tiered", "no_links"),
        ("tiered", "no_time"),
        ("tiered", "no_tier2"),
        ("flat_vector", "none"),
        ("flat_aql", "none"),
    ]


def test_the_pure_aql_order_arm_runs_when_it_is_given() -> None:
    combos = harness.combinations({"tiered", "flat_vector", "flat_aql", "flat_aql_order"})
    assert combos[-1] == ("flat_aql_order", "none")


def test_a_missing_required_arm_is_refused() -> None:
    with pytest.raises(ValueError, match="flat_vector"):
        harness.combinations({"tiered", "flat_aql"})


# Retrieval ----------------------------------------------------------------------------


def _protocol(repo: Path) -> Any:
    commit = harness.clean_commit(repo)
    ref = harness.protocol_ref(repo, harness.PILOT_PROTOCOL, harness.PILOT_PROTOCOL_VERSION, commit)
    return ref, commit


async def _run(
    repo: Path, out: Path, calls: list[tuple[RetrievalRequest, Scope]], **kw: Any
) -> list[RunFile]:
    ref, commit = _protocol(repo)
    return await harness.run_retrieval(
        _retrievers(calls),
        kw.pop("questions", _questions()),
        _load().eval_view(),
        run_kind="pilot",
        protocol=ref,
        commit=commit,
        out_dir=out,
        **kw,
    )


async def test_a_pilot_on_the_evaluation_split_is_refused_before_any_retrieval(
    repo: Path, tmp_path: Path
) -> None:
    calls: list[tuple[RetrievalRequest, Scope]] = []
    with pytest.raises(ValueError, match="development"):
        await _run(repo, tmp_path / "out", calls, questions=_questions("evaluation"))
    assert calls == []


async def test_one_run_per_combination_is_written_with_every_question(
    repo: Path, tmp_path: Path
) -> None:
    calls: list[tuple[RetrievalRequest, Scope]] = []
    out = tmp_path / "out"
    runs = await _run(repo, out, calls)
    assert [(r.arm, r.ablation) for r in runs] == harness.combinations(
        {"tiered", "flat_vector", "flat_aql"}
    )
    for run in runs:
        assert run.k == harness.PILOT_K
        assert run.split == "development"
        assert [q.question_id for q in run.questions] == ["q1", "q2"]
        stored = out / "runs" / "pilot" / f"{run.arm}__{run.ablation}.json"
        assert RunFile.model_validate_json(stored.read_text(encoding="utf-8")) == run
        for q in run.questions:
            for item in q.items:
                assert item.composition_uid and item.entry_path.startswith("/")
    assert len(calls) == 6 * 2


async def test_requests_carry_the_question_s_filters_as_numbers_and_its_ablation(
    repo: Path, tmp_path: Path
) -> None:
    calls: list[tuple[RetrievalRequest, Scope]] = []
    await _run(repo, tmp_path / "out", calls)
    for req, scope in calls:
        assert req.ehr_id == EHR_A
        assert scope.ehr_ids == frozenset({EHR_A})
        assert req.as_of == AS_OF
        assert req.k_per_tier == harness.PILOT_K_PER_TIER
        if req.question.startswith("troponin"):
            (f,) = req.filters
            assert f.quantity is not None
            assert isinstance(f.quantity.magnitude, float)
            assert f.quantity.magnitude == 40.0
    ablations = sorted(tuple(sorted(r.ablations)) for r, _ in calls if r.mode == "tiered")
    assert ablations == sorted([(), ("no_links",), ("no_time",), ("no_tier2",)] * 2)


async def test_tier2_is_in_the_scope_only_with_the_tier2_scope(repo: Path, tmp_path: Path) -> None:
    calls: list[tuple[RetrievalRequest, Scope]] = []
    runs = await _run(repo, tmp_path / "with", calls, tier2_scope=True)
    assert {2 in s.tiers for _, s in calls} == {True}
    assert {r.tier2_included for r in runs} == {True}
    calls.clear()
    runs = await _run(repo, tmp_path / "without", calls, tier2_scope=False)
    assert {2 in s.tiers for _, s in calls} == {False}
    assert {r.tier2_included for r in runs} == {False}
    assert not any(i.tier2 for r in runs for q in r.questions for i in q.items)


async def test_a_dirty_commit_cannot_be_named(repo: Path, tmp_path: Path) -> None:
    ref, _ = _protocol(repo)
    with pytest.raises(ValueError):
        await harness.run_retrieval(
            _retrievers([]),
            _questions(),
            _load().eval_view(),
            run_kind="pilot",
            protocol=ref,
            commit="dirty",
            out_dir=tmp_path / "out",
        )


# Scoring ------------------------------------------------------------------------------


async def test_scoring_gives_one_row_per_run_with_cohort_questions_and_commit(
    repo: Path, tmp_path: Path
) -> None:
    runs = await _run(repo, tmp_path / "out", [])
    load = _load()
    questions = _questions()
    rows = await harness.score_runs(
        runs, questions, _truth(questions, load), load, tier_source=Tier2Records()
    )
    assert len(rows) == len(runs)
    commit = harness.clean_commit(repo)
    for row, run in zip(rows, runs, strict=True):
        assert (row.mode, row.ablation) == (run.arm, run.ablation)
        assert row.cohort_size == COHORT.size
        assert row.question_count == 2
        assert row.commit == commit
        assert row.run_kind == "pilot"
        assert row.relevance_source == "ground_truth"


async def test_ground_truth_naming_a_filler_entry_is_refused(repo: Path, tmp_path: Path) -> None:
    runs = await _run(repo, tmp_path / "out", [])
    load = _load()
    first = CORPUS.records[0].provenance
    filler = load.model_copy(
        update={
            "filler_entries": (
                EntryRef(
                    versioned_object_id=first.composition_uid.split("::", 1)[0],
                    entry_path=first.entry_path,
                ),
            )
        }
    )
    questions = _questions()
    with pytest.raises(ValueError, match="filler"):
        await harness.score_runs(
            runs, questions, _truth(questions, filler), filler, tier_source=Tier2Records()
        )


def _write(path: Path, model: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(model.model_dump_json(), encoding="utf-8")
    return path


async def test_one_call_runs_everything_and_writes_results_csv(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    load = _load()
    questions = _questions()
    files = tmp_path / "inputs"
    q_path = _write(files / "questions.json", questions)
    t_path = _write(files / "truth.json", _truth(questions, load))
    m_path = _write(files / "load.json", load)
    events: list[str] = []
    real_read = harness.read_ground_truth

    def watched(path: Path) -> GroundTruth:
        events.append("truth")
        return real_read(path)

    monkeypatch.setattr(harness, "read_ground_truth", watched)

    class Watch(Recording):
        async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
            events.append("retrieve")
            return await super().retrieve(req, scope)

    retrievers = {arm: Watch(r.inner, []) for arm, r in _retrievers([]).items()}
    out = tmp_path / "out"
    rows = await harness.run_harness(
        repo,
        retrievers,
        questions=q_path,
        ground_truth=t_path,
        load_manifest=m_path,
        out_dir=out,
        tier_source=Tier2Records(),
    )
    assert events.index("truth") > max(i for i, e in enumerate(events) if e == "retrieve")
    with (out / "results.csv").open(encoding="utf-8") as handle:
        assert read_results_csv(handle) == rows
    with (out / "results.csv").open(encoding="utf-8") as handle:
        assert len(list(csv.reader(handle))) == 1 + 6


async def test_a_dirty_tree_is_refused_before_anything_runs(repo: Path, tmp_path: Path) -> None:
    (repo / "code.txt").write_text("changed\n")
    calls: list[tuple[RetrievalRequest, Scope]] = []
    with pytest.raises(harness.DirtyTreeError):
        await harness.run_harness(
            repo,
            _retrievers(calls),
            questions=tmp_path / "missing.json",
            ground_truth=tmp_path / "missing.json",
            load_manifest=tmp_path / "missing.json",
            out_dir=tmp_path / "out",
            tier_source=Tier2Records(),
        )
    assert calls == []


def test_the_command_needs_the_index_dsns_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("STRATA_INDEX_READER_DSN", raising=False)
    monkeypatch.delenv("STRATA_INDEX_READER_T2_DSN", raising=False)
    argv = ["--questions", "q", "--ground-truth", "t", "--load-manifest", "m"]
    argv += ["--out", str(tmp_path), "--ehrbase-url", "http://127.0.0.1:1/ehrbase"]
    assert harness.main(argv) == 2
    assert "STRATA_INDEX_READER_DSN" in capsys.readouterr().err


# Review of PR 131: the guards each have a test of their own --------------------------


def _key(n: int) -> tuple[str, str]:
    record = CORPUS.records[n - 1]
    return (record.provenance.composition_uid, record.provenance.entry_path)


async def test_the_excluded_keys_are_exactly_the_tier2_entries_retrieved_or_not() -> None:
    keys = await harness._tier2_keys(Tier2Records(), {EHR_A})
    assert keys == frozenset({_key(7)})
    both = await harness._tier2_keys(Tier2Records(), {EHR_A, EHR_B})
    assert both == frozenset({_key(7), _key(8)})


async def test_without_the_tier2_scope_a_tier2_entry_never_retrieved_leaves_the_relevant_set(
    repo: Path, tmp_path: Path
) -> None:
    runs = await _run(repo, tmp_path / "out", [], tier2_scope=False)
    load = _load()
    questions = _questions()
    rows = await harness.score_runs(
        runs, questions, _truth(questions, load), load, tier_source=Tier2Records()
    )
    retrieved = {(i.composition_uid, i.entry_path) for q in runs[0].questions for i in q.items}
    assert _key(7) not in retrieved and _key(1) in retrieved
    assert rows[0].recall_at_k == 1.0


async def test_the_tier2_assignment_is_read_only_with_the_tier2_scope() -> None:
    class NoScope(Tier2Records):
        tier2_scope = False

    with pytest.raises(ValueError, match="Tier 2 scope"):
        await harness._tier2_keys(NoScope(), {EHR_A})


async def test_an_index_version_that_changes_during_a_run_is_refused(
    repo: Path, tmp_path: Path
) -> None:
    class Drifting(Recording):
        async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
            ctx = await super().retrieve(req, scope)
            moved = ctx.index_version.model_copy(update={"rules_version": f"v{len(self.calls)}"})
            return ctx.model_copy(update={"index_version": moved})

    calls: list[tuple[RetrievalRequest, Scope]] = []
    retrievers = _retrievers(calls)
    retrievers["tiered"] = Drifting(FakeTieredRetriever(CORPUS), calls)
    ref, commit = _protocol(repo)
    with pytest.raises(ValueError, match="index version"):
        await harness.run_retrieval(
            retrievers,
            _questions(),
            _load().eval_view(),
            run_kind="pilot",
            protocol=ref,
            commit=commit,
            out_dir=tmp_path / "out",
        )


async def test_a_manifest_of_another_cohort_is_refused_before_any_retrieval(
    repo: Path, tmp_path: Path
) -> None:
    calls: list[tuple[RetrievalRequest, Scope]] = []
    ref, commit = _protocol(repo)
    other = _load().model_copy(update={"cohort": CohortRef(recipe="other", seed=1, size=2)})
    with pytest.raises(ValueError, match="cohort"):
        await harness.run_retrieval(
            _retrievers(calls),
            _questions(),
            other.eval_view(),
            run_kind="pilot",
            protocol=ref,
            commit=commit,
            out_dir=tmp_path / "out",
        )
    assert calls == []


@pytest.mark.parametrize(
    "commit", ["a" * 39, "a" * 41, "A" * 40, "g" * 40, " " + "a" * 40, "a" * 40 + "\n"]
)
async def test_only_a_40_hex_commit_is_accepted_before_any_retrieval(
    repo: Path, tmp_path: Path, commit: str
) -> None:
    calls: list[tuple[RetrievalRequest, Scope]] = []
    ref, _ = _protocol(repo)
    with pytest.raises(ValueError, match="commit"):
        await harness.run_retrieval(
            _retrievers(calls),
            _questions(),
            _load().eval_view(),
            run_kind="pilot",
            protocol=ref,
            commit=commit,
            out_dir=tmp_path / "out",
        )
    assert calls == []


async def test_the_six_rows_make_one_pilot_report(repo: Path, tmp_path: Path) -> None:
    runs = await _run(repo, tmp_path / "out", [])
    load = _load()
    questions = _questions()
    rows = await harness.score_runs(
        runs, questions, _truth(questions, load), load, tier_source=Tier2Records()
    )
    assert len(rows) == 6
    assert report_kind(rows, claim="pilot", question_sets=[questions]) == "pilot"


async def test_no_tier2_is_scored_on_the_full_relevant_set(repo: Path, tmp_path: Path) -> None:
    runs = await _run(repo, tmp_path / "out", [])
    load = _load()
    questions = _questions()
    rows = await harness.score_runs(
        runs, questions, _truth(questions, load), load, tier_source=Tier2Records()
    )
    row = next(r for r in rows if r.ablation == "no_tier2")
    run = next(r for r in runs if r.ablation == "no_tier2")
    assert row.tier2_included is True
    assert not any(i.tier2 for q in run.questions for i in q.items)
    # q1: record 1 (grade 3) is returned, record 7 (Tier 2, grade 2) is a miss.
    assert row.recall_at_k == pytest.approx((1 / 2 + 1) / 2)
