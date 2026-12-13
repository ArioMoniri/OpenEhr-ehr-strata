"""The ingestion worker end to end on EHRbase 2.40.0 and the index database (issue 23).

Criterion 1: after a composition is created, updated or deleted in EHRbase,
one worker cycle makes the index reflect it (one test each).
Criterion 2: the change query of ADR-0008 (VERSION, ``commit_audit/time_committed``)
reads a contribution's tied versions once each with keyset paging, and a
contribution whose commit time lies before the watermark when it becomes
visible is not lost (the case ADR-0008 left to this issue).
Criterion 3: a second cycle with no CDR change writes nothing: no row
changes, the fingerprint and ``meta`` stay the same.
Criterion 4: a composition that the flattener cannot read in full is logged
with its UID and does not stop the cycle.
Rule 1 of CLAUDE.md: dropping the index and rebuilding it from EHRbase gives
the fingerprint of incremental ingestion.

Nothing is mocked. Every test runs on a fresh index database on the index
server of the Compose stack, as a login that is a member of
``strata_writer``, and creates its own EHRs; the tests fail, through the
``stack`` fixture, when the stack is not running. Compositions are built from
EHRbase's example for its test template ``minimal_observation.en.v1``
(``third_party/ehrbase/test-templates/``) with synthetic markers and fixed
synthetic times; nothing here is patient data. Archetype ID used to damage an
entry, ``openEHR-EHR-OBSERVATION.blood_pressure.v2``: openEHR CKM mirror at
commit ``1801d13``, as in ADR-0021.

Except for the rebuild test, each test starts its index at a watermark taken
just before its own commits, so a cycle reads the overlap window and not the
whole server, which other test modules fill.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import secrets
import urllib.parse
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest

from ehr_strata.contracts import Embedder
from ehr_strata.embed import HashingEmbedder
from ehr_strata.index import migrations
from ehr_strata.index.store import PostgresIndexStore, StoredRecord
from ehr_strata.ingest.changes import EPOCH, read_changes
from ehr_strata.ingest.worker import CycleReport, run_cycle
from ehr_strata.openehr import ConflictError, Ehr, OpenEhrClient
from ehr_strata.tiers import RuleSet, load_rules

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATE_ID = "minimal_observation.en.v1"
TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
OBSERVATION = "openEHR-EHR-OBSERVATION.minimal.v1"
OTHER_ARCHETYPE = "openEHR-EHR-OBSERVATION.blood_pressure.v2"
# Synthetic event and context time, so that entries are recent at AS_OF.
EVENT_TIME = "2026-11-30T08:00:00Z"
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
OVERLAP = timedelta(seconds=30)
SYSTEM_ID = "local.ehrbase.org"
TABLES = ("tier0.records", "tier1.records", "tier2.records")


# --- the index database ---------------------------------------------------------------------


def _dsn(base: str, database: str, *, user: str | None = None, password: str = "") -> str:
    parts = urllib.parse.urlsplit(base)
    netloc = parts.netloc
    if user is not None:
        netloc = f"{user}:{urllib.parse.quote(password, safe='')}@{netloc.rpartition('@')[2]}"
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc, path=f"/{database}"))


@dataclass
class IndexDatabase:
    """A fresh index database, with a superuser connection to look behind the store."""

    admin: asyncpg.Connection
    writer_dsn: str
    reader_dsn: str

    async def open(self, dsn: str | None = None) -> PostgresIndexStore:
        return await PostgresIndexStore.connect(dsn or self.writer_dsn, min_size=1, max_size=2)

    async def row_versions(self) -> set[tuple[str, str, str]]:
        """``(table, record_id, xmin)`` of every records row: an update changes ``xmin``."""
        found: set[tuple[str, str, str]] = set()
        for table in TABLES:
            rows = await self.admin.fetch(f"SELECT record_id, xmin::text AS x FROM {table}")
            found.update((table, row["record_id"], row["x"]) for row in rows)
        return found


@pytest.fixture
def embedder() -> Embedder:
    return HashingEmbedder()


@pytest.fixture
async def make_index(
    index_dsn: str, embedder: Embedder
) -> AsyncIterator[Callable[[], Awaitable[IndexDatabase]]]:
    """Return a factory of fresh index databases; all of them are dropped afterwards."""
    made: list[tuple[str, asyncpg.Connection, list[str]]] = []

    async def make() -> IndexDatabase:
        name = f"strata_test_{secrets.token_hex(8)}"
        server = await asyncpg.connect(index_dsn)
        try:
            await server.execute(f'CREATE DATABASE "{name}" TEMPLATE template0')
        finally:
            await server.close()
        admin = await asyncpg.connect(_dsn(index_dsn, name))
        await migrations.init(admin, model_id=embedder.model_id, dim=embedder.dim)
        password = secrets.token_urlsafe(18)
        logins = []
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
        writer, reader = (_dsn(index_dsn, name, user=u, password=password) for u in logins)
        return IndexDatabase(admin=admin, writer_dsn=writer, reader_dsn=reader)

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


@pytest.fixture
async def index(make_index: Callable[[], Awaitable[IndexDatabase]]) -> IndexDatabase:
    return await make_index()


@pytest.fixture
async def store(index: IndexDatabase) -> AsyncIterator[PostgresIndexStore]:
    opened = await index.open()
    try:
        yield opened
    finally:
        await opened.close()


@pytest.fixture
def rules() -> RuleSet:
    return load_rules()


# --- EHRbase ------------------------------------------------------------------------------


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def example(client: OpenEhrClient, repo_root: Path) -> dict[str, Any]:
    with contextlib.suppress(ConflictError):
        await client.upload_template((repo_root / TEMPLATE_FILE).read_text("utf-8"))
    return await client.get_template_example(TEMPLATE_ID)


@pytest.fixture
async def ehr(client: OpenEhrClient, example: dict[str, Any]) -> Ehr:
    return await client.create_ehr()


def marker(label: str) -> str:
    return f"SYNTHETIC-{label}-{uuid.uuid4().hex[:12]}"


def composition(example: dict[str, Any], entries: list[tuple[str, str]]) -> dict[str, Any]:
    """The server's example with one observation per (name, synthetic text)."""
    built = copy.deepcopy(example)
    built["composer"] = {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC composer"}
    built["context"]["health_care_facility"]["name"] = "SYNTHETIC facility"
    built["context"]["start_time"]["value"] = EVENT_TIME
    if "end_time" in built["context"]:
        built["context"]["end_time"]["value"] = EVENT_TIME
    (observation,) = built["content"]
    content = []
    for name, text in entries:
        entry = copy.deepcopy(observation)
        entry["name"]["value"] = name
        entry["data"]["origin"]["value"] = EVENT_TIME
        (event,) = entry["data"]["events"]
        event["time"]["value"] = EVENT_TIME
        (element,) = event["data"]["items"]
        element["value"] = {"_type": "DV_TEXT", "value": text}
        content.append(entry)
    built["content"] = content
    return built


def relative(entry: dict[str, Any]) -> None:
    """Make ``entry`` about the patient's mother (openEHR terminology, relationship 10)."""
    entry["subject"] = {
        "_type": "PARTY_RELATED",
        "name": "SYNTHETIC relative",
        "relationship": {
            "_type": "DV_CODED_TEXT",
            "value": "mother",
            "defining_code": {
                "_type": "CODE_PHRASE",
                "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "openehr"},
                "code_string": "10",
            },
        },
    }


def _coded(value: str, code: str) -> dict[str, Any]:
    return {
        "_type": "DV_CODED_TEXT",
        "value": value,
        "defining_code": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "openehr"},
            "code_string": code,
        },
    }


