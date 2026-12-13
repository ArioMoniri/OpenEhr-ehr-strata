"""Structured filters on the real index database (issue 33; ADR-0017, ADR-0022).

Criterion 1: numeric predicates compare magnitudes as numbers and only within
the same units, here as PostgreSQL compares them (double precision, the
database's own collation for the units text).
Criterion 2: code, archetype and time-range filters combine with AND.
Criterion 3: every value is a bound parameter; hostile strings leave the
statement byte-identical, select only what the contract selects and change
nothing in the database.

Every query is built by ``ehr_strata.retrieval.filters.filtered_query`` and
run by ``PostgresIndexStore.search``, the path retrieval takes, and its result
is compared with ``matches_all`` over the synthetic records that were stored,
so the SQL selects exactly what the contract's reference meaning selects.

Each test gets a database of its own on the index server of the Compose
stack, created with the migrations and dropped afterwards. Stores connect as
login roles that are members of ``strata_writer`` (every tier) and of
``strata_reader`` (no Tier 2), the way a service connects.
"""

from __future__ import annotations

import itertools
import secrets
import urllib.parse
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import asyncpg
import pytest

from ehr_strata.contracts import (
    Band,
    CanonicalRecord,
    Coded,
    QuantityPredicate,
    StructuredFilter,
    Tier,
    TierAccessError,
)
from ehr_strata.index import migrations
from ehr_strata.index.store import PostgresIndexStore
from ehr_strata.retrieval.filters import filtered_query, matches_all
from support.index_examples import (
    ARCHETYPE,
    DIM,
    EHR_A,
    EHR_B,
    ENTRY_TIME,
    coded,
    make_assignment,
    make_record,
    quantity,
    unit_vector,
)

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

OBSERVATION = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
T0 = datetime(2026, 11, 1, tzinfo=UTC)
T1 = datetime(2026, 12, 1, tzinfo=UTC)
MICRO = timedelta(microseconds=1)
PLUS_TWO = timezone(timedelta(hours=2))
# The sessions of the test logins run in a zone with summer time, so that an
# instant compared through its text form (whose offset changes at the switch)
# would be compared wrongly. Summer time in Berlin ends on 2026-10-25 at 01:00
# UTC: 00:30 UTC is "02:30:00+02", 01:15 UTC is "02:15:00+01".
SESSION_TIME_ZONE = "Europe/Berlin"
DST_END = datetime(2026, 10, 25, 1, 0, tzinfo=UTC)
K = 1000

X1, X2 = coded("x1"), coded("x2")
LOINC_X1 = coded("x1", terminology="LOINC")
HBA1C = coded("hba1c", path="/data/items[at0001]/name")
MICRO_SIGN, GREEK_MU = "\u00b5g/L", "\u03bcg/L"
NFC, NFD = "\u00c5", "A\u030a"


# --- the database ------------------------------------------------------------------------------


def _dsn(base: str, database: str, *, user: str | None = None, password: str = "") -> str:
    parts = urllib.parse.urlsplit(base)
    netloc = parts.netloc
    if user is not None:
        host = netloc.rpartition("@")[2]
        netloc = f"{user}:{urllib.parse.quote(password, safe='')}@{host}"
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc, path=f"/{database}"))


@dataclass
class Index:
    """A fresh index database with a writer and a reader without Tier 2."""

    admin: asyncpg.Connection
    writer: PostgresIndexStore
    reader: PostgresIndexStore


