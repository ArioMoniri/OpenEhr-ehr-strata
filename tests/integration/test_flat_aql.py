"""The flat AQL mode against a real EHRbase 2.40.0 (issue 36; ADR-0022).

Criterion 1: each query of the library runs on EHRbase 2.40.0 and returns
what it documents.
Criterion 2: results are ordered by entry time, newest first, and carry the
composition UID of the AQL row and an entry path that resolves, in the
composition fetched again by that UID, to the same entry.
Criterion 3: the mode does not touch the index database: with the index
database stopped it gives the same result.

And the whole conformance suite, on compositions committed to EHRbase. The
suite's corpus is records with tiers; here it is built the other way round,
from what EHRbase stores: eleven compositions of the EHRbase test template
(``support.aql_compositions``) in three fresh EHRs, each composition read
back by its version through the REST API (not through AQL), flattened, and
tiered with the shipped rule file at ``AS_OF`` and a synthetic override
file. The retriever reads the same EHRbase through AQL alone.

How the suite's sub-corpora are expressed. The suite also builds the
retriever over the corpus without Tier 2 and over some EHRs only, next to
the full one, and calls both in turn; one EHRbase cannot hold two versions
of an EHR at once. Each build therefore reads EHRbase through ``CdrView``,
which runs every query on EHRbase unchanged and keeps the rows of the
compositions whose records are in the corpus it was built for. Every Tier 2
record here is in a composition of its own, so each sub-corpus is a set of
whole compositions, and the build checks that the view holds exactly the
corpus's records. Over the full corpus the view drops nothing: the EHRs are
new and hold exactly these compositions. What the suite then proves against
the real CDR: the queries, the paging, the canonical JSON that ``SELECT c``
returns, the flattener and the rules on it, and the retrieval over it. A
Tier 2 entry that shares a composition with other entries cannot be dropped
by a view; ``test_a_tier2_entry_in_a_shared_composition_leaks_nothing``
covers that case on EHRbase directly.

The test template models nothing clinical; every text is a synthetic
placeholder.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest

from ehr_strata.canonical import fetch_entry, flatten
from ehr_strata.contracts import (
    CanonicalRecord,
    IndexVersion,
    RetrievalRequest,
    Scope,
    Tier,
    TierAssignment,
)
from ehr_strata.embed.serialise import serialise
from ehr_strata.openehr import AqlResult, ConflictError, OpenEhrClient, OpenEhrError
from ehr_strata.retrieval.aql_library import (
    COLUMNS,
    COMPOSITIONS_OF_EHR,
    COMPOSITIONS_WITH_ENTRY,
    RM_TYPES,
)
from ehr_strata.retrieval.flat_aql import FlatAqlRetriever, RuleTiering
from ehr_strata.tiers import OverrideSet, load_rules
from support.aql_compositions import (
    ELEMENT_NAME,
    OBSERVATION,
    MinimalEntry,
    minimal_composition,
    quantity_value,
    text_value,
)
from support.archetype_values import ACCEPTED, REJECTED, UNKNOWN_RM_TYPES
from support.retriever_suite import RetrievalCorpus, RetrieverCase, RetrieverSuite

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
RULES = load_rules()
QUESTION = "alpha marker"
SINGLE = f"/content[{OBSERVATION}]"
PAGE_SIZE = 3
"""Small, so that the retriever pages through every EHR's compositions."""


@dataclass(frozen=True)
class Planned:
    """One composition of the suite's corpus: one entry, and an override if any."""

    ehr: str
    label: str
    time: str
    value: Mapping[str, Any]
    relative: bool = False
    pinned: tuple[list[int], str | None] | None = None


def _text(label: str) -> Mapping[str, Any]:
    return text_value(f"SYNTHETIC {label} value")


