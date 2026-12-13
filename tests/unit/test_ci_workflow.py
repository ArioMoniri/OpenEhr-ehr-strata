"""Acceptance tests for the CI workflow (issue 2, criteria 1 and 4).

Criterion 1: the workflow runs on ``pull_request`` and on pushes to the
default branch.
Criterion 4: actions are pinned to a major version and the runner image is
pinned explicitly.

PyYAML is not a dependency of this project, so the workflow is read with the
small parser below. It understands the subset of YAML the workflow is written
in (block mappings, block sequences, flow lists of scalars, quoted and plain
scalars, comments) and raises on anything else, so the workflow cannot drift
into syntax these tests do not check.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

WORKFLOW = Path(".github") / "workflows" / "ci.yml"

DEFAULT_BRANCH = "main"
RUNNER = "ubuntu-24.04"
PYTHON_VERSIONS = ["3.12", "3.13", "3.14"]

# `uses: owner/repo@<40 hex digits> # v<major>.<minor>.<patch>`
PINNED_ACTION = re.compile(
    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40} # v[0-9]+\.[0-9]+\.[0-9]+$"
)
EXACT_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")

_KEY = re.compile(r"""^(?P<key>[A-Za-z0-9_.-]+|"[^"]+"|'[^']+'):(?:\s+(?P<value>.*))?$""")


class UnsupportedYaml(ValueError):
    """Raised for YAML outside the subset this parser understands."""


def _strip_comment(line: str) -> str:
    """Remove a trailing ``# comment`` that is not inside quotes."""
    quote = ""
    for position, char in enumerate(line):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "#" and (position == 0 or line[position - 1].isspace()):
            return line[:position].rstrip()
    return line.rstrip()


def _scalar(text: str) -> Any:
    """Convert a scalar or a flow list of scalars."""
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [_scalar(part) for part in inner.split(",")] if inner else []
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    if text[:1] in {"|", ">", "{", "&", "*", "!", "["}:
        raise UnsupportedYaml(f"unsupported scalar: {text!r}")
    if text in {"true", "false"}:
        return text == "true"
    return text


def _parse_block(lines: list[tuple[int, str]], start: int, indent: int) -> tuple[Any, int]:
    """Parse the block that starts at ``lines[start]`` with ``indent``."""
    if lines[start][1].startswith("- ") or lines[start][1] == "-":
        return _parse_sequence(lines, start, indent)
    return _parse_mapping(lines, start, indent)


def _parse_sequence(lines: list[tuple[int, str]], start: int, indent: int) -> tuple[Any, int]:
    items: list[Any] = []
    index = start
    while index < len(lines) and lines[index][0] == indent and lines[index][1].startswith("- "):
        rest = lines[index][1][2:].lstrip()
        child_indent = indent + (len(lines[index][1]) - len(rest))
        if _KEY.match(rest):
            # `- key: value` starts a mapping whose keys sit at `child_indent`.
            lines[index] = (child_indent, rest)
            item, index = _parse_mapping(lines, index, child_indent)
        else:
            item, index = _scalar(rest), index + 1
        items.append(item)
    return items, index


def _parse_mapping(lines: list[tuple[int, str]], start: int, indent: int) -> tuple[Any, int]:
    mapping: dict[str, Any] = {}
    index = start
    while index < len(lines) and lines[index][0] == indent:
        match = _KEY.match(lines[index][1])
        if match is None:
            raise UnsupportedYaml(f"expected `key: value`, got {lines[index][1]!r}")
        key = match["key"].strip("\"'")
        if key in mapping:
            raise UnsupportedYaml(f"duplicate key {key!r}")
        value = match["value"]
        index += 1
        if value is not None and value.strip():
            mapping[key] = _scalar(value)
        elif index < len(lines) and (
            lines[index][0] > indent
            or (lines[index][0] == indent and lines[index][1].startswith("- "))
        ):
            mapping[key], index = _parse_block(lines, index, lines[index][0])
        else:
            mapping[key] = None
    if index < len(lines) and lines[index][0] > indent:
        raise UnsupportedYaml(f"unexpected indentation at {lines[index][1]!r}")
    return mapping, index