@pytest.fixture
async def index(index_dsn: str) -> AsyncIterator[Index]:
    name = f"strata_test_{secrets.token_hex(8)}"
    server = await asyncpg.connect(index_dsn)
    try:
        await server.execute(f'CREATE DATABASE "{name}" TEMPLATE template0')
    finally:
        await server.close()
    admin = await asyncpg.connect(_dsn(index_dsn, name))
    password = secrets.token_urlsafe(18)
    logins: dict[str, str] = {}
    stores: list[PostgresIndexStore] = []
    try:
        await migrations.init(admin, model_id="test/hashing-4", dim=DIM, fts_config="simple")
        for group in (migrations.ROLE_WRITER, migrations.ROLE_READER):
            login = f"strata_test_{group.removeprefix('strata_')}_{secrets.token_hex(6)}"
            # The server quotes the name and the password; nothing is pasted into SQL.
            statement = await admin.fetchval(
                "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L IN ROLE %I', "
                "$1::text, $2::text, $3::text)",
                login,
                password,
                group,
            )
            await admin.execute(statement)
            logins[group] = login
            statement = await admin.fetchval(
                "SELECT format('ALTER ROLE %I SET TimeZone = %L', $1::text, $2::text)",
                login,
                SESSION_TIME_ZONE,
            )
            await admin.execute(statement)
        for group in (migrations.ROLE_WRITER, migrations.ROLE_READER):
            dsn = _dsn(index_dsn, name, user=logins[group], password=password)
            stores.append(await PostgresIndexStore.connect(dsn, min_size=1, max_size=2))
        writer, reader = stores
        probe = await asyncpg.connect(
            _dsn(index_dsn, name, user=logins[migrations.ROLE_READER], password=password)
        )
        try:
            assert await probe.fetchval("SHOW TimeZone") == SESSION_TIME_ZONE
        finally:
            await probe.close()
        assert writer.tier2_scope and not reader.tier2_scope
        yield Index(admin=admin, writer=writer, reader=reader)
    finally:
        for store in stores:
            await store.close()
        await admin.close()
        server = await asyncpg.connect(index_dsn)
        try:
            await server.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            for login in logins.values():
                statement = await server.fetchval(
                    "SELECT format('DROP ROLE IF EXISTS %I', $1::text)", login
                )
                await server.execute(statement)
        finally:
            await server.close()


# --- the synthetic corpus ------------------------------------------------------------------------


@dataclass(frozen=True)
class Stored:
    record: CanonicalRecord
    tiers: frozenset[Tier]
    band: Band | None = None


def _q(
    magnitude: float, units: str = "mmol/L", **kw: object
) -> tuple[float, str, dict[str, object]]:
    return (magnitude, units, kw)


def _record(
    n: int,
    values: Sequence[tuple[float, str, dict[str, object]]] = (),
    *,
    codes: Sequence[Coded] = (),
    archetype: str = ARCHETYPE,
    entry_time: datetime | None = ENTRY_TIME,
    ehr_id: UUID = EHR_A,
) -> CanonicalRecord:
    return make_record(
        n,
        ehr_id=ehr_id,
        archetype=archetype,
        entry_time=entry_time,
        codes=codes,
        quantities=[
            quantity(m, u, path=f"/data/items[at0001]/value[{i}]", **kw)  # type: ignore[arg-type]
            for i, (m, u, kw) in enumerate(values)
        ],
    )


def corpus() -> list[Stored]:
    """Synthetic records at the edges of every condition. No patient data."""
    one, both, past = frozenset({1}), frozenset({0, 1}), frozenset({0})
    return [
        Stored(_record(1, [_q(7.0)], codes=[X1]), both, "current"),
        Stored(_record(2, [_q(6.999)], codes=[X2], archetype=OBSERVATION, entry_time=T0), one),
        Stored(_record(3, [_q(10.0)], codes=[LOINC_X1], entry_time=T1), both, "current"),
        Stored(_record(4, [_q(9.0, code=HBA1C)], entry_time=T0 - MICRO), one),
        Stored(_record(5, [_q(100.0)], codes=[X1], entry_time=None), past, "past"),
        Stored(_record(6, [_q(7.0, "mmol/l")], entry_time=T1 - MICRO), one),
        Stored(_record(7, [_q(7.0, "mmol/L ")], archetype=OBSERVATION), one),
        Stored(_record(8, [_q(5.0, MICRO_SIGN)]), both, "past"),
        Stored(_record(9, [_q(5.0, GREEK_MU)]), one),
        Stored(_record(10, [_q(0.0, ""), _q(-0.0, NFC)]), one),
        Stored(_record(11, [_q(0.1 + 0.2), _q(5.0, NFD)]), one),
        Stored(_record(12, [_q(1e308), _q(5e-324)]), one),
        Stored(_record(13, [_q(3.0), _q(200.0, "mg/dL")]), one),
        Stored(_record(14, [_q(7.0, name="Other")], codes=[X1, X2]), one),
        Stored(_record(15, [_q(4.0)], entry_time=T0.astimezone(PLUS_TWO)), both, "current"),
        Stored(_record(16, [_q(12.0)], entry_time=None), one),
        # Another EHR with everything a filter could ask for: never selected.
        Stored(
            _record(17, [_q(7.0), _q(9.0, code=HBA1C)], codes=[X1], ehr_id=EHR_B), both, "current"
        ),
        # One predicate holds for one quantity: the code of one row and the
        # magnitude of another, or the name of one and the units and
        # magnitude of another, do not make a match together.
        Stored(_record(18, [_q(5.0, code=HBA1C), _q(9.0)]), one),
        Stored(_record(19, [_q(3.0, name="A"), _q(200.0, "mg/dL", name="B")]), one),
        # Just before the end of summer time, after DST_END in local text.
        Stored(_record(20, [_q(1.0)], entry_time=DST_END - timedelta(minutes=30)), one),
        Stored(_record(21, [_q(1.0)], entry_time=DST_END + timedelta(minutes=15)), one),
    ]