LAYOUT: tuple[Planned, ...] = (
    # EHR A, the requested one. By the rules: Tier 0 (recent entries of an
    # archetype the rule file does not know), Tier 2 (a relative's entry),
    # unassigned (old). By override: the past band, Tiers 0 and 1, Tier 1.
    Planned("A", "alpha marker one", "2026-11-28T08:00:00Z", quantity_value(52.0, "ng/L")),
    Planned("A", "alpha marker two", "2026-11-25T08:00:00+02:00", _text("two")),
    Planned(
        "A",
        "alpha marker earlier",
        "2019-03-01T08:00:00Z",
        quantity_value(30.0, "ng/L"),
        pinned=([0], "past"),
    ),
    Planned(
        "A", "alpha marker both", "2026-11-20T08:00:00Z", _text("both"), pinned=([0, 1], "current")
    ),
    Planned(
        "A", "alpha marker chronic", "2025-06-01T08:00:00Z", _text("chronic"), pinned=([1], None)
    ),
    Planned("A", "alpha marker relative", "2026-11-27T08:00:00Z", _text("relative"), relative=True),
    Planned("A", "alpha marker unassigned", "2018-01-01T08:00:00Z", _text("unassigned")),
    Planned("A", "beta unrelated", "2026-11-29T08:00:00Z", _text("beta")),
    # EHRs B and C, which the scopes of several EHRs include or leave out.
    Planned("B", "alpha marker in b", "2026-11-28T08:00:00Z", quantity_value(60.0, "ng/L")),
    Planned("B", "alpha marker relative b", "2026-11-28T08:00:00Z", _text("rb"), relative=True),
    Planned("C", "alpha marker in c", "2025-01-01T08:00:00Z", _text("c"), pinned=([1], None)),
)


@dataclass(frozen=True)
class Loaded:
    """What was committed to EHRbase, and the corpus read back from it."""

    ehrs: Mapping[str, UUID]
    uids: Mapping[str, str]
    """Composition version UID by label."""
    tiering: RuleTiering
    corpus: RetrievalCorpus
    records_by_uid: Mapping[str, tuple[str, ...]]


def _override(
    n: int, uid: str, tiers: list[int], band: str | None, path: str = SINGLE
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "override_id": f"OV-SYNTHETIC-{n}",
        "versioned_object_id": uid.split("::")[0],
        "entry_path": path,
        "tiers": tiers,
        "author": "clinician-0001",
        "time": "2026-11-30T14:00:00Z",
        "reason": "SYNTHETIC test override",
    }
    if band is not None:
        document["band"] = band
    return document


async def _upload_template(client: OpenEhrClient, repo_root: Path) -> None:
    with contextlib.suppress(ConflictError):  # already on the server
        await client.upload_template((repo_root / TEMPLATE_FILE).read_text(encoding="utf-8"))


async def _commit(client: OpenEhrClient, ehr_id: UUID, entries: Sequence[MinimalEntry]) -> str:
    composition = minimal_composition(entries, start_time=entries[0].time)
    return (await client.create_composition(ehr_id, composition)).uid


async def _read_back(client: OpenEhrClient, ehr_id: UUID, uid: str) -> tuple[CanonicalRecord, ...]:
    """Flatten the composition version read through the REST API, not AQL."""
    version = await client.get_version(ehr_id, uid)
    result = flatten(version.data, ehr_id=ehr_id, time_committed=version.time_committed)
    assert result.diagnostics == ()
    return result.records


