"""Acceptance tests for the repository skeleton (issue 1).

Criterion 1: ``make setup lint typecheck test`` works on a clean clone.
Criterion 2: the lock file is current and every dependency is pinned exactly.
Criterion 3: ``ehr_strata.__version__`` matches ``pyproject.toml``.
"""

from __future__ import annotations

import importlib
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

EXACT_PIN = re.compile(
    r"""^
    [A-Za-z0-9][A-Za-z0-9._-]*      # distribution name
    (?:\[[A-Za-z0-9._,\s-]+\])?     # optional extras
    \s*==\s*
    [0-9]+(?:\.[0-9]+)*             # release segment, no wildcard
    (?:(?:a|b|rc)[0-9]+)?           # optional pre-release
    (?:\.post[0-9]+)?               # optional post-release
    (?:\s*;.*)?                     # optional environment marker
    $""",
    re.VERBOSE,
)

REQUIRED_MARKERS = {
    "contract",
    "property",
    "integration",
    "golden",
    "smoke",
    "eval_smoke",
    "source_data",
    "model",
}
# Markers of tests that need something outside the repository: the running
# stack, or (``model``) the files of an embedding model.
SERVICE_MARKERS = {"integration", "golden", "smoke", "eval_smoke", "model"}
# Needs downloaded source files rather than a service; has its own make target.
SOURCE_DATA_MARKER = "source_data"


def _dependency_specifiers(pyproject: dict[str, Any]) -> dict[str, list[str]]:
    """Collect every dependency specifier declared in ``pyproject.toml``."""
    project = pyproject.get("project", {})
    found: dict[str, list[str]] = {
        "build-system.requires": list(pyproject.get("build-system", {}).get("requires", [])),
        "project.dependencies": list(project.get("dependencies", [])),
    }
    for extra, specs in project.get("optional-dependencies", {}).items():
        found[f"project.optional-dependencies.{extra}"] = list(specs)
    for group, specs in pyproject.get("dependency-groups", {}).items():
        found[f"dependency-groups.{group}"] = list(specs)
    return found