def tier2_twins() -> list[Stored]:
    """Tier 2 records that match every filter a Tier 0 or 1 record matches."""
    return [
        Stored(
            _record(
                100 + i,
                [
                    (q.magnitude, q.units, {"name": q.name, "code": q.code})
                    for q in s.record.quantities
                ],
                codes=s.record.codes,
                archetype=s.record.provenance.archetype_node_id,
                entry_time=s.record.entry_time,
                ehr_id=s.record.provenance.ehr_id,
            ),
            frozenset({2}),
        )
        for i, s in enumerate(corpus())
    ]


async def store_all(writer: PostgresIndexStore, records: Iterable[Stored]) -> None:
    for i, s in enumerate(records):
        assignment = make_assignment(s.record, s.tiers, band=s.band)
        await writer.upsert(s.record, assignment, f"text {i}", unit_vector(i % DIM))


def expected(
    records: Iterable[Stored],
    tier: Tier,
    filters: Sequence[StructuredFilter],
    *,
    include_past: bool,
) -> set[str]:
    """What the contract selects: the reference meaning, on the stored records."""
    return {
        s.record.record_id
        for s in records
        if tier in s.tiers
        and s.record.provenance.ehr_id == EHR_A
        and (tier != 0 or include_past or s.band == "current")
        and matches_all(filters, s.record)
    }


async def selected(
    store: PostgresIndexStore,
    tier: Tier,
    filters: Sequence[StructuredFilter],
    *,
    include_past: bool,
) -> set[str]:
    query = filtered_query(EHR_A, filters, k=K, include_past=include_past and tier == 0)
    return {hit.record_id for hit in await store.search(tier, query)}


# --- the filters ---------------------------------------------------------------------------


def _p(
    operator: str,
    magnitude: float,
    magnitude_to: float | None = None,
    units: str = "mmol/L",
    *,
    name: str | None = "Result",
    code: Coded | None = None,
) -> QuantityPredicate:
    return QuantityPredicate(
        name=name,
        code=code,
        operator=operator,  # type: ignore[arg-type]
        magnitude=magnitude,
        magnitude_to=magnitude_to,
        units=units,
    )