async def _load(base_url: str, repo_root: Path) -> Loaded:
    async with OpenEhrClient(base_url) as client:
        await _upload_template(client, repo_root)
        ehrs = {label: (await client.create_ehr()).ehr_id for label in "ABC"}
        uids: dict[str, str] = {}
        for planned in LAYOUT:
            entry = MinimalEntry(
                name=f"SYNTHETIC {planned.label}",
                value=planned.value,
                time=planned.time,
                relative=planned.relative,
            )
            uids[planned.label] = await _commit(client, ehrs[planned.ehr], [entry])
        pinned = [
            _override(n, uids[p.label], *p.pinned)
            for n, p in enumerate(LAYOUT)
            if p.pinned is not None
        ]
        tiering = RuleTiering(RULES, OverrideSet.from_document({"format": 1, "overrides": pinned}))
        records: list[CanonicalRecord] = []
        assignments: dict[str, TierAssignment] = {}
        texts: dict[str, str] = {}
        by_uid: dict[str, tuple[str, ...]] = {}
        for planned in LAYOUT:
            uid = uids[planned.label]
            read = await _read_back(client, ehrs[planned.ehr], uid)
            by_uid[uid] = tuple(r.record_id for r in read)
            for record in read:
                records.append(record)
                assignments[record.record_id] = tiering.assign(record, AS_OF)
                texts[record.record_id] = serialise(record)
    corpus = RetrievalCorpus(
        records=tuple(records),
        assignments=assignments,
        texts=texts,
        edges=(),
        index_version=IndexVersion(
            rules_version=RULES.version,
            as_of=AS_OF,
            embedding_model_id=None,
            fts_config=None,
            ingestion_watermark=None,
        ),
    )
    return Loaded(ehrs=ehrs, uids=uids, tiering=tiering, corpus=corpus, records_by_uid=by_uid)


@pytest.fixture(scope="module")
def loaded(stack: Any, repo_root: Path) -> Loaded:
    """Commit the layout to EHRbase once for the module and read the corpus back."""
    found = asyncio.run(_load(stack.ehrbase_url, repo_root))
    by_label = {
        p.label: found.corpus.assignments[found.records_by_uid[found.uids[p.label]][0]]
        for p in LAYOUT
    }
    # The layout is what the suite needs: every tier and the past band in EHR A.
    assert by_label["alpha marker one"].tiers == {0}
    assert by_label["alpha marker earlier"].band == "past"
    assert by_label["alpha marker both"].tiers == {0, 1}
    assert by_label["alpha marker chronic"].tiers == {1}
    assert by_label["alpha marker relative"].tiers == {2}
    assert by_label["alpha marker unassigned"].tiers == frozenset()
    return found


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(stack.ehrbase_url) as opened:
        yield opened


class CdrView:
    """EHRbase as if it held only the compositions in ``allowed``; see the module docstring."""

    def __init__(self, client: OpenEhrClient, allowed: frozenset[str]) -> None:
        self._client = client
        self._allowed = allowed

    async def query_all(
        self, q: str, parameters: Mapping[str, Any] | None = None, *, page_size: int = 1000
    ) -> AqlResult:
        result = await self._client.query_all(q, parameters, page_size=page_size)
        uid = result.column_names.index("uid")
        rows = tuple(row for row in result.rows if row[uid] in self._allowed)
        return AqlResult(columns=result.columns, rows=rows)


def builder(loaded: Loaded, client: OpenEhrClient) -> Any:
    async def build(corpus: RetrievalCorpus) -> FlatAqlRetriever:
        allowed = frozenset(r.provenance.composition_uid for r in corpus.records)
        held = {key for uid in allowed for key in loaded.records_by_uid[uid]}
        assert held == set(corpus.assignments), "the view does not hold exactly the corpus"
        return FlatAqlRetriever(
            CdrView(client, allowed), loaded.tiering, as_of=AS_OF, page_size=PAGE_SIZE
        )

    return build


def request(loaded: Loaded, **changes: Any) -> RetrievalRequest:
    fields = {"ehr_id": loaded.ehrs["A"], "question": QUESTION, "mode": "flat_aql"}
    return RetrievalRequest.model_validate(fields | changes)


ABOVE_40 = {"quantity": {"name": ELEMENT_NAME, "operator": ">", "magnitude": 40.0, "units": "ng/L"}}


class TestFlatAqlOnEhrbase(RetrieverSuite):
    @pytest.fixture
    def case(self, loaded: Loaded, client: OpenEhrClient) -> RetrieverCase:
        return RetrieverCase(
            build=builder(loaded, client),
            corpus=loaded.corpus,
            request=request(loaded),
            filtered=request(loaded, filters=[ABOVE_40]),
        )


