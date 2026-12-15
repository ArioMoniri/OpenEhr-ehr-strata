"""The evaluation harness: every arm and ablation over one question set (issue 49).

One call, :func:`run_harness`, or one command,
``python -m ehr_strata.eval.harness``, runs every combination of
:func:`combinations` over a question set, stores the per-question outputs as
run files (``runs/<run_kind>/<arm>__<ablation>.json``, ``RunFile``), scores
them against the ground truth and writes ``results.csv``, one row per
combination (``docs/eval/FORMATS.md``).

What it guarantees:

* **A clean commit.** The working tree must be clean (:func:`clean_commit`,
  untracked files included): a run names the commit it was made from, and a
  dirty tree has none. The protocol file must be committed in that commit's
  history; the run records its version, commit and SHA-256
  (:func:`protocol_ref`).
* **The split.** A pilot runs on the development split only. It is refused
  here before any retrieval, and again by ``RunFile`` and ``ResultRow``.
* **Ground truth for scoring only.** :func:`run_retrieval` takes no ground
  truth; :func:`run_harness` reads it (:func:`read_ground_truth`) only after
  every retrieval has returned. Ground truth that names a filler entry of
  the loader's manifest is refused.
* **Tier 2 only with the Tier 2 scope.** The scope holds Tier 2 only when
  the run is made with ``tier2_scope``, and ``tier2_included`` records that
  scope only, so every combination shares it (ADR-0023, amendment for issue
  49). The ``no_tier2`` ablation never searches Tier 2 and is scored on the
  same relevant set as the full system: a Tier 2 entry it misses is a miss.
  Without the scope every run is marked ``tier2_included`` false and is
  scored without Tier 2; the judged entries the index assigns to Tier 2 are
  then read from a store with the scope (``tier_source``), keys only, after
  retrieval.
* **Provenance and numbers.** Every stored item carries its composition UID
  and entry path (``RunItem``); the question's structured filters are passed
  to the modes as they are, so numbers stay numbers.

The harness judges nothing clinically (project rule 4): it times, stores and
counts. The pilot it runs by default is the one ``docs/eval/PILOT_PROTOCOL.md``
fixes (pilot-2, on ci50); the second pilot, on ci50-v2, runs under
``docs/eval/PILOT_PROTOCOL_3.md`` (pilot-3) when that file and version are
passed. The evaluation protocol is issue 46.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import re
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol, get_args

from ehr_strata.contracts import RetrievalRequest, Retriever, Scope, Tier
from ehr_strata.contracts.eval import (
    ARM_MODE,
    AblationLabel,
    Arm,
    GroundTruth,
    Manifest,
    ProtocolRef,
    QuestionRun,
    QuestionSet,
    ResultRow,
    RunFile,
    RunKind,
    check_run_against,
    resolve_ground_truth,
    write_results_csv,
)
from ehr_strata.data.loader import LoadManifest
from ehr_strata.eval.metrics import result_row

__all__ = [
    "PILOT_3_PROTOCOL",
    "PILOT_3_PROTOCOL_VERSION",
    "PILOT_K",
    "PILOT_K_PER_TIER",
    "PILOT_PROTOCOL",
    "PILOT_PROTOCOL_VERSION",
    "REQUIRED_ARMS",
    "DirtyTreeError",
    "TierSource",
    "clean_commit",
    "combinations",
    "main",
    "protocol_ref",
    "read_ground_truth",
    "run_harness",
    "run_retrieval",
    "score_runs",
]

PILOT_PROTOCOL: Final = Path("docs/eval/PILOT_PROTOCOL.md")
"""The pilot protocol, relative to the repository root."""
PILOT_PROTOCOL_VERSION: Final = "pilot-2"
"""The version the pilot protocol states."""
PILOT_3_PROTOCOL: Final = Path("docs/eval/PILOT_PROTOCOL_3.md")
"""The protocol of the second pilot, on ci50-v2 (issue 138); pass it to :func:`run_harness`."""
PILOT_3_PROTOCOL_VERSION: Final = "pilot-3"
"""The version the pilot-3 protocol states."""
PILOT_K_PER_TIER: Final = 10
PILOT_K: Final = 3 * PILOT_K_PER_TIER
"""The total cut-off of ``ranked()``, the same for every arm."""

REQUIRED_ARMS: Final[tuple[Arm, ...]] = ("tiered", "flat_vector", "flat_aql")
"""Arms every run of the harness has. ``flat_aql_order`` runs when given (issue 108)."""
_OPTIONAL_ARMS: Final[tuple[Arm, ...]] = ("flat_aql_order",)
_TIERED_ABLATIONS: Final[tuple[AblationLabel, ...]] = ("none", "no_links", "no_time", "no_tier2")
_HEX40: Final = re.compile(r"[0-9a-f]{40}")


class DirtyTreeError(RuntimeError):
    """The working tree has changes: a run would name no commit."""


class TierSource(Protocol):
    """Reads the index's tier assignment; a store with the Tier 2 scope."""

    @property
    def tier2_scope(self) -> bool:
        """Whether the store may read Tier 2."""
        ...  # pragma: no cover

    def iter_records(
        self, *, ehr_id: Any = None, tier: Tier | None = None, batch_size: int = 500
    ) -> AsyncIterator[Any]:
        """Yield stored records (each with a ``record``) of ``ehr_id`` in ``tier``."""
        ...  # pragma: no cover


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return out.stdout.strip()