CODES: tuple[Coded | None, ...] = (None, X1, X2, LOINC_X1, HBA1C, coded("absent"))
ARCHETYPES: tuple[str | None, ...] = (None, ARCHETYPE, OBSERVATION)
PREDICATES: tuple[QuantityPredicate | None, ...] = (
    None,
    _p(">", 7.0),
    _p(">=", 7.0),
    _p("<", 7.0),
    _p("<=", 7.0),
    _p("=", 7.0),
    _p("=", 7),
    _p("between", 6.999, 7.0),
    _p("between", 7.0, 7.0),
    _p("between", -1e308, 1e308),
    _p(">", 9.5),  # as text, "10" and "100" sort below "9.5"
    _p("=", 0.3),
    _p("=", 0.1 + 0.2),
    _p(">", 1e307),
    _p("<", 1e-300),
    _p("=", 5e-324),
    _p("=", 0.0, units=""),
    _p("=", 0.0, units=NFC),  # stored as -0.0
    _p("<", 1.0, units=NFD),
    _p(">", 0.0, units="mmol/l"),
    _p("<", 10.0, units="mmol/L "),
    _p(">", 0.0, units=MICRO_SIGN),
    _p(">", 0.0, units=GREEK_MU),
    _p(">", 100.0, units="mg/dL"),
    _p(">", 7.0, units="mg/dL"),
    _p("=", 7.0, name="Other"),
    _p(">", 8.5, name=None, code=HBA1C),
    _p(">", 8.5, code=HBA1C),
    _p(">", 8.5, code=X1),
    _p(">", 100.0, units="mg/dL", name="A"),
    _p(">", 100.0, units="mg/dL", name="B"),
)
TIMES: tuple[tuple[datetime | None, datetime | None], ...] = (
    (None, None),
    (T0, None),
    (None, T1),
    (T0, T1),
    (T0.astimezone(PLUS_TWO), (T1 - MICRO).astimezone(PLUS_TWO)),
    (ENTRY_TIME, ENTRY_TIME + MICRO),
    (DST_END, None),
    (None, DST_END),
)


def grid() -> list[StructuredFilter]:
    return [
        StructuredFilter(
            code=code, archetype_node_id=archetype, quantity=p, time_from=t_from, time_to=t_to
        )
        for code, archetype, p, (t_from, t_to) in itertools.product(
            CODES, ARCHETYPES, PREDICATES, TIMES
        )
    ]


def singles() -> list[StructuredFilter]:
    """One condition each."""
    return (
        [StructuredFilter(code=c) for c in CODES if c is not None]
        + [StructuredFilter(archetype_node_id=a) for a in ARCHETYPES if a is not None]
        + [StructuredFilter(quantity=p) for p in PREDICATES if p is not None]
        + [StructuredFilter(time_from=f, time_to=t) for f, t in TIMES if (f, t) != (None, None)]
    )


# --- Criteria 1 and 2: the SQL selects what the contract selects -------------------------------


async def test_every_filter_of_the_grid_selects_what_the_contract_selects(index: Index) -> None:
    records = corpus()
    await store_all(index.writer, records)
    filters = grid()
    assert len(filters) > 4400
    checked = non_empty = 0
    for f in filters:
        for tier, include_past in ((0, False), (0, True), (1, False)):
            want = expected(records, tier, [f], include_past=include_past)
            got = await selected(index.writer, tier, [f], include_past=include_past)
            assert got == want, (tier, include_past, f)
            checked += 1
            non_empty += bool(want)
    # The grid is not vacuous: many filters select something, many nothing.
    assert non_empty > 500 and checked - non_empty > 500


async def test_filters_of_a_tuple_combine_with_and(index: Index) -> None:
    records = corpus()
    await store_all(index.writer, records)
    for a, b in itertools.combinations(singles(), 2):
        for tier in (0, 1):
            want = expected(records, tier, [a, b], include_past=True)
            assert await selected(index.writer, tier, [a, b], include_past=True) == want, (a, b)


