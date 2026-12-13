"""Fixtures for tests that run against the Compose stack.

The stack is started beforehand with ``make up``; nothing here starts or stops
containers. The session fixture waits until EHRbase and the index database
answer and fails the run, rather than skipping, when they do not.

Environment variables (defaults match ``compose.yaml``):

``STRATA_EHRBASE_URL``
    Base URL of EHRbase including its ``/ehrbase`` context path. Default
    ``http://127.0.0.1:${EHRBASE_PORT:-8080}/ehrbase``.
``STRATA_INDEX_DSN``
    DSN of the index database. Default
    ``postgresql://postgres:<password>@127.0.0.1:${INDEX_DB_PORT:-5433}/strata_index``
    with the password from ``INDEX_DB_PASSWORD`` or the Compose default.
``STRATA_STACK_TIMEOUT``
    Seconds to wait for the stack to answer. Default 120.
"""

from __future__ import annotations

import asyncio
import os
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import asyncpg
import httpx2
import pytest

# Development-only default, the same one compose.yaml falls back to.
_DEV_INDEX_DB_PASSWORD = "local-dev-only"
_POLL_INTERVAL_SECONDS = 0.5
# EHRbase answers /rest/status in XML unless JSON is asked for.
_JSON = {"Accept": "application/json"}


@dataclass(frozen=True)
class Stack:
    """Where the running Compose stack can be reached."""

    ehrbase_url: str
    index_dsn: str


def _stack_from_environment() -> Stack:
    ehrbase_port = os.environ.get("EHRBASE_PORT", "8080")
    index_port = os.environ.get("INDEX_DB_PORT", "5433")
    # Percent-encoded, so a password with "@", ":" or "/" still gives a valid DSN.
    index_password = urllib.parse.quote(
        os.environ.get("INDEX_DB_PASSWORD", _DEV_INDEX_DB_PASSWORD), safe=""
    )
    return Stack(
        ehrbase_url=os.environ.get(
            "STRATA_EHRBASE_URL", f"http://127.0.0.1:{ehrbase_port}/ehrbase"
        ).rstrip("/"),
        index_dsn=os.environ.get(
            "STRATA_INDEX_DSN",
            f"postgresql://postgres:{index_password}@127.0.0.1:{index_port}/strata_index",
        ),
    )


def _ehrbase_error(base_url: str) -> str | None:
    """Return why EHRbase is not ready, or ``None`` when its status endpoint answers 200."""
    try:
        # trust_env=False: a local stack is never reached through a proxy.
        response = httpx2.get(
            f"{base_url}/rest/status", headers=_JSON, timeout=5.0, trust_env=False
        )
    except httpx2.HTTPError as exc:
        return f"{type(exc).__name__}: {exc}"
    if response.status_code != 200:
        return f"HTTP {response.status_code}"
    return None


def _index_db_error(dsn: str) -> str | None:
    """Return why the index database is not ready, or ``None`` when it answers a query."""

    async def probe() -> None:
        connection = await asyncpg.connect(dsn, timeout=5.0)
        try:
            await connection.fetchval("SELECT 1")
        finally:
            await connection.close()

    try:
        asyncio.run(probe())
    except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def _wait_until_ready(
    name: str, where: str, check: Callable[[], str | None], deadline: float
) -> None:
    """Poll ``check`` until it reports no error; fail the run at ``deadline``."""
    while True:
        error = check()
        if error is None:
            return
        if time.monotonic() >= deadline:
            pytest.fail(
                f"{name} at {where} is not reachable ({error}). "
                "Integration tests need the Compose stack: run `make up` first.",
                pytrace=False,
            )
        time.sleep(_POLL_INTERVAL_SECONDS)


def _without_password(dsn: str) -> str:
    """Return ``dsn`` with the password removed, for error messages."""
    scheme, _, rest = dsn.partition("://")
    credentials, at, host = rest.rpartition("@")
    user = credentials.partition(":")[0]
    return f"{scheme}://{user}{at}{host}"


@pytest.fixture(scope="session")
def stack() -> Stack:
    """Return the endpoints of the running stack once every service answers."""
    found = _stack_from_environment()
    deadline = time.monotonic() + float(os.environ.get("STRATA_STACK_TIMEOUT", "120"))
    _wait_until_ready(
        "EHRbase", found.ehrbase_url, lambda: _ehrbase_error(found.ehrbase_url), deadline
    )
    _wait_until_ready(
        "The index database",
        _without_password(found.index_dsn),
        lambda: _index_db_error(found.index_dsn),
        deadline,
    )
    return found


@pytest.fixture
def ehrbase(stack: Stack) -> Iterator[httpx2.Client]:
    """Return an HTTP client rooted at EHRbase's ``/ehrbase`` context path."""
    with httpx2.Client(
        base_url=stack.ehrbase_url, headers=_JSON, timeout=30.0, trust_env=False
    ) as client:
        yield client


@pytest.fixture
def index_dsn(stack: Stack) -> str:
    """Return the DSN of the index database."""
    return stack.index_dsn


@pytest.fixture
def anyio_backend() -> str:
    """Run async tests on asyncio only; asyncpg does not support trio."""
    return "asyncio"
