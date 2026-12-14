"""Fixtures for the golden tests: the running Compose stack, as for the integration tests.

The golden tests need the same stack as ``tests/integration`` and fail, not
skip, when it is not running; the fixtures are those of its conftest.
"""

from __future__ import annotations

from integration.conftest import anyio_backend, index_dsn, stack

__all__ = ["anyio_backend", "index_dsn", "stack"]
