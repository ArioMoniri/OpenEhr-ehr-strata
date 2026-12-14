"""Acceptance tests for the evaluation smoke workflow (issue 50).

Criterion 1: the job builds ci50 and runs every arm and ablation with
``make eval-smoke``; it fails when that step fails (no ``continue-on-error``,
checked for every workflow by ``test_ci_workflow.py``).
Criterion 2: no score threshold: the workflow names no metric.
Criterion 3: the job has a timeout within the hosted runner's limit, and the
measured duration is written to the job summary.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from test_ci_workflow import parse_yaml, workflow_violations

WORKFLOW = Path(".github") / "workflows" / "eval-smoke.yml"
# GitHub-hosted runners stop a job after 360 minutes.
RUNNER_LIMIT_MINUTES = 360


@pytest.fixture(scope="module")
def workflow_text(repo_root: Path) -> str:
    path = repo_root / WORKFLOW
    assert path.is_file(), f"{WORKFLOW} does not exist"
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def job(workflow_text: str) -> dict[str, Any]:
    parsed = parse_yaml(workflow_text)
    assert isinstance(parsed, dict)
    assert list(parsed["jobs"]) == ["eval-smoke"]
    job: dict[str, Any] = parsed["jobs"]["eval-smoke"]
    return job


def _runs(job: dict[str, Any]) -> list[str]:
    return [str(step["run"]) for step in job["steps"] if "run" in step]


def test_the_workflow_obeys_the_rules_for_every_workflow(workflow_text: str) -> None:
    assert workflow_violations(workflow_text) == []


def test_the_job_starts_the_stack_then_runs_the_smoke_run(job: dict[str, Any]) -> None:
    runs = _runs(job)
    assert "make up" in runs
    assert "make eval-smoke" in runs
    assert runs.index("make up") < runs.index("make eval-smoke")
    assert runs[-1] == "make down"
    assert job["steps"][-1].get("if") == "always()"


def test_the_job_has_a_timeout_within_the_runner_limit(job: dict[str, Any]) -> None:
    assert 1 <= int(job["timeout-minutes"]) <= RUNNER_LIMIT_MINUTES


def test_the_measured_duration_goes_to_the_job_summary(job: dict[str, Any]) -> None:
    steps = [s for s in job["steps"] if "GITHUB_STEP_SUMMARY" in str(s.get("run", ""))]
    assert len(steps) == 1
    assert "duration_seconds.txt" in str(steps[0]["run"])
    assert steps[0].get("if") == "always()"


def test_the_workflow_names_no_metric(workflow_text: str) -> None:
    pattern = r"recall|precision|ndcg|mrr|threshold"
    assert re.search(pattern, workflow_text, re.IGNORECASE) is None


def test_make_eval_smoke_runs_the_eval_smoke_marker(repo_root: Path) -> None:
    makefile = (repo_root / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^eval-smoke:.*\n((?:\t.*\n)+)", makefile, re.MULTILINE)
    assert match, "the Makefile has no eval-smoke target"
    assert '-m "eval_smoke"' in match.group(1)