def parse_yaml(text: str) -> Any:
    """Parse the YAML subset described in the module docstring."""
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        if "\t" in raw:
            raise UnsupportedYaml("tab character")
        stripped = _strip_comment(raw)
        if stripped.strip() and stripped.strip() != "---":
            lines.append((len(stripped) - len(stripped.lstrip()), stripped.strip()))
    if not lines:
        return None
    value, index = _parse_block(lines, 0, lines[0][0])
    if index != len(lines):
        raise UnsupportedYaml(f"could not parse from {lines[index][1]!r}")
    return value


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


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    steps = job.get("steps")
    assert isinstance(steps, list) and steps, "a job has no steps"
    return steps


def _commands(job: dict[str, Any]) -> list[str]:
    return [step["run"] for step in _steps(job) if "run" in step]


def _jobs_running(workflow: dict[str, Any], command: str) -> dict[str, dict[str, Any]]:
    return {name: job for name, job in workflow["jobs"].items() if command in _commands(job)}


def _trigger_names(workflow: dict[str, Any]) -> set[str]:
    """Return the events of ``on:``, which may be a name, a list or a mapping."""
    triggers = workflow.get("on")
    if isinstance(triggers, str):
        return {triggers}
    return set(triggers or [])


def _is_false(condition: Any) -> bool:
    """Return whether an ``if:`` value is the constant false."""
    text = str(condition).strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2].strip()
    return text.lower() == "false"


def workflow_violations(text: str) -> list[str]:
    """Return every rule that a workflow file breaks.

    These rules hold for every workflow in the repository, whatever it does:
    no privileged trigger, a read-only token, a pinned runner, actions pinned
    by commit, and no way to switch a check off while it still reports green.
    """
    problems: list[str] = []
    workflow = parse_yaml(text)
    if not isinstance(workflow, dict) or not isinstance(workflow.get("jobs"), dict):
        return ["the workflow has no jobs"]

    if "pull_request_target" in _trigger_names(workflow):
        problems.append("pull_request_target runs code from a fork with a privileged token")
    if workflow.get("permissions") != {"contents": "read"}:
        problems.append("top-level permissions must be exactly `contents: read`")
    if "continue-on-error" in workflow:
        problems.append("continue-on-error at the top level")

    for name, job in workflow["jobs"].items():
        if job.get("runs-on") != RUNNER:
            problems.append(f"job {name!r} does not run on {RUNNER}")
        if "permissions" in job:
            problems.append(f"job {name!r} changes the token permissions")
        steps = job.get("steps")
        for where, item in [(f"job {name!r}", job)] + [
            (f"a step of job {name!r}", step) for step in (steps if isinstance(steps, list) else [])
        ]:
            if "continue-on-error" in item:
                problems.append(f"{where} sets continue-on-error, so its failure is ignored")
            if "if" in item and _is_false(item["if"]):
                problems.append(f"{where} is switched off with `if: false`")

    uses = [
        line.split("uses:", 1)[1].strip()
        for line in text.splitlines()
        if re.match(r"^\s*(-\s+)?uses:", line)
    ]
    problems.extend(
        f"`uses: {reference}` is not pinned as owner/repo@<commit SHA> # v<x>.<y>.<z>"
        for reference in uses
        if not PINNED_ACTION.match(reference)
    )
    parsed = sum(
        1
        for job in workflow["jobs"].values()
        for step in (job.get("steps") or [])
        if "uses" in step
    )
    if parsed != len(uses):
        problems.append("the `uses:` lines and the parsed steps disagree")
    if re.search(r"-latest\b", "\n".join(_strip_comment(line) for line in text.splitlines())):
        problems.append("a floating `-latest` label")

    runs = [
        str(step["run"])
        for job in workflow["jobs"].values()
        for step in (job.get("steps") or [])
        if isinstance(step, dict) and "run" in step
    ]
    in_text = [
        line for line in text.splitlines() if re.match(r"^\s*(-\s+)?run:", _strip_comment(line))
    ]
    if len(runs) != len(in_text):
        problems.append("the `run:` lines and the parsed steps disagree")
    problems.extend(
        f"untrusted expression in `run:` ({expression}); pass the value through `env:`"
        for command in runs
        for expression in _untrusted_expressions(command)
    )
    return problems