async def test_magnitudes_compare_as_numbers_in_one_unit_on_the_server(index: Index) -> None:
    records = corpus()
    await store_all(index.writer, records)
    ids = {s.record.record_id: n for n, s in enumerate(records, start=1)}

    async def numbers(p: QuantityPredicate) -> set[int]:
        hits = await selected(index.writer, 1, [StructuredFilter(quantity=p)], include_past=False)
        return {ids[h] for h in hits}

    # Numbers, not text: 10, 12 and 1e308 are above 9.5 ("10" < "9.5" as text).
    assert await numbers(_p(">", 9.5)) == {3, 12, 16}
    # Exactly the same units string: case, spaces, look-alikes and
    # normalisation forms are other units, and nothing is converted.
    assert await numbers(_p("=", 7.0)) == {1}
    assert await numbers(_p("=", 7.0, units="mmol/l")) == {6}
    assert await numbers(_p("=", 7.0, units="mmol/L ")) == {7}
    assert await numbers(_p(">", 0.0, units=MICRO_SIGN)) == {8}
    assert await numbers(_p(">", 0.0, units=GREEK_MU)) == {9}
    assert await numbers(_p(">", 0.0, units=NFD)) == {11}
    assert await numbers(_p(">", 0.0, units=NFC)) == set()
    assert await numbers(_p(">", 7.0, units="mg/dL")) == {13}
    # Between includes both bounds; -0.0 equals 0.0; doubles are exact.
    assert await numbers(_p("between", 6.999, 7.0)) == {1, 2}
    assert await numbers(_p("=", 0.0, units=NFC)) == {10}
    assert await numbers(_p("=", 0.3)) == set()
    assert await numbers(_p("=", 0.1 + 0.2)) == {11}
    assert await numbers(_p("=", 5e-324)) == {12}
    assert await numbers(_p(">", 1e307)) == {12}
    # Name or code, units and magnitude hold for one and the same quantity.
    assert await numbers(_p(">", 8.5, code=HBA1C)) == {4}
    assert await numbers(_p(">", 8.5, name=None, code=HBA1C)) == {4}
    assert await numbers(_p(">", 100.0, units="mg/dL", name="A")) == set()
    assert await numbers(_p(">", 100.0, units="mg/dL", name="B")) == {19}


async def test_time_ranges_on_the_server(index: Index) -> None:
    records = corpus()
    await store_all(index.writer, records)
    ids = {s.record.record_id: n for n, s in enumerate(records, start=1)}

    async def window(t_from: datetime | None, t_to: datetime | None) -> set[int]:
        f = StructuredFilter(time_from=t_from, time_to=t_to)
        return {ids[h] for h in await selected(index.writer, 1, [f], include_past=False)}

    dated = {n for n, s in enumerate(records, start=1) if s.record.entry_time is not None}
    tier1 = {n for n, s in enumerate(records, start=1) if 1 in s.tiers} - {17}
    autumn = {20, 21}  # before T0
    # time_from is inclusive (2 and 15 are at T0, 15 written in +02:00),
    # time_to exclusive (3 is at T1, 6 one microsecond before it).
    assert await window(T0, T1) == (dated & tier1) - {3, 4} - autumn
    assert await window(T0, None) == (dated & tier1) - {4} - autumn
    assert await window(None, T1) == (dated & tier1) - {3}
    assert await window(T0 + MICRO, T1 - MICRO) == (dated & tier1) - {2, 3, 4, 6, 15} - autumn
    # Instants, not their text in the session's zone: 00:30 UTC is before
    # 01:00 UTC although "02:30:00+02" sorts after "02:00:00+01".
    assert await window(DST_END, None) == (dated & tier1) - {20}
    assert await window(None, DST_END) == {20}
    # Undated records (5, 16) match no time filter, and no filter at all
    # restricts nothing.
    everything = await selected(index.writer, 1, [], include_past=False)
    assert {ids[h] for h in everything} == tier1
    empty = await selected(index.writer, 1, [StructuredFilter()], include_past=False)
    assert {ids[h] for h in empty} == tier1


# --- Criterion 3: hostile strings ---------------------------------------------------------------

HOSTILE: tuple[str, ...] = (
    "'; DROP TABLE tier1.records; --",
    "' OR '1'='1",
    "x') OR true OR ('",
    "$1",
    "$$; DROP SCHEMA tier2 CASCADE; $$",
    "*/ OR 1=1 /*",
    '"; DELETE FROM public.meta; --',
    "\\",
    "\\'; TRUNCATE tier0.records; --",
    "%s %(x)s {0}",
    "tier2.records",
    "\n\r\t",
    "\u202e",
)
TOO_LONG_TO_STORE = "x" * 10_000  # longer than a btree entry; filtered for, never stored