def _make_dry_run(repo_root: Path, *targets: str) -> str:
    """Return the commands ``make`` would run for ``targets``."""
    make = shutil.which("make")
    assert make is not None, "make is not installed"
    assert (repo_root / "Makefile").is_file(), "Makefile is missing"
    result = subprocess.run(
        [make, "--dry-run", "--always-make", *targets],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


# --- Criterion 3 -----------------------------------------------------------


def test_package_version_matches_pyproject(pyproject: dict[str, Any]) -> None:
    package = importlib.import_module("ehr_strata")
    assert pyproject["project"]["version"] == "0.0.1"
    assert package.__version__ == pyproject["project"]["version"]


def test_package_is_typed(repo_root: Path) -> None:
    assert (repo_root / "src" / "ehr_strata" / "py.typed").is_file()


def test_project_metadata(pyproject: dict[str, Any]) -> None:
    project = pyproject["project"]
    assert project["name"] == "ehr-strata"
    assert project["requires-python"] == ">=3.12"
    assert project["license"] == "Apache-2.0"


# --- Criterion 2 -----------------------------------------------------------


@pytest.mark.parametrize(
    "specifier",
    [
        "pydantic==2.14.4",
        "pydantic[email]==2.14.4",
        "ruff==0.17.7",
        "tomli==2.0.1 ; python_version < '3.11'",
        "example==1.0rc1",
    ],
)
def test_exact_pin_pattern_accepts(specifier: str) -> None:
    assert EXACT_PIN.match(specifier)


@pytest.mark.parametrize(
    "specifier",
    [
        "pydantic",
        "pydantic>=2.14",
        "pydantic~=2.14.0",
        "pydantic==2.14.*",
        "pydantic>=2.14,<3",
        "pydantic==2.14.4,!=2.14.5",
        "pydantic @ git+https://example.invalid/pydantic.git",
    ],
)
def test_exact_pin_pattern_rejects(specifier: str) -> None:
    assert not EXACT_PIN.match(specifier)


def test_every_dependency_is_pinned_exactly(pyproject: dict[str, Any]) -> None:
    specifiers = _dependency_specifiers(pyproject)
    unpinned = [
        f"{table}: {spec!r}"
        for table, specs in specifiers.items()
        for spec in specs
        if not (isinstance(spec, str) and EXACT_PIN.match(spec))
    ]
    assert not unpinned, "dependencies without an exact == pin:\n" + "\n".join(unpinned)


def test_expected_dependencies_are_declared(pyproject: dict[str, Any]) -> None:
    specifiers = _dependency_specifiers(pyproject)

    def names(table: str) -> set[str]:
        return {re.split(r"[\[=\s]", spec, maxsplit=1)[0] for spec in specifiers.get(table, [])}

    assert specifiers["build-system.requires"], "the build backend must be declared and pinned"
    assert names("project.dependencies") == {
        "asyncpg",
        "httpx2",
        "jsonschema",
        "pydantic",
        "pyyaml",
    }
    assert names("dependency-groups.dev") == {
        "anyio",
        "pytest",
        "pytest-cov",
        "hypothesis",
        "ruff",
        "mypy",
        "pre-commit",
    }


def test_lock_file_is_current(repo_root: Path) -> None:
    uv = shutil.which("uv")
    assert uv is not None, "uv is not installed"
    assert (repo_root / "uv.lock").is_file(), "uv.lock is missing"
    result = subprocess.run(
        [uv, "lock", "--check"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


# --- Criterion 1 -----------------------------------------------------------


def test_make_setup_installs_from_the_lock_file(repo_root: Path) -> None:
    assert "uv sync --frozen" in _make_dry_run(repo_root, "setup")


def test_make_setup_installs_no_extras(repo_root: Path) -> None:
    # The core install stays light; the targets that need an extra ask for it.
    assert "--all-extras" not in _make_dry_run(repo_root, "setup")
    assert "--extra" not in _make_dry_run(repo_root, "setup")


def test_make_licences_checks_an_environment_with_every_extra(repo_root: Path) -> None:
    # The licence check counts every declared extra as runtime and reports one
    # that is not installed, so this target, and only this one besides
    # test-model, runs with the extras. With no extra declared it changes
    # nothing.
    commands = _make_dry_run(repo_root, "licences")
    assert "uv run --frozen --all-extras python scripts/check_licences.py" in commands


def test_make_lint_runs_ruff_and_the_skip_check(repo_root: Path) -> None:
    commands = _make_dry_run(repo_root, "lint")
    assert "ruff check" in commands
    assert "ruff format --check" in commands
    assert "scripts/check_skips.py" in commands


def test_make_typecheck_runs_mypy_strict(repo_root: Path) -> None:
    assert "mypy --strict src" in _make_dry_run(repo_root, "typecheck")


def test_make_test_excludes_service_markers(repo_root: Path) -> None:
    commands = _make_dry_run(repo_root, "test")
    assert "pytest" in commands
    for marker in SERVICE_MARKERS:
        assert f"not {marker}" in commands


def test_make_test_model_runs_only_the_model_tests(repo_root: Path) -> None:
    commands = _make_dry_run(repo_root, "test-model")
    assert "pytest" in commands
    assert '-m "model"' in commands or "-m model" in commands


def test_make_test_excludes_the_source_data_marker(repo_root: Path) -> None:
    assert f"not {SOURCE_DATA_MARKER}" in _make_dry_run(repo_root, "test")


def test_make_format_exists(repo_root: Path) -> None:
    assert "ruff format" in _make_dry_run(repo_root, "format")


def test_pytest_markers_are_registered_and_strict(pyproject: dict[str, Any]) -> None:
    options = pyproject["tool"]["pytest"]["ini_options"]
    registered = {entry.split(":", 1)[0].strip() for entry in options["markers"]}
    assert registered == REQUIRED_MARKERS
    assert "--strict-markers" in options["addopts"]


def test_mypy_is_strict(pyproject: dict[str, Any]) -> None:
    assert pyproject["tool"]["mypy"]["strict"] is True