# Contexts a `run:` line may expand inline: none of them can be set by whoever
# opens a pull request, pushes a branch or writes a comment. Everything else
# (`github.event.*`, `github.head_ref`, `github.ref_name`, `inputs`, `env`,
# `steps`, `needs`, `vars`, the whole `github` object) reaches the shell only
# through `env:`, where it is a value and not part of the script.
TRUSTED_IN_RUN = re.compile(
    r"^(matrix|runner|strategy)\.[A-Za-z0-9_.-]+$"
    r"|^github\.(run_id|run_number|run_attempt|workflow|sha|event_name)$"
)
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
_CONTEXT_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_*-]+)*")


def _untrusted_expressions(command: str) -> list[str]:
    """Return every ``${{ }}`` expression in ``command`` that is not trusted.

    An expression is trusted only when each context it reads matches
    ``TRUSTED_IN_RUN``. Index syntax (``github['event']``), a function call
    and an expression that is never closed are untrusted, because they can
    reach any context.
    """
    found = [match.group(0) for match in _EXPRESSION.finditer(command)]
    if "${{" in _EXPRESSION.sub("", command):
        found.append("an unclosed `${{`")
    return [
        expression
        for expression in found
        if expression.startswith("an unclosed")
        or any(char in expression for char in "[('\"")
        or not all(
            TRUSTED_IN_RUN.match(path)
            for path in _CONTEXT_PATH.findall(expression[3:-2])
            if path not in {"true", "false", "null"}
        )
    ]


def workflow_files(repo_root: Path) -> list[Path]:
    folder = repo_root / ".github" / "workflows"
    return sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")])


GOOD_WORKFLOW = """
on:
  pull_request:
permissions:
  contents: read
jobs:
  one:
    runs-on: ubuntu-24.04
    steps:
      - uses: owner/repo@0123456789abcdef0123456789abcdef01234567 # v1.2.3
      - run: make test
"""


# --- rules for every workflow file ------------------------------------------


def test_sample_workflow_obeys_the_rules() -> None:
    assert workflow_violations(GOOD_WORKFLOW) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("  pull_request:", "  pull_request_target:", "pull_request_target"),
        ("on:\n  pull_request:", "on: pull_request_target", "pull_request_target"),
        ("on:\n  pull_request:", "on: [push, pull_request_target]", "pull_request_target"),
        ("  contents: read", "  contents: write", "permissions"),
        ("  contents: read", "  contents: read\n  id-token: write", "permissions"),
        ("permissions:\n  contents: read\n", "", "permissions"),
        ("permissions:\n  contents: read", "permissions: write-all", "permissions"),
        ("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-latest", "does not run on"),
        ("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-22.04", "does not run on"),
        (
            "    steps:",
            "    permissions:\n      contents: write\n    steps:",
            "changes the token permissions",
        ),
        ("    steps:", "    continue-on-error: true\n    steps:", "continue-on-error"),
        (
            "      - run: make test",
            "      - run: make test\n        continue-on-error: true",
            "continue-on-error",
        ),
        ("    steps:", "    if: false\n    steps:", "if: false"),
        ("    steps:", "    if: ${{ false }}\n    steps:", "if: false"),
        ("      - run: make test", "      - run: make test\n        if: false", "if: false"),
        ("      - run: make test", "      - if: ${{ false }}\n        run: make test", "if: false"),
        ("@0123456789abcdef0123456789abcdef01234567 # v1.2.3", "@v1", "not pinned"),
        ("@0123456789abcdef0123456789abcdef01234567 # v1.2.3", "@v1.2.3", "not pinned"),
        (" # v1.2.3", "", "not pinned"),
        ("@0123456789abcdef0123456789abcdef01234567", "@0123456", "not pinned"),
        ("@0123456789abcdef0123456789abcdef01234567 # v1.2.3", "@main # v1.2.3", "not pinned"),
    ],
)
def test_rule_violations_are_found(old: str, new: str, problem: str) -> None:
    assert old in GOOD_WORKFLOW
    problems = workflow_violations(GOOD_WORKFLOW.replace(old, new))
    assert any(problem in entry for entry in problems), problems