def contribution(compositions: list[dict[str, Any]]) -> dict[str, Any]:
    """A CONTRIBUTION that creates ``compositions`` in one commit (openEHR terminology codes)."""
    audit = {
        "_type": "AUDIT_DETAILS",
        "system_id": SYSTEM_ID,
        "change_type": _coded("creation", "249"),
        "committer": {"_type": "PARTY_IDENTIFIED", "name": "Synthetic Test Committer"},
    }
    return {
        "_type": "CONTRIBUTION",
        "versions": [
            {
                "_type": "ORIGINAL_VERSION",
                "commit_audit": audit,
                "lifecycle_state": _coded("complete", "532"),
                "data": c,
            }
            for c in compositions
        ],
        "audit": audit,
    }


class FailingEmbedder:
    """Embeds with ``inner``, but raises ``OSError`` for a batch with a text holding ``marker``."""

    def __init__(self, inner: Embedder, marker: str) -> None:
        self.model_id = inner.model_id
        self.dim = inner.dim
        self._inner = inner
        self._marker = marker

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if any(self._marker in text for text in texts):
            raise OSError("model unavailable")
        return self._inner.embed(texts)


# --- helpers ------------------------------------------------------------------------------


async def start_here(store: PostgresIndexStore) -> None:
    """Start the index at a watermark just before this test's commits."""
    await store.update_meta(ingestion_watermark=datetime.now(UTC) - timedelta(seconds=1))