def full(loaded: Loaded, tiers: frozenset[Tier] = frozenset({0, 1, 2})) -> Scope:
    return Scope(tiers=tiers, ehr_ids=frozenset(loaded.ehrs.values()))


# --- criterion 1 -------------------------------------------------------------------


async def test_each_query_of_the_library_runs_on_ehrbase(
    loaded: Loaded, client: OpenEhrClient
) -> None:
    ehr = str(loaded.ehrs["A"])
    in_a = {loaded.uids[p.label] for p in LAYOUT if p.ehr == "A"}
    every = await client.query_all(COMPOSITIONS_OF_EHR.text, {"ehr_id": ehr}, page_size=2)
    assert every.column_names == COLUMNS == ("ehr_id", "uid", "committed", "composition")
    uids = [row[1] for row in every.rows]
    assert sorted(uids) == sorted(in_a), "each composition of the EHR, each exactly once"
    for row_ehr, uid, committed, composition in every.rows:
        assert row_ehr == ehr
        assert committed["_type"] == "DV_DATE_TIME"
        # SELECT c is the canonical JSON the REST API returns, in document order.
        assert composition == (await client.get_composition(loaded.ehrs["A"], uid)).body
    params = {"ehr_id": ehr, "archetype_id": OBSERVATION}
    with_entry = await client.query_all(COMPOSITIONS_WITH_ENTRY.text, params, page_size=2)
    assert with_entry.column_names == COLUMNS
    assert {row[0] for row in with_entry.rows} == {ehr}
    assert sorted(row[1] for row in with_entry.rows) == sorted(in_a)
    absent = params | {"archetype_id": "openEHR-EHR-OBSERVATION.absent_synthetic.v1"}
    assert (await client.query_all(COMPOSITIONS_WITH_ENTRY.text, absent)).rows == ()
    other = await client.query_all(COMPOSITIONS_OF_EHR.text, {"ehr_id": str(loaded.ehrs["B"])})
    assert not in_a & {row[1] for row in other.rows}
    assert {row[0] for row in other.rows} == {str(loaded.ehrs["B"])}


# --- criterion 2 -------------------------------------------------------------------


async def test_results_come_newest_first_with_the_rows_uid_and_a_path_that_resolves(
    loaded: Loaded, client: OpenEhrClient
) -> None:
    retriever = await builder(loaded, client)(loaded.corpus)
    ctx = await retriever.retrieve(request(loaded), full(loaded))
    rows = await client.query_all(COMPOSITIONS_OF_EHR.text, {"ehr_id": str(loaded.ehrs["A"])})
    from_query = {row[1] for row in rows.rows}
    assert ctx.ranked()
    for tier in (0, 1, 2):
        times = [i.entry_time for i in ctx.in_tier(tier)]
        assert None not in times
        assert times == sorted(times, reverse=True)  # type: ignore[type-var]
    for item in ctx.ranked():
        assert item.provenance.composition_uid in from_query
        node = await fetch_entry(client, item.provenance)
        record = loaded.corpus.record(item.record_id)
        assert node["name"]["value"] == record.name
        assert item.text == serialise(record)


# --- criterion 3 -------------------------------------------------------------------


def _compose(repo_root: Path, *args: str) -> None:
    subprocess.run(
        ["docker", "compose", *args], cwd=repo_root, check=True, capture_output=True, timeout=300
    )


async def _index_answers(dsn: str) -> bool:
    try:
        connection = await asyncpg.connect(dsn, timeout=3.0)
    except (OSError, asyncpg.PostgresError, TimeoutError):
        return False
    await connection.close()
    return True


async def test_the_mode_answers_with_the_index_database_stopped(
    loaded: Loaded, client: OpenEhrClient, repo_root: Path, index_dsn: str
) -> None:
    retriever = await builder(loaded, client)(loaded.corpus)
    req = request(loaded)
    before = await retriever.retrieve(req, full(loaded))
    try:
        _compose(repo_root, "stop", "index-db")
        assert not await _index_answers(index_dsn), "the index database still answers"
        during = await retriever.retrieve(req, full(loaded))
        filtered = await retriever.retrieve(request(loaded, filters=[ABOVE_40]), full(loaded))
    finally:
        _compose(repo_root, "up", "-d", "--wait", "index-db")
        deadline = time.monotonic() + 120
        while not await _index_answers(index_dsn):
            assert time.monotonic() < deadline, "the index database did not come back"
            await asyncio.sleep(0.5)
    assert during == before
    assert filtered.ranked()