@pytest.mark.parametrize(
    "command",
    [
        "echo ${{ github.event.pull_request.title }}",
        "echo ${{ github.event.pull_request.body }}",
        "echo ${{ github.event.pull_request.head.ref }}",
        "echo ${{ github.event.issue.title }}",
        "echo ${{ github.event.comment.body }}",
        "echo ${{ github.event.head_commit.message }}",
        "echo ${{github.event.head_commit.author.email}}",
        "echo ${{ github.head_ref }}",
        "echo ${{ github.ref_name }}",
        "echo ${{ toJSON(github.event) }}",
        "echo ${{ toJSON(github) }}",
        "echo ${{ github['event']['pull_request']['title'] }}",
        "echo ${{ inputs.name }}",
        "echo ${{ env.TITLE }}",
        "echo ${{ steps.meta.outputs.title }}",
        "echo ${{ needs.build.outputs.title }}",
        "echo ${{ vars.NAME }}",
        "make test && echo ${{ matrix.python-version }} ${{ github.event.pull_request.title }}",
    ],
)
def test_an_untrusted_expression_in_a_run_line_is_a_violation(command: str) -> None:
    # A `${{ }}` expression in `run:` is pasted into the shell script before
    # it runs, so a pull request title or a branch name could run as a
    # command. Only contexts that a contributor cannot set are allowed; any
    # other value has to reach the script through `env:`.
    text = GOOD_WORKFLOW.replace("      - run: make test", f"      - run: {command}")
    problems = workflow_violations(text)
    assert any("expression in `run:`" in entry for entry in problems), problems


@pytest.mark.parametrize(
    "command",
    [
        "echo ${{ matrix.python-version }}",
        "echo ${{ runner.os }} ${{ runner.temp }}",
        "echo ${{ github.run_id }}-${{ github.run_attempt }}",
        "echo ${{ github.sha }} ${{ github.workflow }}",
        "docker info --format '{{.DriverStatus}}'",
    ],
)
def test_a_trusted_expression_in_a_run_line_is_allowed(command: str) -> None:
    text = GOOD_WORKFLOW.replace("      - run: make test", f"      - run: {command}")
    assert workflow_violations(text) == []


def test_an_untrusted_value_passed_through_env_is_allowed() -> None:
    # The pattern GitHub recommends: the shell reads the value from a variable.
    text = GOOD_WORKFLOW.replace(
        "      - run: make test",
        '      - run: echo "$TITLE"\n'
        "        env:\n"
        "          TITLE: ${{ github.event.pull_request.title }}",
    )
    assert workflow_violations(text) == []


def test_a_real_condition_is_not_a_violation() -> None:
    text = GOOD_WORKFLOW.replace(
        "    steps:", "    if: github.event_name == 'pull_request'\n    steps:"
    )
    assert workflow_violations(text) == []


def test_every_workflow_file_obeys_the_rules(repo_root: Path) -> None:
    files = workflow_files(repo_root)
    assert repo_root / WORKFLOW in files
    for path in files:
        problems = workflow_violations(path.read_text(encoding="utf-8"))
        assert problems == [], f"{path.relative_to(repo_root)}: {problems}"