async def cycle(
    client: OpenEhrClient,
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
    **kwargs: Any,
) -> CycleReport:
    kwargs.setdefault("overlap", OVERLAP)
    return await run_cycle(client, store, rules=rules, embedder=embedder, as_of=AS_OF, **kwargs)


async def records_of(store: PostgresIndexStore, ehr_id: UUID) -> dict[str, StoredRecord]:
    return {s.record.record_id: s async for s in store.iter_records(ehr_id=ehr_id)}


def names(stored: dict[str, StoredRecord]) -> dict[str, frozenset[int]]:
    return {s.record.name: s.tiers for s in stored.values()}


# --- Criterion 1 --------------------------------------------------------------------------


async def test_a_created_composition_is_indexed_after_one_cycle(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    index: IndexDatabase,
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
) -> None:
    await start_here(store)
    built = composition(example, [("Minimal", marker("self")), ("Relative", marker("rel"))])
    relative(built["content"][1])
    created = await client.create_composition(ehr.ehr_id, built)

    report = await cycle(client, store, rules, embedder)

    stored = await records_of(store, ehr.ehr_id)
    assert names(stored) == {"Minimal": frozenset({0}), "Relative": frozenset({2})}
    history = await client.get_revision_history(ehr.ehr_id, created.versioned_object_id)
    for record in stored.values():
        provenance = record.record.provenance
        assert provenance.composition_uid == created.uid
        assert provenance.entry_path.startswith(f"/content[{OBSERVATION},")
        assert provenance.time_committed == history[0].time_committed
    assert ehr.ehr_id in report.touched_ehrs
    assert report.failed == ()
    # The Tier 2 record is not visible to a reader without the Tier 2 scope.
    (relative_id,) = [rid for rid, s in stored.items() if s.record.name == "Relative"]
    reader = await index.open(index.reader_dsn)
    try:
        assert await reader.get_record(relative_id) is None
        assert {s.record.name async for s in reader.iter_records(ehr_id=ehr.ehr_id)} == {"Minimal"}
    finally:
        await reader.close()
    meta = await store.meta()
    assert (meta.as_of, meta.rules_version) == (AS_OF, rules.version)
    assert meta.ingestion_watermark is not None
    assert meta.ingestion_watermark >= history[0].time_committed


async def test_an_updated_composition_replaces_its_records_after_one_cycle(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
) -> None:
    await start_here(store)
    first = await client.create_composition(
        ehr.ehr_id, composition(example, [("Kept", marker("k1")), ("Dropped", marker("d"))])
    )
    await cycle(client, store, rules, embedder)
    before = await records_of(store, ehr.ehr_id)
    assert set(names(before)) == {"Kept", "Dropped"}

    second = await client.update_composition(
        ehr.ehr_id,
        first.uid,
        composition(example, [("Kept", marker("k2")), ("Added", marker("a"))]),
    )
    report = await cycle(client, store, rules, embedder)

    after = await records_of(store, ehr.ehr_id)
    assert names(after) == {"Kept": frozenset({0}), "Added": frozenset({0})}
    assert {s.record.provenance.composition_uid for s in after.values()} == {second.uid}
    (kept_id,) = [rid for rid, s in before.items() if s.record.name == "Kept"]
    assert kept_id in after
    assert after[kept_id].text != before[kept_id].text
    assert report.records_removed == 1