def clean_commit(repo: Path) -> str:
    """Return the commit ``repo`` is at; refuse a working tree with any change.

    Raises:
        DirtyTreeError: if a tracked file is changed or an untracked file is
            present (ignored files do not count).
    """
    status = _git(repo, "status", "--porcelain", "--untracked-files=all")
    if status:
        raise DirtyTreeError(f"the working tree of {repo} is not clean; commit or remove changes")
    return _git(repo, "rev-parse", "HEAD")


def protocol_ref(repo: Path, path: Path, version: str, commit: str) -> ProtocolRef:
    """Return the reference to the protocol at ``path`` as committed in ``commit``.

    The protocol's commit is the last one that changed the file; it must be
    ``commit`` or one of its ancestors, and the file must exist in
    ``commit``. The SHA-256 is of the file's bytes in ``commit``.

    Raises:
        ValueError: if the protocol is not in ``commit``.
    """
    spec = f"{commit}:{path.as_posix()}"
    found = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", spec], capture_output=True, check=False
    )
    if found.returncode != 0:
        raise ValueError(f"the protocol {path} is not committed in {commit}")
    protocol_commit = _git(repo, "log", "-1", "--format=%H", commit, "--", path.as_posix())
    data = subprocess.run(
        ["git", "-C", str(repo), "show", spec], capture_output=True, check=True
    ).stdout
    return ProtocolRef(
        version=version, commit=protocol_commit, sha256=hashlib.sha256(data).hexdigest()
    )


def combinations(arms: Collection[str]) -> list[tuple[Arm, AblationLabel]]:
    """Return the arm and ablation of every run, in order, for the arms given.

    The tiered arm runs in full and under each of the three ablations; each
    other arm in full.

    Raises:
        ValueError: if a required arm is missing or an arm is unknown.
    """
    unknown = sorted(set(arms) - set(get_args(Arm)))
    if unknown:
        raise ValueError(f"unknown arms: {unknown}")
    missing = [a for a in REQUIRED_ARMS if a not in arms]
    if missing:
        raise ValueError(f"the harness needs every required arm; missing: {missing}")
    combos: list[tuple[Arm, AblationLabel]] = [("tiered", a) for a in _TIERED_ABLATIONS]
    combos += [(a, "none") for a in (*REQUIRED_ARMS[1:], *_OPTIONAL_ARMS) if a in arms]
    return combos