def test_no_workflow_hides_behind_another_extension(repo_root: Path) -> None:
    folder = repo_root / ".github" / "workflows"
    assert [path.name for path in folder.iterdir() if path not in workflow_files(repo_root)] == []


# --- the parser itself ------------------------------------------------------


def test_parser_reads_the_subset_used_by_the_workflow() -> None:
    text = """
name: Example   # trailing comment
on:
  pull_request:
  push:
    branches: [main, "release"]
jobs:
  one:
    runs-on: ubuntu-24.04
    strategy:
      matrix:
        python-version: ["3.12", "3.13"]
    steps:
      - uses: owner/repo@abc # v1.2.3
        with:
          flag: false
      - name: Say "a: b" # not a comment inside quotes: "#"
        run: echo '# kept'
"""
    assert parse_yaml(text) == {
        "name": "Example",
        "on": {"pull_request": None, "push": {"branches": ["main", "release"]}},
        "jobs": {
            "one": {
                "runs-on": "ubuntu-24.04",
                "strategy": {"matrix": {"python-version": ["3.12", "3.13"]}},
                "steps": [
                    {"uses": "owner/repo@abc", "with": {"flag": False}},
                    {"name": 'Say "a: b"', "run": "echo '# kept'"},
                ],
            }
        },
    }


@pytest.mark.parametrize(
    "text",
    [
        "run: |\n  echo one\n",
        "run: >\n  folded\n",
        "with: {a: 1}\n",
        "a: &anchor value\n",
        "a: 1\na: 2\n",
        "a: 1\n    b: 2\n",
    ],
)
def test_parser_rejects_yaml_outside_the_subset(text: str) -> None:
    with pytest.raises(UnsupportedYaml):
        parse_yaml(text)


# --- criterion 1: triggers --------------------------------------------------


def test_workflow_runs_on_every_pull_request(workflow: dict[str, Any]) -> None:
    triggers = workflow["on"]
    assert "pull_request" in triggers
    # No branch or path filter: every pull request is checked.
    assert triggers["pull_request"] is None


def test_workflow_runs_on_pushes_to_the_default_branch(workflow: dict[str, Any]) -> None:
    assert workflow["on"]["push"] == {"branches": [DEFAULT_BRANCH]}


def test_workflow_has_no_other_triggers(workflow: dict[str, Any]) -> None:
    # `pull_request_target` in particular would run with a privileged token.
    assert set(workflow["on"]) == {"pull_request", "push"}


# --- criterion 4: pinned runner and actions ---------------------------------


def test_every_job_pins_the_runner_image(workflow: dict[str, Any]) -> None:
    assert workflow["jobs"], "the workflow has no jobs"
    for name, job in workflow["jobs"].items():
        assert job.get("runs-on") == RUNNER, f"job {name!r} does not run on {RUNNER}"


def test_no_floating_runner_label(workflow_text: str) -> None:
    assert "-latest" not in workflow_text


def test_every_action_is_pinned_to_a_commit_with_its_version(workflow_text: str) -> None:
    uses = [
        line.split("uses:", 1)[1].strip()
        for line in workflow_text.splitlines()
        if re.match(r"^\s*(-\s+)?uses:", line)
    ]
    assert uses, "the workflow uses no actions"
    for reference in uses:
        assert PINNED_ACTION.match(reference), (
            f"`uses: {reference}` is not pinned as owner/repo@<commit SHA> # v<x>.<y>.<z>"
        )


def test_parsed_steps_and_text_agree_on_the_actions(
    workflow: dict[str, Any], workflow_text: str
) -> None:
    parsed = sum(1 for job in workflow["jobs"].values() for step in _steps(job) if "uses" in step)
    in_text = len(re.findall(r"^\s*(?:-\s+)?uses:", workflow_text, flags=re.MULTILINE))
    assert parsed == in_text