async def test_a_deleted_composition_is_removed_after_one_cycle(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    index: IndexDatabase,
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
) -> None:
    await start_here(store)
    built = composition(example, [("Gone", marker("g")), ("Gone relative", marker("gr"))])
    relative(built["content"][1])
    gone = await client.create_composition(ehr.ehr_id, built)
    kept = await client.create_composition(
        ehr.ehr_id, composition(example, [("Kept", marker("k"))])
    )
    await cycle(client, store, rules, embedder)
    assert set(names(await records_of(store, ehr.ehr_id))) == {"Gone", "Gone relative", "Kept"}

    await client.delete_composition(ehr.ehr_id, gone.uid)
    report = await cycle(client, store, rules, embedder)

    stored = await records_of(store, ehr.ehr_id)
    assert names(stored) == {"Kept": frozenset({0})}
    assert {s.record.provenance.composition_uid for s in stored.values()} == {kept.uid}
    assert report.compositions_deleted == 1
    # Gone from every tier, Tier 2 included.
    object_id = str(gone.versioned_object_id)
    for table in TABLES:
        rows = await index.admin.fetchval(
            f"SELECT count(*) FROM {table} WHERE versioned_object_id = $1", object_id
        )
        assert rows == 0


# --- Criterion 2 --------------------------------------------------------------------------


async def test_the_change_query_reads_every_version_of_a_contribution_once(
    client: OpenEhrClient, example: dict[str, Any], ehr: Ehr
) -> None:
    since = datetime.now(UTC) - timedelta(seconds=1)
    stored = await client.create_contribution(
        ehr.ehr_id,
        contribution([composition(example, [("Tied", marker(f"t{n}"))]) for n in range(5)]),
    )

    rows = await read_changes(client, since, page_size=2)

    mine = [row for row in rows if row.ehr_id == ehr.ehr_id]
    assert sorted(row.uid for row in mine) == sorted(stored.version_uids)
    assert len({row.committed for row in mine}) == 1
    assert {row.change_type for row in mine} == {"249"}
    keys = [(row.committed, row.uid) for row in rows]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)


async def test_a_contribution_that_becomes_visible_behind_the_watermark_is_found_in_the_overlap(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    make_index: Callable[[], Awaitable[IndexDatabase]],
    rules: RuleSet,
    embedder: Embedder,
) -> None:
    # EHRbase stamps a commit with the time its request started (ADR-0008):
    # while a long contribution is written, a cycle can see a later commit and
    # move the watermark past the contribution's commit time before any of it
    # is visible. That race was observed (ADR-0008, first amendment); it is not
    # reproduced here, because whether it forms depends on how long a cycle
    # takes. The state it leaves is set up directly instead: the contribution
    # is committed, and the watermark is put behind it by less than the overlap.
    many = [composition(example, [("Bulk", marker(f"b{n}"))]) for n in range(400)]
    finished = await client.create_contribution(ehr.ehr_id, contribution(many))
    (first, *_) = await client.get_revision_history(
        ehr.ehr_id, finished.version_uids[0].split("::")[0]
    )
    committed = first.time_committed

    within = await make_index()
    store = await within.open()
    try:
        await store.update_meta(ingestion_watermark=committed + OVERLAP - timedelta(seconds=1))
        report = await cycle(client, store, rules, embedder)
        assert report.window_start <= committed
        assert len(await records_of(store, ehr.ehr_id)) == 400
    finally:
        await store.close()

    # The known limit: a write request longer than the overlap is missed, and
    # only a rebuild finds it (reconciliation does not add what the index
    # never held). The overlap must stay longer than the longest write.
    beyond = await make_index()
    store = await beyond.open()
    try:
        await store.update_meta(ingestion_watermark=committed + OVERLAP + timedelta(seconds=1))
        report = await cycle(client, store, rules, embedder)
        assert report.window_start > committed
        assert await records_of(store, ehr.ehr_id) == {}
    finally:
        await store.close()


# --- Criterion 3 --------------------------------------------------------------------------


async def test_a_second_cycle_without_change_writes_nothing(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    index: IndexDatabase,
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
) -> None:
    await start_here(store)
    built = composition(example, [("One", marker("1")), ("Two", marker("2"))])
    relative(built["content"][1])
    await client.create_composition(ehr.ehr_id, built)
    await client.create_composition(ehr.ehr_id, composition(example, [("Three", marker("3"))]))
    await cycle(client, store, rules, embedder)
    rows = await index.row_versions()
    fingerprint = await store.fingerprint()
    meta = await store.meta()

    report = await cycle(client, store, rules, embedder)

    assert report.writes == 0
    assert report.changes_read >= 2  # the overlap is read again and found unchanged
    assert await index.row_versions() == rows
    assert await store.fingerprint() == fingerprint
    assert await store.meta() == meta


# --- Criterion 4 --------------------------------------------------------------------------