def _request(question: Any, ehr_id: Any, arm: Arm, ablation: str, k_per_tier: int) -> Any:
    ablations: frozenset[Any] = frozenset() if ablation == "none" else frozenset({ablation})
    return RetrievalRequest(
        ehr_id=ehr_id,
        question=question.text,
        mode=ARM_MODE[arm],
        filters=question.filters,
        k_per_tier=k_per_tier,
        as_of=question.as_of,
        ablations=ablations,
    )


async def run_retrieval(
    retrievers: Mapping[str, Retriever],
    questions: QuestionSet,
    manifest: Manifest,
    *,
    run_kind: RunKind,
    protocol: ProtocolRef,
    commit: str,
    out_dir: Path,
    k: int = PILOT_K,
    k_per_tier: int = PILOT_K_PER_TIER,
    tier2_scope: bool = True,
) -> list[RunFile]:
    """Run every combination over ``questions`` and store each run file under ``out_dir``.

    No ground truth is taken or read. Each question is asked of its own
    patient's EHR (from ``manifest``) at its ``as_of``, with its filters.

    Raises:
        ValueError: if a pilot is asked on the evaluation split (or a final
            run on the development split), the set is empty, ``commit`` is
            not a commit hash, an arm is missing, or a mode answers with
            another index version within one run.
    """
    expected = "development" if run_kind == "pilot" else "evaluation"
    if questions.split != expected:
        raise ValueError(f"a {run_kind} run is on the {expected} split, not {questions.split!r}")
    if _HEX40.fullmatch(commit) is None:
        raise ValueError(f"commit {commit!r} is not a clean commit hash")
    if not questions.questions:
        raise ValueError("the question set is empty")
    if questions.cohort != manifest.cohort:
        raise ValueError("the manifest is of another cohort than the question set")
    combos = combinations(set(retrievers))
    tiers: frozenset[Tier] = frozenset({0, 1, 2}) if tier2_scope else frozenset({0, 1})
    runs: list[RunFile] = []
    folder = out_dir / "runs" / run_kind
    folder.mkdir(parents=True, exist_ok=True)
    for arm, ablation in combos:
        retriever = retrievers[arm]
        outputs: list[QuestionRun] = []
        for question in questions.questions:
            ehr_id = manifest.patients[question.patient_generator_id]
            req = _request(question, ehr_id, arm, ablation, k_per_tier)
            start = time.perf_counter()
            ctx = await retriever.retrieve(req, Scope(tiers=tiers, ehr_ids=frozenset({ehr_id})))
            latency = (time.perf_counter() - start) * 1000.0
            outputs.append(
                QuestionRun.from_context(question.question_id, ctx, k=k, latency_ms=latency)
            )
        versions = {o.index_version for o in outputs}
        if len(versions) != 1:
            raise ValueError(f"{arm}/{ablation}: the index version changed during the run")
        run = RunFile(
            run_kind=run_kind,
            arm=arm,
            ablation=ablation,
            protocol=protocol,
            commit=commit,
            question_set_sha256=questions.content_sha256,
            split=questions.split,
            cohort=questions.cohort,
            k=k,
            index_version=outputs[0].index_version,
            tier2_included=tier2_scope,
            questions=tuple(outputs),
        )
        check_run_against(run, questions)
        (folder / f"{arm}__{ablation}.json").write_text(
            run.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        runs.append(run)
    return runs


def read_ground_truth(path: Path) -> GroundTruth:
    """Read and validate a ground-truth file. Called only for scoring."""
    return GroundTruth.model_validate_json(path.read_text(encoding="utf-8"))


def _check_no_filler(truth: GroundTruth, load: LoadManifest) -> None:
    filler = {(str(r.versioned_object_id), r.entry_path) for r in load.filler_entries}
    for j in truth.judgements:
        uid = load.compositions[j.generator_id].composition_uid
        if (uid.split("::", 1)[0], j.entry_path) in filler:
            raise ValueError(f"{j.question_id} judges a filler entry; filler is never relevant")


async def _tier2_keys(source: TierSource, ehr_ids: Collection[Any]) -> frozenset[Hashable]:
    if not source.tier2_scope:
        raise ValueError("the Tier 2 assignment is read only by a store with the Tier 2 scope")
    keys: set[Hashable] = set()
    for ehr_id in sorted(ehr_ids, key=str):
        async for stored in source.iter_records(ehr_id=ehr_id, tier=2):
            provenance = stored.record.provenance
            keys.add((provenance.composition_uid, provenance.entry_path))
    return frozenset(keys)


async def score_runs(
    runs: Sequence[RunFile],
    questions: QuestionSet,
    truth: GroundTruth,
    load: LoadManifest,
    *,
    tier_source: TierSource | None,
) -> list[ResultRow]:
    """Score stored runs against the ground truth: one ``results.csv`` row per run.

    Raises:
        ValueError: if a run is not over ``questions``, the ground truth is
            of another set or cohort, it names a filler entry, or a run
            without Tier 2 has no ``tier_source`` with the Tier 2 scope.
    """
    _check_no_filler(truth, load)
    grades: dict[str, Mapping[Hashable, int]] = {}
    for question_id, graded in resolve_ground_truth(truth, questions, load.eval_view()).items():
        grades[question_id] = {key: grade for key, grade in graded.items()}
    keys: frozenset[Hashable] | None = None
    if any(not run.tier2_included for run in runs):
        if tier_source is None:
            raise ValueError("a run without Tier 2 is scored with the index's tier assignment")
        ehrs = {load.patients[q.patient_generator_id] for q in questions.questions}
        keys = await _tier2_keys(tier_source, ehrs)
    rows = []
    for run in runs:
        check_run_against(run, questions)
        rows.append(
            result_row(
                run,
                grades,
                relevance_source="ground_truth",
                ground_truth_sha256=truth.content_sha256,
                tier2_keys=None if run.tier2_included else keys,
            )
        )
    return rows


async def run_harness(
    repo: Path,
    retrievers: Mapping[str, Retriever],
    *,
    questions: Path,
    ground_truth: Path,
    load_manifest: Path,
    out_dir: Path,
    tier_source: TierSource | None,
    run_kind: RunKind = "pilot",
    protocol: Path = PILOT_PROTOCOL,
    protocol_version: str = PILOT_PROTOCOL_VERSION,
    k: int = PILOT_K,
    k_per_tier: int = PILOT_K_PER_TIER,
    tier2_scope: bool = True,
) -> list[ResultRow]:
    """Run every combination, then score, then write ``out_dir/results.csv``.

    The tree of ``repo`` is checked first, before any file is read. The
    ground truth is read after the last retrieval has returned.

    Args:
        repo: the repository the run is made from; clean.
        retrievers: one retriever per arm; every required arm.
        questions: the question set file.
        ground_truth: its ground-truth file; read only for scoring.
        load_manifest: the loader's manifest of the cohort (``LoadManifest``).
        out_dir: where the run files and ``results.csv`` go; not committed.
        tier_source: a store with the Tier 2 scope, for scoring runs without Tier 2.
        run_kind: ``pilot`` by default.
        protocol: the protocol file, relative to ``repo``.
        protocol_version: the version it states.
        k: total cut-off.
        k_per_tier: items per tier asked of each mode.
        tier2_scope: whether the runs are made with the Tier 2 scope.

    Raises:
        DirtyTreeError: if the tree is not clean.
        ValueError: as :func:`protocol_ref`, :func:`run_retrieval` and
            :func:`score_runs` raise.
    """
    commit = clean_commit(repo)
    ref = protocol_ref(repo, protocol, protocol_version, commit)
    qs = QuestionSet.model_validate_json(questions.read_text(encoding="utf-8"))
    load = LoadManifest.model_validate_json(load_manifest.read_text(encoding="utf-8"))
    runs = await run_retrieval(
        retrievers,
        qs,
        load.eval_view(),
        run_kind=run_kind,
        protocol=ref,
        commit=commit,
        out_dir=out_dir,
        k=k,
        k_per_tier=k_per_tier,
        tier2_scope=tier2_scope,
    )
    truth = read_ground_truth(ground_truth)
    rows = await score_runs(runs, qs, truth, load, tier_source=tier_source)
    with (out_dir / "results.csv").open("w", encoding="utf-8", newline="") as handle:
        write_results_csv(rows, handle)
    return rows


# Command line -------------------------------------------------------------------------


@dataclass(frozen=True)
class _Arguments:
    repo: Path
    questions: Path
    ground_truth: Path
    load_manifest: Path
    out: Path
    ehrbase_url: str
    embedder: str


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ehr_strata.eval.harness",
        description=(
            "Run every arm and ablation of the pilot protocol over a development question "
            "set and write results.csv. The index DSNs are read from STRATA_INDEX_READER_DSN "
            "(strata_reader) and STRATA_INDEX_READER_T2_DSN (strata_reader_t2)."
        ),
    )
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--questions", type=Path, required=True)
    parser.add_argument("--ground-truth", type=Path, required=True)
    parser.add_argument("--load-manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ehrbase-url", required=True)
    parser.add_argument("--embedder", default="hashing")
    return parser


