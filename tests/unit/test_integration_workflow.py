"""Acceptance tests for the integration workflow (issue 6, criteria 1 and 2).

Criterion 1: the job starts the stack with the product's ``compose.yaml``,
waits on the health checks and runs ``make test-int``.
Criterion 2: the service logs are uploaded as an artefact on failure.

Criterion 3 (branch protection) is a repository setting and cannot be tested
from a checkout; the names it needs are fixed here so that the setting and the
workflows cannot drift apart unnoticed.

The rules that hold for every workflow file (read-only token, pinned runner,
actions pinned by commit, no ``continue-on-error``) are checked by
``test_ci_workflow.py``, which globs the workflow folder.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_ci_workflow import parse_yaml, workflow_violations

WORKFLOW = Path(".github") / "workflows" / "integration.yml"
CI_WORKFLOW = Path(".github") / "workflows" / "ci.yml"

PULL = "uv run --frozen python scripts/pull_images.py"
IMAGE_STORE = (
    "sudo python3 scripts/use_containerd_image_store.py /etc/docker/daemon.json"
    " && sudo systemctl restart docker"
)
IMAGE_STORE_CHECK = "docker info --format '{{.DriverStatus}}' | grep -F io.containerd.snapshotter"
LOG_FOLDER = "compose-logs"
# The only command that writes to the uploaded folder.
LOG_WRITE = (
    "mkdir -p compose-logs"
    " && docker compose logs --no-color --timestamps > compose-logs/services.log 2>&1"
)

# The names branch protection is configured with (README, "Continuous
# integration"). Renaming a job silently drops a required check.
REQUIRED_CHECKS = {
    CI_WORKFLOW: [
        "Lint",
        "Type check",
        "Unit tests (Python ${{ matrix.python-version }})",
        "Licence check",
    ],
    WORKFLOW: ["Integration tests"],
}


@pytest.fixture(scope="module")
def workflow_text(repo_root: Path) -> str:
    path = repo_root / WORKFLOW
    assert path.is_file(), f"{WORKFLOW} does not exist"
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def workflow(workflow_text: str) -> dict[str, Any]:
    parsed = parse_yaml(workflow_text)
    assert isinstance(parsed, dict)
    return parsed


@pytest.fixture(scope="module")
def job(workflow: dict[str, Any]) -> dict[str, Any]:
    jobs = workflow["jobs"]
    assert list(jobs) == ["integration"], "the workflow has exactly one job"
    return jobs["integration"]


@pytest.fixture(scope="module")
def steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    return job["steps"]


def _index(steps: list[dict[str, Any]], command: str) -> int:
    matches = [position for position, step in enumerate(steps) if step.get("run") == command]
    assert len(matches) == 1, f"expected exactly one step running {command!r}"
    return matches[0]


def _step_using(steps: list[dict[str, Any]], action: str) -> dict[str, Any]:
    matches = [step for step in steps if str(step.get("uses", "")).startswith(f"{action}@")]
    assert len(matches) == 1, f"expected exactly one step using {action}"
    return matches[0]


# --- the same ground rules as the CI workflow -------------------------------


def test_workflow_obeys_the_rules_for_every_workflow(workflow_text: str) -> None:
    assert workflow_violations(workflow_text) == []


def test_runs_on_every_pull_request_and_on_pushes_to_main(workflow: dict[str, Any]) -> None:
    assert workflow["on"] == {"pull_request": None, "push": {"branches": ["main"]}}


def test_superseded_runs_are_cancelled(workflow: dict[str, Any]) -> None:
    concurrency = workflow["concurrency"]
    assert "${{ github.workflow }}" in concurrency["group"]
    assert "${{ github.ref }}" in concurrency["group"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_job_has_a_bounded_timeout(job: dict[str, Any]) -> None:
    assert 10 <= int(job["timeout-minutes"]) <= 30


def test_checkout_does_not_leave_credentials_behind(steps: list[dict[str, Any]]) -> None:
    assert _step_using(steps, "actions/checkout")["with"]["persist-credentials"] is False


def test_actions_and_uv_are_the_versions_the_ci_workflow_pins(
    steps: list[dict[str, Any]], repo_root: Path
) -> None:
    ci = parse_yaml((repo_root / CI_WORKFLOW).read_text(encoding="utf-8"))
    ci_steps = ci["jobs"]["lint"]["steps"]
    for action in ("actions/checkout", "astral-sh/setup-uv"):
        assert _step_using(steps, action)["uses"] == _step_using(ci_steps, action)["uses"]
    ours = _step_using(steps, "astral-sh/setup-uv")["with"]
    theirs = _step_using(ci_steps, "astral-sh/setup-uv")["with"]
    assert ours["version"] == theirs["version"]
    assert ours["python-version"] in {"3.12", "3.13", "3.14"}


def test_no_secret_and_no_registry_login(workflow_text: str) -> None:
    # The workflow must work on a fork and without any repository secret.
    lowered = workflow_text.lower()
    for forbidden in ("secrets.", "docker login", "login-action"):
        assert forbidden not in lowered, f"the workflow mentions {forbidden!r}"


# --- criterion 1: start the stack, wait for health, run the tests -----------


def test_stack_is_started_by_the_make_target_that_waits_for_health(
    steps: list[dict[str, Any]], repo_root: Path
) -> None:
    order = [_index(steps, command) for command in ("make setup", PULL, "make up", "make test-int")]
    assert order == sorted(order), "setup, pull, up and test-int run in that order"
    # `make up` is the product's compose.yaml and its health checks: no second
    # compose file, no service containers, no project or file override.
    makefile = (repo_root / "Makefile").read_text(encoding="utf-8")
    assert "\tdocker compose up -d --wait\n" in makefile
    for step in steps:
        assert "COMPOSE_FILE" not in str(step.get("env", {}))
        assert " -f " not in str(step.get("run", ""))
        assert "--file" not in str(step.get("run", ""))


def test_runner_uses_the_containerd_image_store_before_pulling(
    steps: list[dict[str, Any]],
) -> None:
    # The hosted runner's Docker Engine uses the classic image store, in which
    # a mirror image tagged with the Docker Hub name does not resolve as
    # name:tag@digest, so `make up` would pull from Docker Hub again. The
    # containerd image store resolves it (ADR-0018).
    order = [_index(steps, command) for command in (IMAGE_STORE, IMAGE_STORE_CHECK, PULL)]
    assert order == sorted(order), "switch the store, check it, then pull"
    for command in (IMAGE_STORE, IMAGE_STORE_CHECK):
        step = steps[_index(steps, command)]
        assert "if" not in step, f"{command!r} is conditional"
        assert "continue-on-error" not in step


def test_job_does_not_use_service_containers(job: dict[str, Any]) -> None:
    assert "services" not in job
    assert "container" not in job


def test_the_test_steps_cannot_be_switched_off(steps: list[dict[str, Any]]) -> None:
    for command in ("make setup", IMAGE_STORE, IMAGE_STORE_CHECK, PULL, "make up", "make test-int"):
        step = steps[_index(steps, command)]
        assert "if" not in step, f"{command!r} is conditional"
        assert "continue-on-error" not in step
    for step in steps:
        assert "|| true" not in str(step.get("run", "")), "a failure is swallowed"


def test_only_the_integration_and_golden_markers_run(steps: list[dict[str, Any]]) -> None:
    # source_data and the model tests need downloads and are not part of this job.
    commands = [str(step.get("run", "")) for step in steps]
    assert not any("pytest" in command for command in commands)
    assert not any("verify-catalogue" in command for command in commands)


def test_stack_is_always_torn_down(steps: list[dict[str, Any]]) -> None:
    down = _index(steps, "make down")
    assert down == len(steps) - 1, "`make down` is the last step"
    assert steps[down]["if"] == "always()"


# --- criterion 2: logs on failure -------------------------------------------


def _failure_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [step for step in steps if step.get("if") == "failure()"]


def test_container_state_and_logs_are_printed_on_failure(steps: list[dict[str, Any]]) -> None:
    commands = [str(step.get("run", "")) for step in _failure_steps(steps)]
    assert any(command.startswith("docker compose ps --all") for command in commands)
    assert any(command.startswith("docker compose logs ") for command in commands)


def test_service_logs_are_uploaded_as_an_artefact_on_failure(steps: list[dict[str, Any]]) -> None:
    upload = _step_using(steps, "actions/upload-artifact")
    assert upload["if"] == "failure()"
    settings = upload["with"]
    # Only the folder the log step writes: never a volume or the workspace.
    assert settings["path"] == f"{LOG_FOLDER}/"
    assert settings["if-no-files-found"] == "error"
    assert 1 <= int(settings["retention-days"]) <= 14

    writers = [
        position
        for position, step in enumerate(steps)
        if step.get("if") == "failure()" and f"{LOG_FOLDER}/" in str(step.get("run", ""))
    ]
    assert writers, "no failure step writes the logs to the uploaded folder"
    assert max(writers) < steps.index(upload)
    for position in writers:
        assert "docker compose logs" in steps[position]["run"]
    # The logs are collected before the containers are removed.
    assert steps.index(upload) < _index(steps, "make down")


def test_the_artefact_holds_only_what_the_log_step_writes(
    workflow_text: str, steps: list[dict[str, Any]]
) -> None:
    # The upload takes the whole folder, so every command that writes to it
    # is fixed here: anything else added to the artefact fails this test.
    writers = [
        str(step["run"]) for step in steps if "run" in step and LOG_FOLDER in str(step["run"])
    ]
    assert writers == [LOG_WRITE]
    assert steps[_index(steps, LOG_WRITE)]["if"] == "failure()"
    # Nothing else in the file names the folder: no `env:`, `working-directory:`
    # or second upload that could put more into it.
    mentions = [line.strip() for line in workflow_text.splitlines() if LOG_FOLDER in line]
    code = [line for line in mentions if not line.startswith("#")]
    assert code == [
        f"run: {LOG_WRITE}",
        "name: compose-logs-${{ github.run_attempt }}",
        f"path: {LOG_FOLDER}/",
    ]
    assert len([step for step in steps if "uses" in step and "upload" in step["uses"]]) == 1


def test_log_folder_is_not_tracked_by_git(repo_root: Path) -> None:
    ignored = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert f"/{LOG_FOLDER}/" in ignored


# --- criterion 3: the names branch protection requires ----------------------


@pytest.mark.parametrize("path", sorted(REQUIRED_CHECKS))
def test_required_check_names_are_stable(path: Path, repo_root: Path) -> None:
    parsed = parse_yaml((repo_root / path).read_text(encoding="utf-8"))
    assert [job["name"] for job in parsed["jobs"].values()] == REQUIRED_CHECKS[path]


def test_required_checks_are_documented(repo_root: Path) -> None:
    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    assert "## Continuous integration" in readme
    section = readme.split("## Continuous integration", 1)[1].split("\n## ", 1)[0]
    for name in ("Lint", "Type check", "Licence check", "Integration tests"):
        assert f"`{name}`" in section
    for version in ("3.12", "3.13", "3.14"):
        assert f"`Unit tests (Python {version})`" in section