async def test_a_composition_that_cannot_be_flattened_is_logged_and_does_not_stop_the_cycle(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await start_here(store)
    # EHRbase 2.40.0 stores an entry whose archetype_details names another
    # archetype than its archetype_node_id; the flattener skips such an entry
    # (inconsistent_entry_archetype, ADR-0021), because its archetype decides Tier 2.
    damaged = composition(example, [("Readable", marker("r")), ("Damaged", marker("x"))])
    damaged["content"][1]["archetype_details"]["archetype_id"]["value"] = OTHER_ARCHETYPE
    partly = await client.create_composition(ehr.ehr_id, damaged)
    hopeless = composition(example, [("Damaged", marker("y"))])
    hopeless["content"][0]["archetype_details"]["archetype_id"]["value"] = OTHER_ARCHETYPE
    unreadable = await client.create_composition(ehr.ehr_id, hopeless)
    good = await client.create_composition(
        ehr.ehr_id, composition(example, [("Good", marker("g"))])
    )

    with caplog.at_level(logging.INFO, logger="ehr_strata.ingest"):
        report = await cycle(client, store, rules, embedder)

    stored = await records_of(store, ehr.ehr_id)
    assert names(stored) == {"Readable": frozenset({0}), "Good": frozenset({0})}
    by_name = {s.record.name: s.record.provenance.composition_uid for s in stored.values()}
    assert by_name == {"Readable": partly.uid, "Good": good.uid}
    partial = {p.composition_uid: p for p in report.partial}
    assert set(partial) == {partly.uid, unreadable.uid}
    for uid in (partly.uid, unreadable.uid):
        assert partial[uid].skipped_entries == 1
        assert "inconsistent_entry_archetype" in partial[uid].problems
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    for uid in (partly.uid, unreadable.uid):
        assert any(uid in m and "inconsistent_entry_archetype" in m for m in warnings)
    for record in caplog.records:
        assert "SYNTHETIC" not in record.getMessage()


async def test_a_composition_that_fails_part_way_is_withdrawn_retried_and_then_complete(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    make_index: Callable[[], Awaitable[IndexDatabase]],
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
) -> None:
    # The index starts empty and reads the whole server, so that it can be
    # compared with a rebuild at the end.
    poison = marker("poison")
    built = composition(example, [("One", marker("1")), ("Two", poison), ("Three", marker("3"))])
    created = await client.create_composition(ehr.ehr_id, built)
    (committed, *_) = await client.get_revision_history(ehr.ehr_id, created.versioned_object_id)
    failing = FailingEmbedder(embedder, poison)

    for _ in range(2):
        report = await cycle(client, store, rules, failing)
        # Reported every cycle, nothing of it indexed, and the watermark held
        # at its commit time so that it is read again.
        assert [f.composition_uid for f in report.failed] == [created.uid]
        assert report.failed[0].reason == "OSError"
        assert await records_of(store, ehr.ehr_id) == {}
        assert report.watermark_after == committed.time_committed

    done = await cycle(client, store, rules, embedder)

    assert done.failed == ()
    assert names(await records_of(store, ehr.ehr_id)) == {
        "One": frozenset({0}),
        "Two": frozenset({0}),
        "Three": frozenset({0}),
    }
    rebuilt_index = await make_index()
    rebuilt = await rebuilt_index.open()
    try:
        await cycle(client, rebuilt, rules, embedder)
        assert await rebuilt.fingerprint() == await store.fingerprint()
    finally:
        await rebuilt.close()


async def test_a_failed_new_version_withdraws_every_record_of_the_composition(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    index: IndexDatabase,
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
) -> None:
    # Fail closed (rule 6): version 2 makes an entry about a relative, which
    # puts it in Tier 2, and version 2 fails. No reader may still see the
    # version 1 copy in Tier 0.
    await start_here(store)
    first = await client.create_composition(
        ehr.ehr_id, composition(example, [("Self", marker("s")), ("Mother", marker("m1"))])
    )
    await cycle(client, store, rules, embedder)
    reader = await index.open(index.reader_dsn)
    try:
        before = {s.record.record_id: s async for s in reader.iter_records(ehr_id=ehr.ehr_id)}
        assert set(names(before)) == {"Self", "Mother"}

        poison = marker("poison")
        changed = composition(example, [("Self", marker("s")), ("Mother", poison)])
        relative(changed["content"][1])
        second = await client.update_composition(ehr.ehr_id, first.uid, changed)
        report = await cycle(client, store, rules, FailingEmbedder(embedder, poison))

        assert [(f.composition_uid, f.reason) for f in report.failed] == [(second.uid, "OSError")]
        assert [s async for s in reader.iter_records(ehr_id=ehr.ehr_id)] == []
        for record_id in before:
            assert await reader.get_record(record_id) is None
        assert await records_of(store, ehr.ehr_id) == {}

        await cycle(client, store, rules, embedder)

        stored = await records_of(store, ehr.ehr_id)
        assert names(stored) == {"Self": frozenset({0}), "Mother": frozenset({2})}
        assert {s.record.provenance.composition_uid for s in stored.values()} == {second.uid}
        visible = {s.record.name async for s in reader.iter_records(ehr_id=ehr.ehr_id)}
        assert visible == {"Self"}
    finally:
        await reader.close()


async def test_a_crash_during_an_update_that_moves_an_entry_to_tier_2_never_exposes_it(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    index: IndexDatabase,
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Rule 6 across a crash: version 1 has "Self" and "Mother" in Tier 0,
    # version 2 changes both and makes "Mother" about the mother (Tier 2). The
    # store fails with a connection error (not a refusal) at the second upsert
    # of the update, after one write: a reader without the Tier 2 scope must
    # not see a copy of "Mother". (A failure at the first write leaves the
    # index as it was before the cycle, behind EHRbase like any index between
    # two cycles.)
    await start_here(store)
    first = await client.create_composition(
        ehr.ehr_id, composition(example, [("Self", marker("s1")), ("Mother", marker("m1"))])
    )
    await cycle(client, store, rules, embedder)
    changed = composition(example, [("Self", marker("s2")), ("Mother", marker("m2"))])
    relative(changed["content"][1])
    second = await client.update_composition(ehr.ehr_id, first.uid, changed)

    upsert = store.upsert
    calls = 0

    async def failing_upsert(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionError("simulated loss of the index database")
        await upsert(*args)

    monkeypatch.setattr(store, "upsert", failing_upsert)
    with pytest.raises(ConnectionError):
        await cycle(client, store, rules, embedder)
    monkeypatch.undo()

    reader = await index.open(index.reader_dsn)
    try:
        visible = {s.record.name async for s in reader.iter_records(ehr_id=ehr.ehr_id)}
        assert "Mother" not in visible
        await cycle(client, store, rules, embedder)
        visible = {s.record.name async for s in reader.iter_records(ehr_id=ehr.ehr_id)}
        assert visible == {"Self"}
    finally:
        await reader.close()
    stored = await records_of(store, ehr.ehr_id)
    assert names(stored) == {"Self": frozenset({0}), "Mother": frozenset({2})}
    assert {s.record.provenance.composition_uid for s in stored.values()} == {second.uid}


# --- Rule 1: rebuild ----------------------------------------------------------------------


async def test_a_rebuild_from_ehrbase_gives_the_fingerprint_of_incremental_ingestion(
    client: OpenEhrClient,
    example: dict[str, Any],
    ehr: Ehr,
    make_index: Callable[[], Awaitable[IndexDatabase]],
    store: PostgresIndexStore,
    rules: RuleSet,
    embedder: Embedder,
) -> None:
    # Incremental: everything the server holds, then a create, an update, a delete.
    first = await cycle(client, store, rules, embedder)
    assert first.window_start == EPOCH
    built = composition(example, [("A", marker("a")), ("B", marker("b"))])
    relative(built["content"][1])
    a = await client.create_composition(ehr.ehr_id, built)
    b = await client.create_composition(ehr.ehr_id, composition(example, [("C", marker("c"))]))
    await cycle(client, store, rules, embedder)
    await client.update_composition(ehr.ehr_id, a.uid, composition(example, [("A", marker("a2"))]))
    await client.delete_composition(ehr.ehr_id, b.uid)
    await cycle(client, store, rules, embedder)
    incremental = await store.fingerprint()

    rebuilt_index = await make_index()
    rebuilt = await rebuilt_index.open()
    try:
        await cycle(client, rebuilt, rules, embedder)
        assert await rebuilt.fingerprint() == incremental
        assert (await rebuilt.meta()).ingestion_watermark == (
            await store.meta()
        ).ingestion_watermark
    finally:
        await rebuilt.close()
    assert names(await records_of(store, ehr.ehr_id)) == {"A": frozenset({0})}