def _arguments(argv: Sequence[str] | None) -> _Arguments:
    ns = _parser().parse_args(argv)
    return _Arguments(
        repo=ns.repo,
        questions=ns.questions,
        ground_truth=ns.ground_truth,
        load_manifest=ns.load_manifest,
        out=ns.out,
        ehrbase_url=ns.ehrbase_url,
        embedder=ns.embedder,
    )


async def _run_against_services(
    args: _Arguments, reader_dsn: str, reader_t2_dsn: str
) -> list[ResultRow]:  # pragma: no cover - wiring, exercised by tests/integration
    from ehr_strata.embed import get_embedder
    from ehr_strata.index.store import PostgresIndexStore
    from ehr_strata.openehr import OpenEhrClient
    from ehr_strata.retrieval.flat_aql import FlatAqlRetriever, RuleTiering
    from ehr_strata.retrieval.flat_vector import FlatVectorRetriever
    from ehr_strata.retrieval.tiered import TieredRetriever
    from ehr_strata.tiers import load_rules

    embedder = get_embedder(args.embedder)
    async with (
        OpenEhrClient(args.ehrbase_url) as client,
        await PostgresIndexStore.connect(reader_dsn) as reader,
        await PostgresIndexStore.connect(reader_t2_dsn) as reader_t2,
    ):
        meta = await reader.meta()
        if meta.as_of is None:
            raise ValueError("the index was never ingested")
        retrievers: dict[str, Retriever] = {
            "tiered": TieredRetriever(reader, embedder, tier2_reader=reader_t2),
            "flat_vector": FlatVectorRetriever(reader, embedder, tier2_reader=reader_t2),
            "flat_aql": FlatAqlRetriever(client, RuleTiering(load_rules()), as_of=meta.as_of),
        }
        return await run_harness(
            args.repo,
            retrievers,
            questions=args.questions,
            ground_truth=args.ground_truth,
            load_manifest=args.load_manifest,
            out_dir=args.out,
            tier_source=reader_t2,
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the pilot against the services; print where ``results.csv`` is.

    Returns 2 when an index DSN is missing from the environment.
    """
    args = _arguments(argv)
    reader_dsn = os.environ.get("STRATA_INDEX_READER_DSN")
    reader_t2_dsn = os.environ.get("STRATA_INDEX_READER_T2_DSN")
    if not reader_dsn or not reader_t2_dsn:
        print("set STRATA_INDEX_READER_DSN and STRATA_INDEX_READER_T2_DSN", file=sys.stderr)
        return 2
    rows = asyncio.run(_run_against_services(args, reader_dsn, reader_t2_dsn))  # pragma: no cover
    print(f"{len(rows)} rows: {args.out / 'results.csv'}")  # pragma: no cover
    return 0  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
