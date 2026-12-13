"""Fixtures for the unit tests of ``ehr_strata.ingest``."""

from __future__ import annotations

import pytest


@pytest.fixture
def anyio_backend() -> str:
    """Run async tests on asyncio only, as the worker does."""
    return "asyncio"