def test_uv_version_is_pinned_wherever_uv_is_installed(workflow: dict[str, Any]) -> None:
    installs = [
        step
        for job in workflow["jobs"].values()
        for step in _steps(job)
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert len(installs) == len(workflow["jobs"]), "every job installs uv with setup-uv"
    versions = {str(step.get("with", {}).get("version")) for step in installs}
    assert len(versions) == 1, f"jobs install different uv versions: {versions}"
    assert EXACT_VERSION.match(versions.pop()), "the uv version is not an exact release"


def test_every_job_states_its_python_version(workflow: dict[str, Any]) -> None:
    for name, job in workflow["jobs"].items():
        for step in _steps(job):
            if str(step.get("uses", "")).startswith("astral-sh/setup-uv@"):
                version = str(step.get("with", {}).get("python-version"))
                assert version in {*PYTHON_VERSIONS, "${{ matrix.python-version }}"}, (
                    f"job {name!r} does not pin its Python version"
                )


# --- the jobs the issue asks for --------------------------------------------


@pytest.mark.parametrize("target", ["lint", "typecheck", "test", "licences"])
def test_a_job_runs_each_make_target(workflow: dict[str, Any], target: str) -> None:
    assert _jobs_running(workflow, f"make {target}"), f"no job runs `make {target}`"


def test_unit_tests_run_on_every_supported_python(
    workflow: dict[str, Any], pyproject: dict[str, Any]
) -> None:
    jobs = _jobs_running(workflow, "make test")
    assert len(jobs) == 1
    (job,) = jobs.values()
    assert job["strategy"]["matrix"]["python-version"] == PYTHON_VERSIONS
    setup = next(step for step in _steps(job) if "setup-uv" in str(step.get("uses", "")))
    assert setup["with"]["python-version"] == "${{ matrix.python-version }}"
    # One failing interpreter must not hide the result of the others.
    assert job["strategy"].get("fail-fast") is False

    classifiers = {
        entry.rsplit(" :: ", 1)[1]
        for entry in pyproject["project"]["classifiers"]
        if re.match(r"^Programming Language :: Python :: 3\.[0-9]+$", entry)
    }
    assert classifiers == set(PYTHON_VERSIONS), "the matrix and the classifiers disagree"


def test_dependencies_come_from_the_lock_file(workflow: dict[str, Any]) -> None:
    for name, job in workflow["jobs"].items():
        commands = _commands(job)
        assert "make setup" in commands, f"job {name!r} does not run `make setup`"
        for command in commands:
            # The one command that is not a make target checks the lock file
            # itself; everything else is what a developer runs locally.
            assert command.startswith("make ") or command == "uv lock --check", (
                f"job {name!r} runs {command!r}; CI must run the same make targets as a developer"
            )


def test_lint_job_checks_that_the_lock_file_is_current(workflow: dict[str, Any]) -> None:
    (job,) = _jobs_running(workflow, "make lint").values()
    commands = _commands(job)
    assert "uv lock --check" in commands
    # Before anything is installed from the lock file.
    assert commands.index("uv lock --check") < commands.index("make setup")


# --- least privilege --------------------------------------------------------


def test_token_is_read_only(workflow: dict[str, Any]) -> None:
    assert workflow["permissions"] == {"contents": "read"}
    for name, job in workflow["jobs"].items():
        assert "permissions" not in job, f"job {name!r} widens the token permissions"


def test_checkout_does_not_leave_credentials_behind(workflow: dict[str, Any]) -> None:
    checkouts = [
        step
        for job in workflow["jobs"].values()
        for step in _steps(job)
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert len(checkouts) == len(workflow["jobs"])
    for step in checkouts:
        assert step.get("with", {}).get("persist-credentials") is False


def test_superseded_runs_are_cancelled(workflow: dict[str, Any]) -> None:
    concurrency = workflow["concurrency"]
    assert "${{ github.ref }}" in concurrency["group"]
    assert concurrency["cancel-in-progress"] in {
        True,
        "${{ github.event_name == 'pull_request' }}",
    }