def _filter_with(field: str, value: str) -> StructuredFilter:
    match field:
        case "code":
            return StructuredFilter(
                code=Coded(terminology="local", code=value, display=None, path="/p")
            )
        case "archetype_node_id":
            return StructuredFilter(archetype_node_id=value)
        case "quantity.name":
            return StructuredFilter(quantity=_p(">=", 0.0, units="mmol/L", name=value))
        case "quantity.code":
            return StructuredFilter(
                quantity=_p(
                    ">=",
                    0.0,
                    units=value,
                    name=None,
                    code=Coded(terminology="local", code=value, display=None, path="/p"),
                )
            )
        case "quantity.units":
            return StructuredFilter(quantity=_p(">=", 0.0, units=value))
    raise AssertionError(field)


FIELDS = ("code", "archetype_node_id", "quantity.name", "quantity.code", "quantity.units")


def hostile_records() -> list[Stored]:
    """Records whose own values are the hostile strings, stored through the store."""
    return [
        Stored(
            _record(
                200 + i,
                [_q(1.0, "mmol/L", name=h), _q(2.0, h, code=coded(h))],
                codes=[coded(h)],
                archetype=h,
            ),
            frozenset({1}),
        )
        for i, h in enumerate(HOSTILE)
    ]


async def _state(index: Index) -> tuple[str, list[tuple[str, int]]]:
    tables = await index.admin.fetch(
        "SELECT n.nspname || '.' || c.relname AS name "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname IN ('public', 'tier0', 'tier1', 'tier2') AND c.relkind = 'r' "
        "ORDER BY (n.nspname || '.' || c.relname) COLLATE \"C\""
    )
    counts = [
        (row["name"], int(await index.admin.fetchval(f"SELECT count(*) FROM {row['name']}")))
        for row in tables
    ]
    return await index.writer.fingerprint(), counts


async def test_hostile_strings_are_data_and_change_nothing(index: Index) -> None:
    records = corpus() + hostile_records()
    await store_all(index.writer, records)
    before = await _state(index)
    assert len(before[1]) >= 10

    for field in FIELDS:
        benign_sql, _ = index.writer.search_sql(
            1, filtered_query(EHR_A, [_filter_with(field, "benign")], k=K)
        )
        for hostile in (*HOSTILE, TOO_LONG_TO_STORE):
            f = _filter_with(field, hostile)
            sql, args = index.writer.search_sql(1, filtered_query(EHR_A, [f], k=K))
            assert sql.encode() == benign_sql.encode()
            assert hostile in args
            for store in (index.writer, index.reader):
                for tier in (0, 1):
                    want = expected(records, tier, [f], include_past=True)
                    got = await selected(store, tier, [f], include_past=True)
                    assert got == want, (field, hostile)
            # A hostile value selects exactly the record stored with it, as data.
            stored_with_it = expected(hostile_records(), 1, [f], include_past=False)
            assert len(stored_with_it) == (0 if hostile == TOO_LONG_TO_STORE else 1)
            assert stored_with_it <= await selected(index.reader, 1, [f], include_past=False)

    assert await _state(index) == before


# --- Rule 6: a filter in Tier 0 or 1 never depends on Tier 2 -----------------------------------


async def test_tier2_rows_never_change_a_filtered_result_below_tier2(index: Index) -> None:
    records = corpus()
    await store_all(index.writer, records)
    filters = [*singles(), StructuredFilter()]
    without = {
        (i, tier): await selected(index.reader, tier, [f], include_past=True)
        for i, f in enumerate(filters)
        for tier in (0, 1)
    }

    twins = tier2_twins()
    await store_all(index.writer, twins)
    assert await index.admin.fetchval("SELECT count(*) FROM tier2.records") == len(twins)
    for i, f in enumerate(filters):
        for tier in (0, 1):
            # The reader has no privilege on any tier2 table: a statement that
            # touched one would be refused, not answered.
            assert await selected(index.reader, tier, [f], include_past=True) == without[i, tier]
            assert await selected(index.writer, tier, [f], include_past=True) == without[i, tier]
        # The writer sees the twins in Tier 2, where the filter means the same.
        assert await selected(index.writer, 2, [f], include_past=False) == expected(
            twins, 2, [f], include_past=False
        )
        with pytest.raises(TierAccessError):
            await selected(index.reader, 2, [f], include_past=False)