# --- project rules 5 and 6 on real compositions ----------------------------------

SECRET = "SYNTHETIC-RELATIVE-SECRET-91c2"


async def test_a_tier2_entry_in_a_shared_composition_leaks_nothing(
    client: OpenEhrClient, repo_root: Path
) -> None:
    await _upload_template(client, repo_root)
    ehr = (await client.create_ehr()).ehr_id
    entries = [
        MinimalEntry("SYNTHETIC alpha self", _text("self"), "2026-11-28T10:00:00Z"),
        MinimalEntry("SYNTHETIC alpha relative", text_value(SECRET), "2026-11-28T10:00:00Z", True),
    ]
    uid = await _commit(client, ehr, entries)
    # Two entries of the archetype: CONTAINS ENTRY gives a row for each, and
    # DISTINCT, which the library's query has, one for the composition.
    params = {"ehr_id": str(ehr), "archetype_id": OBSERVATION}
    with_entry = await client.query_all(COMPOSITIONS_WITH_ENTRY.text, params, page_size=1)
    assert [row[1] for row in with_entry.rows] == [uid]
    per_entry = COMPOSITIONS_WITH_ENTRY.text.replace("SELECT DISTINCT", "SELECT", 1)
    assert [row[1] for row in (await client.query_all(per_entry, params)).rows] == [uid, uid]
    built: list[str] = []

    def spy(record: CanonicalRecord) -> str:
        built.append(record.name)
        return serialise(record)

    retriever = FlatAqlRetriever(client, RuleTiering(RULES), as_of=AS_OF, text=spy)
    req = RetrievalRequest(ehr_id=ehr, question="alpha", mode="flat_aql")
    whole = await retriever.retrieve(
        req, Scope(tiers=frozenset({0, 1, 2}), ehr_ids=frozenset({ehr}))
    )
    (relative,) = whole.tier2
    assert SECRET in relative.text and relative.provenance.composition_uid == uid
    assert sorted(built) == ["SYNTHETIC alpha relative", "SYNTHETIC alpha self"]
    for tiers in (frozenset({0, 1}), frozenset({0}), frozenset({1})):
        built.clear()
        ctx = await retriever.retrieve(req, Scope(tiers=tiers, ehr_ids=frozenset({ehr})))
        # The relative's entry is dropped before its text is built.
        assert "SYNTHETIC alpha relative" not in built
        assert 2 in ctx.withheld_tiers
        assert SECRET not in ctx.model_dump_json()
        assert ctx.tier0 == (whole.tier0 if 0 in tiers else ())
        assert [i.provenance.composition_uid for i in ctx.ranked()] == ([uid] if 0 in tiers else [])


async def test_numbers_are_compared_as_numbers_on_real_compositions(
    client: OpenEhrClient, repo_root: Path
) -> None:
    await _upload_template(client, repo_root)
    ehr = (await client.create_ehr()).ehr_id
    uids = {}
    for magnitude in (9.5, 10.0, 100.0):
        entry = MinimalEntry(
            f"SYNTHETIC alpha {magnitude}",
            quantity_value(magnitude, "ng/L"),
            "2026-11-28T10:00:00Z",
        )
        uids[magnitude] = await _commit(client, ehr, [entry])
    retriever = FlatAqlRetriever(client, RuleTiering(RULES), as_of=AS_OF)
    predicate = {"name": ELEMENT_NAME, "operator": ">", "magnitude": 9.6, "units": "ng/L"}
    req = RetrievalRequest.model_validate(
        {
            "ehr_id": ehr,
            "question": "alpha",
            "mode": "flat_aql",
            "filters": [{"quantity": predicate}],
        }
    )
    ctx = await retriever.retrieve(req, Scope(tiers=frozenset({0, 1}), ehr_ids=frozenset({ehr})))
    # As text "10" and "100" sort before "9.6"; as numbers they are above it.
    assert sorted(i.provenance.composition_uid for i in ctx.ranked()) == sorted(
        [uids[10.0], uids[100.0]]
    )


