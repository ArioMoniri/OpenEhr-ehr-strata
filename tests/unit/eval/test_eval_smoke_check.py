"""The checks the evaluation smoke run applies to the harness outputs (issue 50).

Criterion 1: the smoke job fails if any mode or ablation errors or if
``results.csv`` fails its schema. The harness raises when a mode errors; the
check here fails when a combination is missing, a run file is missing or
invalid, or ``results.csv`` does not parse.
Criterion 2: it asserts no score threshold. The check reads no metric value,
and the smoke test compares none.
Criterion 3: the measured duration is recorded next to ``results.csv``.

The outputs checked are made by the real harness with the fake retrievers of
``test_harness_offline``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from test_harness_offline import (
    Tier2Records,
    _git,
    _load,
    _questions,
    _retrievers,
    _truth,
    _write,
)

from ehr_strata.eval import harness
from support.eval_smoke import (
    DURATION_FILE,
    SmokeCheckError,
    check_smoke_outputs,
    record_duration,
)

pytestmark = pytest.mark.anyio

ARMS = {"tiered", "flat_vector", "flat_aql"}
METRICS = {
    "recall_at_k",
    "precision_at_k",
    "ndcg_at_k",
    "mrr",
    "latency_ms_p50",
    "latency_ms_p95",
}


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
    return root


async def _outputs(repo: Path, tmp_path: Path) -> Path:
    load = _load()
    questions = _questions()
    files = tmp_path / "inputs"
    out = tmp_path / "out"
    await harness.run_harness(
        repo,
        _retrievers([]),
        questions=_write(files / "questions.json", questions),
        ground_truth=_write(files / "truth.json", _truth(questions, load)),
        load_manifest=_write(files / "load.json", load),
        out_dir=out,
        tier_source=Tier2Records(),
    )
    return out


async def test_complete_outputs_pass(repo: Path, tmp_path: Path) -> None:
    out = await _outputs(repo, tmp_path)
    rows = check_smoke_outputs(out, arms=ARMS, question_count=2)
    assert [(r.mode, r.ablation) for r in rows] == harness.combinations(ARMS)


async def test_a_missing_combination_fails(repo: Path, tmp_path: Path) -> None:
    out = await _outputs(repo, tmp_path)
    lines = (out / "results.csv").read_text(encoding="utf-8").splitlines(keepends=True)
    (out / "results.csv").write_text("".join(lines[:-1]), encoding="utf-8")
    with pytest.raises(SmokeCheckError, match="combination"):
        check_smoke_outputs(out, arms=ARMS, question_count=2)


async def test_a_results_csv_that_fails_its_schema_fails(repo: Path, tmp_path: Path) -> None:
    out = await _outputs(repo, tmp_path)
    text = (out / "results.csv").read_text(encoding="utf-8")
    (out / "results.csv").write_text(text.replace("\npilot,", "\ntrial,", 1), encoding="utf-8")
    with pytest.raises(SmokeCheckError, match="schema"):
        check_smoke_outputs(out, arms=ARMS, question_count=2)


async def test_a_missing_results_csv_fails(repo: Path, tmp_path: Path) -> None:
    out = await _outputs(repo, tmp_path)
    (out / "results.csv").unlink()
    with pytest.raises(SmokeCheckError, match=r"results\.csv"):
        check_smoke_outputs(out, arms=ARMS, question_count=2)


async def test_a_missing_run_file_fails(repo: Path, tmp_path: Path) -> None:
    out = await _outputs(repo, tmp_path)
    (out / "runs" / "pilot" / "tiered__no_time.json").unlink()
    with pytest.raises(SmokeCheckError, match="tiered__no_time"):
        check_smoke_outputs(out, arms=ARMS, question_count=2)


async def test_an_invalid_run_file_fails(repo: Path, tmp_path: Path) -> None:
    out = await _outputs(repo, tmp_path)
    (out / "runs" / "pilot" / "flat_aql__none.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SmokeCheckError, match="flat_aql__none"):
        check_smoke_outputs(out, arms=ARMS, question_count=2)


async def test_a_run_with_questions_missing_fails(repo: Path, tmp_path: Path) -> None:
    out = await _outputs(repo, tmp_path)
    with pytest.raises(SmokeCheckError, match="questions"):
        check_smoke_outputs(out, arms=ARMS, question_count=3)


def test_the_duration_is_recorded(tmp_path: Path) -> None:
    path = record_duration(tmp_path, 123.456)
    assert path == tmp_path / DURATION_FILE
    assert path.read_text(encoding="utf-8") == "123.5\n"


def _compared_names(source: str) -> set[str]:
    """Names of attributes and subscripts that appear in a comparison or assert."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Compare | ast.Assert):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Attribute):
                    found.add(sub.attr)
                elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    found.add(sub.value)
    return found


@pytest.mark.parametrize(
    "module", ["tests/support/eval_smoke.py", "tests/integration/test_eval_smoke.py"]
)
def test_no_score_threshold_is_asserted(repo_root: Path, module: str) -> None:
    path = repo_root / module
    assert path.is_file(), f"{module} does not exist"
    assert _compared_names(path.read_text(encoding="utf-8")) & METRICS == set()
