"""Shared pytest fixtures for the ehr-strata test suite."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Return the root directory of the repository checkout."""
    return REPO_ROOT


@pytest.fixture(scope="session")
def pyproject(repo_root: Path) -> dict[str, Any]:
    """Return the parsed contents of ``pyproject.toml``."""
    path = repo_root / "pyproject.toml"
    assert path.is_file(), "pyproject.toml is missing from the repository root"
    with path.open("rb") as handle:
        return tomllib.load(handle)