# --- the review of the first version (PR 104) ------------------------------------


class Recording:
    """EHRbase, with every query the retriever sends and the rows EHRbase gave for it."""

    def __init__(self, client: OpenEhrClient) -> None:
        self._client = client
        self.queries: list[tuple[str, dict[str, Any], int]] = []

    async def query_all(
        self, q: str, parameters: Mapping[str, Any] | None = None, *, page_size: int = 1000
    ) -> AqlResult:
        result = await self._client.query_all(q, parameters, page_size=page_size)
        self.queries.append((q, dict(parameters or {}), len(result.rows)))
        return result


class Tampered:
    """EHRbase, with one column of every row replaced by ``change``."""

    def __init__(self, client: OpenEhrClient, column: str, change: Any) -> None:
        self._client = client
        self._column = column
        self._change = change

    async def query_all(
        self, q: str, parameters: Mapping[str, Any] | None = None, *, page_size: int = 1000
    ) -> AqlResult:
        result = await self._client.query_all(q, parameters, page_size=page_size)
        at = result.column_names.index(self._column)
        rows = tuple(
            (*row[:at], self._change(n, row[at], result.rows), *row[at + 1 :])
            for n, row in enumerate(result.rows)
        )
        return AqlResult(columns=result.columns, rows=rows)


def _by_archetype(loaded: Loaded, archetype: str) -> RetrievalRequest:
    return request(loaded, filters=[{"archetype_node_id": archetype}])


async def test_archetype_values_ehrbase_rejects_are_never_sent_and_accepted_ones_are(
    loaded: Loaded, client: OpenEhrClient
) -> None:
    ehr = str(loaded.ehrs["A"])
    accepted = [*ACCEPTED, *(f"openEHR-EHR-{t}.x.v1" for t in sorted(RM_TYPES))]
    rejected = [*REJECTED, *(f"openEHR-EHR-{t}.x.v1" for t in UNKNOWN_RM_TYPES)]
    # What EHRbase itself answers, sent directly.
    for value in accepted:
        params = {"ehr_id": ehr, "archetype_id": value}
        await client.query_all(COMPOSITIONS_WITH_ENTRY.text, params)
    refused = []
    for value in rejected:
        with pytest.raises(OpenEhrError) as raised:
            await client.query_all(
                COMPOSITIONS_WITH_ENTRY.text, {"ehr_id": ehr, "archetype_id": value}
            )
        refused.append(raised.value.status)
    assert set(refused) == {400}
    # The retriever: a rejected value gives an empty result, no error and no query.
    cdr = Recording(client)
    retriever = FlatAqlRetriever(cdr, loaded.tiering, as_of=AS_OF)
    for value in rejected:
        ctx = await retriever.retrieve(_by_archetype(loaded, value), full(loaded))
        assert ctx.ranked() == () and ctx.searched_tiers == (0, 1, 2)
    assert cdr.queries == []
    for value in accepted:
        await retriever.retrieve(_by_archetype(loaded, value), full(loaded))
    assert [p["archetype_id"] for _, p, _ in cdr.queries] == accepted


