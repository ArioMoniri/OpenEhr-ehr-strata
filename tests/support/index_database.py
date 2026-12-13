"""Fresh index databases on the Compose stack's index server, for the link tests (issue 31).

Each database is migrated, gets a login in ``strata_writer`` and one in
``strata_reader`` (the role without the Tier 2 scope), and is dropped with
its logins afterwards. The same steps as ``tests/integration/test_ingest.py``,
shared here by the integration and golden tests of the link builder.
"""

from __future__ import annotations

import secrets
import urllib.parse
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import asyncpg

from ehr_strata.contracts import Embedder
from ehr_strata.index import migrations
from ehr_strata.index.store import PostgresIndexStore


def dsn_for(base: str, database: str, *, user: str | None = None, password: str = "") -> str:
    """``base`` pointed at ``database``, as ``user`` if given."""
    parts = urllib.parse.urlsplit(base)
    netloc = parts.netloc
    if user is not None:
        netloc = f"{user}:{urllib.parse.quote(password, safe='')}@{netloc.rpartition('@')[2]}"
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc, path=f"/{database}"))


@dataclass
class IndexDatabase:
    """A fresh index database, with a superuser connection to look behind the store."""

    name: str
    admin: asyncpg.Connection
    writer_dsn: str
    reader_dsn: str
    reader_login: str

    async def open(self, dsn: str | None = None) -> PostgresIndexStore:
        return await PostgresIndexStore.connect(dsn or self.writer_dsn, min_size=1, max_size=2)


@asynccontextmanager
async def index_databases(
    index_dsn: str, embedder: Embedder
) -> AsyncIterator[Callable[[], Awaitable[IndexDatabase]]]:
    """Yield a factory of fresh index databases; all of them are dropped afterwards."""
    made: list[tuple[str, asyncpg.Connection, list[str]]] = []

    async def make() -> IndexDatabase:
        name = f"strata_test_{secrets.token_hex(8)}"
        server = await asyncpg.connect(index_dsn)
        try:
            await server.execute(f'CREATE DATABASE "{name}" TEMPLATE template0')
        finally:
            await server.close()
        admin = await asyncpg.connect(dsn_for(index_dsn, name))
        await migrations.init(admin, model_id=embedder.model_id, dim=embedder.dim)
        password = secrets.token_urlsafe(18)
        logins: list[str] = []
        for group in (migrations.ROLE_WRITER, migrations.ROLE_READER):
            login = f"strata_test_{group.removeprefix('strata_')}_{secrets.token_hex(6)}"
            statement = await admin.fetchval(
                "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L IN ROLE %I', "
                "$1::text, $2::text, $3::text)",
                login,
                password,
                group,
            )
            await admin.execute(statement)
            logins.append(login)
        made.append((name, admin, logins))
        writer, reader = (dsn_for(index_dsn, name, user=u, password=password) for u in logins)
        return IndexDatabase(
            name=name, admin=admin, writer_dsn=writer, reader_dsn=reader, reader_login=logins[1]
        )

    try:
        yield make
    finally:
        for name, admin, logins in made:
            await admin.close()
            server = await asyncpg.connect(index_dsn)
            try:
                await server.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
                for login in logins:
                    statement = await server.fetchval(
                        "SELECT format('DROP ROLE IF EXISTS %I', $1::text)", login
                    )
                    await server.execute(statement)
            finally:
                await server.close()