async def test_an_archetype_filter_narrows_the_compositions_ehrbase_returns(
    loaded: Loaded, client: OpenEhrClient
) -> None:
    cdr = Recording(client)
    retriever = FlatAqlRetriever(cdr, loaded.tiering, as_of=AS_OF)
    found = await retriever.retrieve(_by_archetype(loaded, OBSERVATION), full(loaded))
    assert found.ranked()
    absent = "openEHR-EHR-OBSERVATION.absent_synthetic.v1"
    assert (await retriever.retrieve(_by_archetype(loaded, absent), full(loaded))).ranked() == ()
    in_a = sum(p.ehr == "A" for p in LAYOUT)
    ehr = str(loaded.ehrs["A"])
    assert cdr.queries == [
        (COMPOSITIONS_WITH_ENTRY.text, {"ehr_id": ehr, "archetype_id": OBSERVATION}, in_a),
        (COMPOSITIONS_WITH_ENTRY.text, {"ehr_id": ehr, "archetype_id": absent}, 0),
    ]


async def test_the_question_selects_the_entries_on_ehrbase(
    loaded: Loaded, client: OpenEhrClient
) -> None:
    retriever = FlatAqlRetriever(client, loaded.tiering, as_of=AS_OF)
    beta = loaded.uids["beta unrelated"]
    alpha = await retriever.retrieve(request(loaded), full(loaded))
    assert alpha.ranked() and beta not in {i.provenance.composition_uid for i in alpha.ranked()}
    only = await retriever.retrieve(request(loaded, question="beta"), full(loaded))
    assert [i.provenance.composition_uid for i in only.ranked()] == [beta]
    none = await retriever.retrieve(request(loaded, question="gamma"), full(loaded))
    assert none.ranked() == ()


async def test_a_row_whose_uid_or_ehr_is_not_the_compositions_gives_no_item(
    loaded: Loaded, client: OpenEhrClient
) -> None:
    req = request(loaded)
    plain = await FlatAqlRetriever(client, loaded.tiering, as_of=AS_OF).retrieve(req, full(loaded))
    assert plain.ranked()

    def next_uid(n: int, value: Any, rows: Sequence[Any]) -> Any:
        return rows[(n + 1) % len(rows)][1]

    def other_ehr(n: int, value: Any, rows: Sequence[Any]) -> Any:
        return str(loaded.ehrs["B"])

    for tampered in (Tampered(client, "uid", next_uid), Tampered(client, "ehr_id", other_ehr)):
        retriever = FlatAqlRetriever(tampered, loaded.tiering, as_of=AS_OF)
        assert (await retriever.retrieve(req, full(loaded))).ranked() == ()


async def test_an_override_that_cannot_be_applied_withholds_its_composition_on_ehrbase(
    client: OpenEhrClient, repo_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await _upload_template(client, repo_root)
    ehr = (await client.create_ehr()).ehr_id
    entries = [
        MinimalEntry("SYNTHETIC alpha self", _text("self"), "2026-11-28T10:00:00Z"),
        MinimalEntry("SYNTHETIC alpha relative", text_value(SECRET), "2026-11-28T10:00:00Z", True),
    ]
    uid = await _commit(client, ehr, entries)
    other = await _commit(
        client, ehr, [MinimalEntry("SYNTHETIC alpha other", _text("other"), "2026-11-27T10:00:00Z")]
    )
    relative = f"/content[{OBSERVATION},'SYNTHETIC alpha relative']"
    conflict = _override(1, uid, [0], "current", relative)  # out of Tier 2: OverrideConflictError
    tiering = RuleTiering(RULES, OverrideSet.from_document({"format": 1, "overrides": [conflict]}))
    retriever = FlatAqlRetriever(client, tiering, as_of=AS_OF)
    req = RetrievalRequest(ehr_id=ehr, question="alpha", mode="flat_aql")
    for tiers in (frozenset({0, 1, 2}), frozenset({0, 1}), frozenset({0})):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="ehr_strata.retrieval"):
            ctx = await retriever.retrieve(req, Scope(tiers=tiers, ehr_ids=frozenset({ehr})))
        assert [i.provenance.composition_uid for i in ctx.ranked()] == [other]
        (warning,) = [r for r in caplog.records if r.name == "ehr_strata.retrieval"]
        assert uid in warning.getMessage()
        assert "OverrideConflictError" in warning.getMessage()
        assert "SYNTHETIC" not in caplog.text and SECRET not in caplog.text
