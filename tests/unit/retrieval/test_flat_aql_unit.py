"""Unit tests for the flat AQL mode (issue 36; ADR-0022, ADR-0021, ADR-0013).

Criterion 1: each query of the library is chosen by the request's
structured filters and documented with the paths it reads; values are
parameters, never query text. (That each runs on EHRbase 2.40.0 is
``tests/integration/test_flat_aql.py``.)
Criterion 2: results are ordered by entry time, newest first, and carry the
composition UID of the AQL row and the entry path the flattener gives in
the composition that row returned (document order, never row position).
Criterion 3: the mode reads no index (no index, embedding or database
import, no clock); with the index database stopped it still answers
(integration test).

The retriever runs here over ``support.aql_compositions.FakeCdr``, which
answers the library's queries over compositions held in memory. For the
conformance suite, whose corpus is records rather than compositions, the
CDR holds one placeholder composition per record group and the retriever is
given a flattener and a tiering that return the corpus's records and
assignments: the suite then checks the retrieval logic. The rest of the
tests use real canonical JSON, the real flattener and the shipped rule
file, and the integration tests run the whole suite against EHRbase.
"""

from __future__ import annotations

import ast
import itertools
import json
import logging
import subprocess
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.canonical import FlattenResult, resolve_entry
from ehr_strata.contracts import (
    CanonicalRecord,
    EhrAccessError,
    QuantityPredicate,
    RetrievalRequest,
    Retriever,
    Scope,
    StructuredFilter,
    Tier,
    TierAssignment,
)
from ehr_strata.embed.serialise import serialise
from ehr_strata.openehr import AqlColumn, AqlResult
from ehr_strata.retrieval import flat_aql
from ehr_strata.retrieval.aql_library import (
    COLUMNS,
    COMPOSITIONS_OF_EHR,
    COMPOSITIONS_WITH_ENTRY,
    LIBRARY,
    RM_TYPES,
    accepts_archetype_id,
    select_query,
)
from ehr_strata.retrieval.filters import FilterValueError
from ehr_strata.retrieval.flat_aql import (
    UNDATED_SCORE,
    FlatAqlRetriever,
    RuleTiering,
    question_terms,
    time_score,
)
from ehr_strata.tiers import OverrideSet, load_rules
from support.aql_compositions import COLUMNS as CDR_COLUMNS
from support.aql_compositions import (
    ELEMENT_NAME,
    OBSERVATION,
    FakeCdr,
    MinimalEntry,
    StoredComposition,
    minimal_composition,
    quantity_value,
    text_value,
)
from support.archetype_values import ACCEPTED, REJECTED, UNKNOWN_RM_TYPES
from support.fake_retriever import (
    EHR_A,
    EHR_B,
    standard_corpus,
    standard_filtered_request,
    standard_request,
)
from support.index_examples import make_assignment, make_record
from support.retriever_suite import RetrievalCorpus, RetrieverCase, RetrieverSuite

pytestmark = pytest.mark.anyio

ALL: frozenset[Tier] = frozenset({0, 1, 2})
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
SYSTEM = "local.ehrbase.org"
COMMITTED = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
RULES = load_rules()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- the conformance suite over the standard corpus ------------------------------


class CorpusTiering:
    """The corpus's own assignments, under the corpus's rules version."""

    def __init__(self, corpus: RetrievalCorpus) -> None:
        self.corpus = corpus
        self.rules_version = corpus.version().rules_version

    def assign(self, record: CanonicalRecord, as_of: datetime) -> TierAssignment:
        return self.corpus.assignments[record.record_id]


def _placeholder(uid: str, records: Sequence[CanonicalRecord]) -> dict[str, Any]:
    """A composition that stands for ``records``; only the flattener below reads it."""
    return {
        "_type": "COMPOSITION",
        "uid": {"_type": "OBJECT_VERSION_ID", "value": uid},
        "archetype_node_id": "openEHR-EHR-COMPOSITION.placeholder.v0",
        "name": text_value("placeholder"),
        "content": [
            {
                "_type": r.rm_type,
                "name": text_value(r.name),
                "archetype_node_id": r.provenance.archetype_node_id,
            }
            for r in records
        ],
    }


async def build(corpus: RetrievalCorpus) -> FlatAqlRetriever:
    """The flat AQL retriever over a CDR whose compositions give exactly ``corpus``."""
    groups: dict[str, list[CanonicalRecord]] = defaultdict(list)
    for record in corpus.records:
        groups[record.provenance.composition_uid].append(record)
    stored = [
        StoredComposition(
            ehr_id=records[0].provenance.ehr_id,
            uid=uid,
            time_committed=records[0].provenance.time_committed,
            body=_placeholder(uid, records),
        )
        for uid, records in groups.items()
    ]

    def flattener(
        composition: object, *, ehr_id: UUID, time_committed: datetime, composition_uid: str
    ) -> FlattenResult:
        return FlattenResult(records=tuple(groups.get(composition_uid, ())), diagnostics=())

    return FlatAqlRetriever(
        FakeCdr(stored),
        CorpusTiering(corpus),
        as_of=corpus.version().as_of,
        text=lambda record: corpus.texts[record.record_id],
        flattener=flattener,
    )


class TestFlatAqlRetrieverSuite(RetrieverSuite):
    @pytest.fixture
    def case(self) -> RetrieverCase:
        return RetrieverCase(
            build=build,
            corpus=standard_corpus(),
            request=standard_request("flat_aql"),
            filtered=standard_filtered_request("flat_aql"),
        )


# --- helpers over real canonical JSON --------------------------------------------


def uid_of(n: int) -> str:
    return f"{UUID(int=0xA0000000_0000_4000_8000_000000000000 + n)}::{SYSTEM}::1"


def stored(
    n: int,
    entries: Sequence[MinimalEntry],
    *,
    ehr_id: UUID = EHR_A,
    committed: datetime = COMMITTED,
) -> StoredComposition:
    uid = uid_of(n)
    body = minimal_composition(entries, start_time=entries[0].time, uid=uid)
    return StoredComposition(ehr_id=ehr_id, uid=uid, time_committed=committed, body=body)


def entry(name: str, when: str, value: Mapping[str, Any] | None = None, **kw: Any) -> MinimalEntry:
    return MinimalEntry(name=name, value=value or text_value(f"{name} value"), time=when, **kw)


def real(
    *compositions: StoredComposition, overrides: OverrideSet | None = None, as_of: datetime = AS_OF
) -> tuple[FlatAqlRetriever, FakeCdr]:
    cdr = FakeCdr(list(compositions))
    tiering = RuleTiering(RULES) if overrides is None else RuleTiering(RULES, overrides)
    return FlatAqlRetriever(cdr, tiering, as_of=as_of), cdr


def ask(question: str = "alpha", **changes: Any) -> RetrievalRequest:
    return RetrievalRequest.model_validate(
        {"ehr_id": EHR_A, "question": question, "mode": "flat_aql"} | changes
    )


def scope(tiers: frozenset[Tier] = ALL, ehrs: frozenset[UUID] = frozenset({EHR_A})) -> Scope:
    return Scope(tiers=tiers, ehr_ids=ehrs)


def override(n: int, path: str, tiers: list[int], band: str | None = None) -> dict[str, Any]:
    document: dict[str, Any] = {
        "override_id": f"OV-{n}-{len(path)}",
        "versioned_object_id": uid_of(n).split("::")[0],
        "entry_path": path,
        "tiers": tiers,
        "author": "clinician-0001",
        "time": "2026-11-30T14:00:00Z",
        "reason": "SYNTHETIC test override",
    }
    if band is not None:
        document["band"] = band
    return document


def overrides(*items: dict[str, Any]) -> OverrideSet:
    return OverrideSet.from_document({"format": 1, "overrides": list(items)})


SINGLE = f"/content[{OBSERVATION}]"


# --- criterion 1: the library ----------------------------------------------------


def test_the_library_is_two_documented_queries_over_rm_paths_only() -> None:
    assert LIBRARY == (COMPOSITIONS_OF_EHR, COMPOSITIONS_WITH_ENTRY)
    assert COLUMNS == ("ehr_id", "uid", "committed", "composition")
    assert tuple(c.name for c in CDR_COLUMNS) == COLUMNS
    for query in LIBRARY:
        assert query.name and query.description
        assert query.reads, f"{query.name} documents no path it reads"
        for path in query.reads:
            assert path in query.text, f"{query.name} documents {path!r}, which it does not read"
        assert "$ehr_id" in query.text
        # Every value is a parameter; no archetype ID is written into a query.
        assert "openEHR-EHR-" not in query.text
    assert "$archetype_id" in COMPOSITIONS_WITH_ENTRY.text
    assert "$archetype_id" not in COMPOSITIONS_OF_EHR.text


def test_the_filters_select_the_query() -> None:
    lab = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
    other = "openEHR-EHR-OBSERVATION.blood_pressure.v2"
    ehr = str(EHR_A)
    troponin = QuantityPredicate(name="Troponin", operator=">", magnitude=1.0, units="ng/L")
    assert select_query(EHR_A, ()) == (COMPOSITIONS_OF_EHR, {"ehr_id": ehr})
    assert select_query(EHR_A, (StructuredFilter(quantity=troponin),)) == (
        COMPOSITIONS_OF_EHR,
        {"ehr_id": ehr},
    )
    by_archetype = (StructuredFilter(archetype_node_id=lab),)
    assert select_query(EHR_A, by_archetype) == (
        COMPOSITIONS_WITH_ENTRY,
        {"ehr_id": ehr, "archetype_id": lab},
    )
    twice = (StructuredFilter(archetype_node_id=lab), StructuredFilter(archetype_node_id=lab))
    assert select_query(EHR_A, twice) == (
        COMPOSITIONS_WITH_ENTRY,
        {"ehr_id": ehr, "archetype_id": lab},
    )
    # No entry has two archetypes: such filters select nothing, and nothing is queried.
    both = (StructuredFilter(archetype_node_id=lab), StructuredFilter(archetype_node_id=other))
    assert select_query(EHR_A, both) is None


async def test_an_archetype_filter_reaches_the_cdr_as_a_parameter_only() -> None:
    hostile = "openEHR-EHR-OBSERVATION.x' OR 1=1 --"
    retriever, cdr = real(stored(1, [entry("SYNTHETIC alpha", "2026-11-28T10:00:00Z")]))
    req = ask(filters=[{"archetype_node_id": hostile}])
    ctx = await retriever.retrieve(req, scope())
    assert ctx.ranked() == ()
    assert cdr.queries == [
        (COMPOSITIONS_WITH_ENTRY.text, {"ehr_id": str(EHR_A), "archetype_id": hostile})
    ]


async def test_a_value_no_record_can_hold_is_refused_before_any_query() -> None:
    retriever, cdr = real(stored(1, [entry("SYNTHETIC alpha", "2026-11-28T10:00:00Z")]))
    with pytest.raises(FilterValueError):
        await retriever.retrieve(ask(filters=[{"archetype_node_id": "x\x00y"}]), scope())
    assert cdr.queries == []


async def test_an_archetype_filter_selects_the_compositions_with_such_an_entry() -> None:
    retriever, cdr = real(stored(1, [entry("SYNTHETIC alpha", "2026-11-28T10:00:00Z")]))
    req = ask(filters=[{"archetype_node_id": OBSERVATION}])
    ctx = await retriever.retrieve(req, scope())
    assert [i.provenance.composition_uid for i in ctx.ranked()] == [uid_of(1)]
    assert [q for q, _ in cdr.queries] == [COMPOSITIONS_WITH_ENTRY.text]


async def test_contradictory_archetype_filters_query_nothing() -> None:
    retriever, cdr = real(stored(1, [entry("SYNTHETIC alpha", "2026-11-28T10:00:00Z")]))
    filters = [{"archetype_node_id": OBSERVATION}, {"archetype_node_id": "openEHR-EHR-X.y.v1"}]
    ctx = await retriever.retrieve(ask(filters=filters), scope())
    assert ctx.ranked() == ()
    assert ctx.searched_tiers == (0, 1, 2)
    assert cdr.queries == []


def test_the_archetype_values_ehrbase_accepts_are_the_ones_queried() -> None:
    # Measured on EHRbase 2.40.0 and checked against it again by the
    # integration tests (support.archetype_values, docs/openehr-client.md).
    assert [v for v in ACCEPTED if not accepts_archetype_id(v)] == []
    assert [v for v in REJECTED if accepts_archetype_id(v)] == []
    assert all(accepts_archetype_id(f"openEHR-EHR-{t}.x.v1") for t in RM_TYPES)
    assert not any(accepts_archetype_id(f"openEHR-EHR-{t}.x.v1") for t in UNKNOWN_RM_TYPES)
    assert not RM_TYPES & set(UNKNOWN_RM_TYPES)
    for value in REJECTED:
        assert select_query(EHR_A, (StructuredFilter(archetype_node_id=value),)) is None
    for value in ACCEPTED:
        assert select_query(EHR_A, (StructuredFilter(archetype_node_id=value),)) == (
            COMPOSITIONS_WITH_ENTRY,
            {"ehr_id": str(EHR_A), "archetype_id": value},
        )


async def test_an_archetype_value_ehrbase_rejects_gives_nothing_and_queries_nothing() -> None:
    retriever, cdr = real(stored(1, [entry("SYNTHETIC alpha", "2026-11-28T10:00:00Z")]))
    for value in REJECTED:
        ctx = await retriever.retrieve(ask(filters=[{"archetype_node_id": value}]), scope())
        assert ctx.ranked() == ()
        assert ctx.searched_tiers == (0, 1, 2)
    assert cdr.queries == []
    for value in ACCEPTED:
        await retriever.retrieve(ask(filters=[{"archetype_node_id": value}]), scope())
    assert [p["archetype_id"] for _, p in cdr.queries] == list(ACCEPTED)


# --- criterion 2: order, UID and path --------------------------------------------


def test_the_score_is_the_entry_time_and_undated_entries_come_last() -> None:
    early = datetime(2019, 3, 1, 8, 0, tzinfo=UTC)
    late = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    assert time_score(early) < time_score(late)
    assert time_score(late) == (late - datetime(1970, 1, 1, tzinfo=UTC)).total_seconds()
    assert time_score(late + timedelta(microseconds=1)) > time_score(late)
    # The same instant in another offset scores the same.
    assert time_score(late.astimezone(timezone(timedelta(hours=-5)))) == time_score(late)
    assert time_score(None) == UNDATED_SCORE
    assert time_score(datetime(1, 1, 1, tzinfo=UTC)) > UNDATED_SCORE


async def test_items_are_ordered_by_entry_time_newest_first() -> None:
    times = ["2026-11-20T08:00:00Z", "2026-11-29T08:00:00+05:00", "2026-11-25T08:00:00Z"]
    compositions = [stored(n, [entry(f"SYNTHETIC alpha {n}", t)]) for n, t in enumerate(times)]
    retriever, _ = real(*compositions)
    ctx = await retriever.retrieve(ask(), scope())
    assert [i.provenance.composition_uid for i in ctx.tier0] == [uid_of(1), uid_of(2), uid_of(0)]
    entry_times = [i.entry_time for i in ctx.tier0]
    assert entry_times == sorted(entry_times, reverse=True)  # type: ignore[type-var]
    assert [i.score for i in ctx.tier0] == [time_score(t) for t in entry_times]


async def test_undated_records_rank_below_dated_ones_and_ties_go_by_record_id() -> None:
    dated = [make_record(n) for n in (1, 2)]  # the same entry time
    undated = make_record(3, entry_time=None)
    corpus = RetrievalCorpus(
        records=(*dated, undated),
        assignments={r.record_id: make_assignment(r, {1}) for r in (*dated, undated)},
        texts={r.record_id: "alpha" for r in (*dated, undated)},
        edges=(),
        index_version=standard_corpus().index_version,
    )
    retriever = await build(corpus)
    ctx = await retriever.retrieve(ask(), scope())
    assert [i.record_id for i in ctx.tier1] == [
        *sorted(r.record_id for r in dated),
        undated.record_id,
    ]
    assert ctx.tier1[-1].score == UNDATED_SCORE


async def test_the_uid_is_the_rows_and_the_path_is_the_flatteners_in_document_order() -> None:
    # Three siblings with the same node id and name: their paths differ only
    # in #<n>, the position in canonical JSON document order (ADR-0021).
    entries = [
        entry("SYNTHETIC alpha same", "2026-11-28T10:00:00Z", text_value(f"SYNTHETIC-{n}"))
        for n in ("first", "second", "third")
    ]
    composition = stored(7, entries)
    retriever, _ = real(composition)
    ctx = await retriever.retrieve(ask(), scope())
    items = ctx.ranked()
    assert len(items) == 3
    by_path = {i.provenance.entry_path: i for i in items}
    assert sorted(by_path) == [
        f"/content[{OBSERVATION},'SYNTHETIC alpha same']#{n}" for n in (1, 2, 3)
    ]
    for path, item in by_path.items():
        assert item.provenance.composition_uid == composition.uid
        assert item.provenance.ehr_id == EHR_A
        node = resolve_entry(composition.body, path)
        element = node["data"]["events"][0]["data"]["items"][0]
        assert item.text.endswith(f"text: {element['value']['value']}")
    # Document order: #1 is the first sibling, #3 the last.
    markers = [by_path[path].text.rsplit(" ", 1)[-1] for path in sorted(by_path)]
    assert markers == ["SYNTHETIC-first", "SYNTHETIC-second", "SYNTHETIC-third"]


async def test_a_composition_whose_uid_is_not_the_rows_gives_no_item() -> None:
    good = stored(1, [entry("SYNTHETIC alpha good", "2026-11-28T10:00:00Z")])
    odd = stored(2, [entry("SYNTHETIC alpha odd", "2026-11-28T10:00:00Z")])
    odd.body["uid"]["value"] = uid_of(3)  # type: ignore[index]
    retriever, _ = real(good, odd)
    ctx = await retriever.retrieve(ask(), scope())
    assert [i.provenance.composition_uid for i in ctx.ranked()] == [good.uid]


class _RowsCdr:
    """A CDR that answers every query with the given rows."""

    def __init__(self, rows: Sequence[tuple[Any, ...]]) -> None:
        self.rows = tuple(rows)

    async def query_all(
        self, q: str, parameters: Mapping[str, Any] | None = None, *, page_size: int = 1000
    ) -> AqlResult:
        return AqlResult(columns=CDR_COLUMNS, rows=self.rows)


async def test_rows_that_cannot_be_read_give_no_item_and_no_error() -> None:
    good = stored(1, [entry("SYNTHETIC alpha good", "2026-11-28T10:00:00Z")])
    other = stored(2, [entry("SYNTHETIC alpha other", "2026-11-28T10:00:00Z")])
    ehr, uid, committed, body = good.row()
    rows = [
        (ehr, uid, committed, body),
        (ehr, other.uid, {"_type": "DV_DATE_TIME", "value": "not a time"}, other.body),
        (ehr, other.uid, None, other.body),
        (ehr, other.uid, committed, "not a composition"),
        (ehr, None, committed, other.body),
        (None, other.uid, committed, other.body),
        ("not an EHR id", other.uid, committed, other.body),
        (ehr, uid, committed, body),  # a row repeated by paging is read once
    ]
    retriever = FlatAqlRetriever(_RowsCdr(rows), RuleTiering(RULES), as_of=AS_OF)
    ctx = await retriever.retrieve(ask(), scope())
    assert [i.provenance.composition_uid for i in ctx.ranked()] == [good.uid]


async def test_a_row_of_another_ehr_gives_no_item() -> None:
    # The EHR is checked per row, on the row's own e/ehr_id/value, against
    # the requested one; the flattener is given the requested EHR, so a
    # check on the records' provenance could not tell.
    mine = stored(1, [entry("SYNTHETIC alpha mine", "2026-11-28T10:00:00Z")])
    theirs = stored(2, [entry("SYNTHETIC alpha theirs", "2026-11-28T10:00:00Z")], ehr_id=EHR_B)
    rows = [mine.row(), theirs.row(), (str(EHR_A).upper(), *mine.row()[1:])]
    retriever = FlatAqlRetriever(_RowsCdr(rows[:2]), RuleTiering(RULES), as_of=AS_OF)
    ctx = await retriever.retrieve(ask(), scope())
    assert [i.provenance.composition_uid for i in ctx.ranked()] == [mine.uid]
    # The same EHR written in capitals is the same EHR.
    retriever = FlatAqlRetriever(_RowsCdr(rows[2:]), RuleTiering(RULES), as_of=AS_OF)
    ctx = await retriever.retrieve(ask(), scope())
    assert [i.provenance.composition_uid for i in ctx.ranked()] == [mine.uid]


async def test_the_rows_are_read_page_by_page() -> None:
    compositions = [
        stored(n, [entry(f"SYNTHETIC alpha {n}", "2026-11-28T10:00:00Z")]) for n in range(5)
    ]
    cdr = FakeCdr(compositions)
    retriever = FlatAqlRetriever(cdr, RuleTiering(RULES), as_of=AS_OF, page_size=2)
    ctx = await retriever.retrieve(ask(), scope())
    assert cdr.pages == [(0, 2), (2, 2), (4, 2)]
    assert sorted(i.provenance.composition_uid for i in ctx.ranked()) == sorted(
        c.uid for c in compositions
    )
    default, cdr = real(*compositions)
    await default.retrieve(ask(), scope())
    assert cdr.pages == [(0, flat_aql.DEFAULT_PAGE_SIZE)]


# --- the question, the filters and the tiers -------------------------------------


def test_question_terms_are_lower_case_runs_of_letters_and_digits() -> None:
    assert question_terms("Alpha-beta, TEXT 52 ng/L?") == frozenset(
        {"alpha", "beta", "text", "52", "ng", "l"}
    )
    assert question_terms("?? --") == frozenset()


async def test_the_question_selects_entries_that_share_a_word_with_it() -> None:
    compositions = [
        stored(1, [entry("SYNTHETIC Alpha marker", "2026-11-28T10:00:00Z")]),
        stored(2, [entry("SYNTHETIC beta marker", "2026-11-28T10:00:00Z")]),
        stored(3, [entry("SYNTHETIC gamma", "2026-11-28T10:00:00Z")]),
    ]
    retriever, _ = real(*compositions)
    names = {
        q: sorted(
            i.provenance.composition_uid
            for i in (await retriever.retrieve(ask(q), scope())).ranked()
        )
        for q in ("alpha", "BETA alpha", "marker", "delta", "!!")
    }
    assert names == {
        "alpha": [uid_of(1)],
        "BETA alpha": [uid_of(1), uid_of(2)],
        "marker": [uid_of(1), uid_of(2)],
        "delta": [],
        "!!": [],
    }


async def test_numeric_filters_compare_numbers_not_text() -> None:
    values = {1: (9.5, "ng/L"), 2: (10.0, "ng/L"), 3: (100.0, "ng/L"), 4: (10.0, "ng/l")}
    compositions = [
        stored(n, [entry(f"SYNTHETIC alpha {n}", "2026-11-28T10:00:00Z", quantity_value(*v))])
        for n, v in values.items()
    ]
    retriever, _ = real(*compositions)

    async def selected(operator: str, magnitude: float, **more: Any) -> list[int]:
        predicate = {"name": ELEMENT_NAME, "operator": operator, "magnitude": magnitude}
        predicate |= {"units": "ng/L"} | more
        ctx = await retriever.retrieve(ask(filters=[{"quantity": predicate}]), scope())
        found = {i.provenance.composition_uid for i in ctx.ranked()}
        return [n for n in values if uid_of(n) in found]

    # As text, "10" < "9.6" and "100" < "9.6"; as numbers neither is.
    assert await selected(">", 9.6) == [2, 3]
    assert await selected("<", 10.0) == [1]
    assert await selected("=", 10.0) == [2]
    assert await selected(">=", 10.0) == [2, 3]
    assert await selected("between", 9.5, magnitude_to=10.0) == [1, 2]
    # Units are compared exactly: "ng/l" is another unit, and nothing is converted.
    predicate = {"name": ELEMENT_NAME, "operator": "=", "magnitude": 10.0, "units": "ng/l"}
    ctx = await retriever.retrieve(ask(filters=[{"quantity": predicate}]), scope())
    assert [i.provenance.composition_uid for i in ctx.ranked()] == [uid_of(4)]
    # The quantity stays structured in the item (project rule 5).
    (item,) = ctx.ranked()
    assert [(q.magnitude, q.units) for q in item.quantities] == [(10.0, "ng/l")]


async def test_time_and_code_filters_are_applied_to_the_flattened_records() -> None:
    compositions = [
        stored(1, [entry("SYNTHETIC alpha early", "2026-11-10T10:00:00Z")]),
        stored(2, [entry("SYNTHETIC alpha late", "2026-11-28T10:00:00Z")]),
    ]
    retriever, _ = real(*compositions)
    window = {"time_from": "2026-11-20T00:00:00Z", "time_to": "2026-11-29T00:00:00Z"}
    ctx = await retriever.retrieve(ask(filters=[window]), scope())
    assert [i.provenance.composition_uid for i in ctx.ranked()] == [uid_of(2)]
    code = {"code": {"terminology": "local", "code": "none", "display": None, "path": "/x"}}
    assert (await retriever.retrieve(ask(filters=[code]), scope())).ranked() == ()


async def test_tiers_are_assigned_at_the_requests_as_of_or_the_configured_instant() -> None:
    # A recent observation of an archetype the rule file does not know is in
    # Tier 0 (both rules read 30 days back from as_of) and unassigned after.
    retriever, _ = real(stored(1, [entry("SYNTHETIC alpha", "2026-11-21T10:00:00Z")]))
    configured = await retriever.retrieve(ask(), scope())
    (item,) = configured.tier0
    assert item.rules_fired == ("T0-RECENT-OBSERVATION-OR-INSTRUCTION", "UNKNOWN-ARCHETYPE-RECENT")
    assert configured.index_version.as_of == AS_OF
    assert configured.index_version.rules_version == RULES.version
    later = AS_OF + timedelta(days=60)
    moved = await retriever.retrieve(ask(as_of=later), scope())
    assert moved.ranked() == ()
    assert moved.index_version.as_of == later == moved.as_of
    assert (moved.index_version.embedding_model_id, moved.index_version.fts_config) == (None, None)
    assert moved.index_version.ingestion_watermark is None


async def test_overrides_place_records_and_a_past_record_may_be_an_entry_item() -> None:
    compositions = [
        stored(1, [entry("SYNTHETIC alpha old", "2019-03-01T08:00:00Z")]),
        stored(2, [entry("SYNTHETIC alpha both", "2026-11-28T08:00:00Z")]),
        stored(3, [entry("SYNTHETIC alpha chronic", "2025-06-01T08:00:00Z")]),
    ]
    pinned = overrides(
        override(1, SINGLE, [0], "past"),
        override(2, SINGLE, [0, 1], "current"),
        override(3, SINGLE, [1]),
    )
    retriever, _ = real(*compositions, overrides=pinned)
    ctx = await retriever.retrieve(ask(), scope())
    assert [(i.provenance.composition_uid, sorted(i.tiers), i.band) for i in ctx.ranked()] == [
        (uid_of(2), [0, 1], "current"),
        (uid_of(3), [1], None),
        (uid_of(1), [0], "past"),
    ]
    assert [i.provenance.composition_uid for i in ctx.tier0] == [uid_of(2), uid_of(1)]
    # Tier 0 out of scope: the record of Tiers 0 and 1 is a Tier 1 item.
    ctx = await retriever.retrieve(ask(), scope(frozenset({1, 2})))
    assert [(i.provenance.composition_uid, sorted(i.tiers)) for i in ctx.tier1] == [
        (uid_of(2), [1]),
        (uid_of(3), [1]),
    ]
    # One item per tier: the record of Tiers 0 and 1 beyond Tier 0's budget is listed in Tier 1.
    ctx = await retriever.retrieve(ask(k_per_tier=1), scope())
    assert [[i.provenance.composition_uid for i in ctx.in_tier(t)] for t in (0, 1, 2)] == [
        [uid_of(2)],
        [uid_of(3)],
        [],
    ]


# --- project rule 6: Tier 2 ------------------------------------------------------

SECRET = "SYNTHETIC-RELATIVE-SECRET-7f3a"


def shared() -> StoredComposition:
    """One composition with an entry about the patient and one about a relative."""
    return stored(
        5,
        [
            entry("SYNTHETIC alpha self", "2026-11-28T10:00:00Z"),
            entry(
                "SYNTHETIC alpha relative",
                "2026-11-28T10:00:00Z",
                text_value(SECRET),
                relative=True,
            ),
        ],
    )


async def test_a_tier2_entry_never_leaks_into_an_item_of_another_tier() -> None:
    retriever, _ = real(shared())
    full = await retriever.retrieve(ask(), scope())
    (relative,) = full.tier2
    assert SECRET in relative.text
    assert relative.rules_fired == ("T2-RELATIVE-SUBJECT",)
    for tiers in (frozenset({0, 1}), frozenset({0}), frozenset({1}), frozenset()):
        ctx = await retriever.retrieve(ask(), scope(tiers))
        assert ctx.withheld_tiers[-1] == 2
        assert SECRET not in ctx.model_dump_json()
        assert "relative" not in " ".join(i.text for i in ctx.ranked())
        assert ctx.tier0 == (full.tier0 if 0 in tiers else ())
    # The patient's own entry is the same item whether or not the caller may read Tier 2.
    (own,) = (await retriever.retrieve(ask(), scope(frozenset({0, 1})))).tier0
    assert own == full.tier0[0]


async def test_an_override_that_cannot_be_applied_gives_no_item_and_no_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    relative_path = f"/content[{OBSERVATION},'SYNTHETIC alpha relative']"
    self_path = f"/content[{OBSERVATION},'SYNTHETIC alpha self']"
    # Out of Tier 2 (OverrideConflictError) and for another archetype (OverrideMismatchError).
    conflict = override(5, relative_path, [0], "current")
    mismatch = override(5, self_path, [1]) | {"archetype_id": "openEHR-EHR-OBSERVATION.other.v1"}
    plain, _ = real(shared())
    broken, _ = real(shared(), overrides=overrides(conflict, mismatch))
    for tiers in (ALL, frozenset({0, 1}), frozenset({0})):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="ehr_strata.retrieval"):
            ctx = await broken.retrieve(ask(), scope(tiers))
        assert ctx.ranked() == ()
        assert len(_warnings(caplog)) == 1
        if 2 not in tiers:
            # A caller without Tier 2 sees the same as with an override on its own entry only.
            only_self, _ = real(shared(), overrides=overrides(mismatch))
            assert ctx == await only_self.retrieve(ask(), scope(tiers))
    assert (await plain.retrieve(ask(), scope())).tier2


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "ehr_strata.retrieval"]


async def test_a_composition_with_an_override_that_cannot_be_applied_gives_no_item_at_all(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # ADR-0019: an override is neither applied nor dropped silently. As the
    # ingestion worker does, the whole composition is withheld: its sibling
    # records too, for every caller, and one warning names the version and
    # the class of the error only.
    relative_path = f"/content[{OBSERVATION},'SYNTHETIC alpha relative']"
    conflict = override(5, relative_path, [0], "current")  # out of Tier 2
    other = stored(6, [entry("SYNTHETIC alpha other", "2026-11-27T10:00:00Z")])
    broken, _ = real(shared(), other, overrides=overrides(conflict))
    without, _ = real(other)
    plain, _ = real(shared(), other)
    for tiers in (ALL, frozenset({0, 1}), frozenset({0}), frozenset({2})):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="ehr_strata.retrieval"):
            ctx = await broken.retrieve(ask(), scope(tiers))
        uids = {i.provenance.composition_uid for i in ctx.ranked()}
        assert uid_of(5) not in uids
        assert ctx == await without.retrieve(ask(), scope(tiers))
        (warning,) = _warnings(caplog)
        assert warning.levelno == logging.WARNING
        message = warning.getMessage()
        assert uid_of(5) in message
        assert "OverrideConflictError" in message
        for content in ("SYNTHETIC", SECRET, "alpha", "relative", OBSERVATION, "clinician"):
            assert content not in message
        assert all(content not in caplog.text for content in ("SYNTHETIC", SECRET))
    # Without the override, the same composition gives both its items.
    assert {i.provenance.composition_uid for i in (await plain.retrieve(ask(), scope())).tier2} == {
        uid_of(5)
    }


async def test_text_is_never_built_for_a_record_outside_the_searched_tiers() -> None:
    built: list[str] = []

    def spy(record: CanonicalRecord) -> str:
        built.append(record.name)
        return serialise(record)

    compositions = [
        shared(),
        stored(6, [entry("SYNTHETIC alpha unassigned", "2018-01-01T10:00:00Z")]),
    ]
    retriever = FlatAqlRetriever(FakeCdr(compositions), RuleTiering(RULES), as_of=AS_OF, text=spy)
    for tiers in (frozenset({0, 1}), frozenset({0}), frozenset({1})):
        built.clear()
        await retriever.retrieve(ask(), scope(tiers))
        assert "SYNTHETIC alpha relative" not in built
        assert "SYNTHETIC alpha unassigned" not in built
    built.clear()
    await retriever.retrieve(ask(max_tier=1), scope())
    assert "SYNTHETIC alpha relative" not in built
    built.clear()
    await retriever.retrieve(ask(), scope())
    assert sorted(built) == ["SYNTHETIC alpha relative", "SYNTHETIC alpha self"]


async def test_nothing_is_queried_when_no_tier_is_searched() -> None:
    retriever, cdr = real(shared())
    for tiers, max_tier, ablations in [
        (frozenset[Tier](), 2, []),
        (frozenset({2}), 1, []),
        (frozenset({2}), 2, ["no_tier2"]),
    ]:
        ctx = await retriever.retrieve(ask(max_tier=max_tier, ablations=ablations), scope(tiers))
        assert ctx.searched_tiers == ()
    assert cdr.queries == []


async def test_only_the_requested_ehr_is_queried_and_scope_is_checked_first() -> None:
    retriever, cdr = real(
        shared(), stored(9, [entry("SYNTHETIC alpha b", "2026-11-28T10:00:00Z")], ehr_id=EHR_B)
    )
    ctx = await retriever.retrieve(ask(), scope(ehrs=frozenset({EHR_A, EHR_B})))
    assert {i.provenance.ehr_id for i in ctx.ranked()} == {EHR_A}
    assert [p["ehr_id"] for _, p in cdr.queries] == [str(EHR_A)]
    with pytest.raises(EhrAccessError):
        await retriever.retrieve(ask(), scope(ehrs=frozenset({EHR_B})))
    with pytest.raises(ValueError, match="mode"):
        await retriever.retrieve(ask(mode="flat_vector"), scope())
    assert len(cdr.queries) == 1


def test_the_retriever_implements_the_protocol() -> None:
    retriever, _ = real()
    assert isinstance(retriever, Retriever)
    assert retriever.mode == "flat_aql"


def test_the_assignment_instant_must_carry_an_offset() -> None:
    with pytest.raises(ValueError, match="offset"):
        FlatAqlRetriever(FakeCdr([]), RuleTiering(RULES), as_of=datetime(2026, 12, 1))


def test_the_page_size_is_at_least_one() -> None:
    with pytest.raises(ValueError, match="page_size"):
        FlatAqlRetriever(FakeCdr([]), RuleTiering(RULES), as_of=AS_OF, page_size=0)


async def test_a_result_without_the_librarys_columns_is_an_error() -> None:
    class Renamed(_RowsCdr):
        async def query_all(
            self, q: str, parameters: Mapping[str, Any] | None = None, *, page_size: int = 1000
        ) -> AqlResult:
            result = await super().query_all(q, parameters, page_size=page_size)
            columns = (AqlColumn(name="#0"), *result.columns[1:])
            return AqlResult(columns=columns, rows=result.rows)

    retriever = FlatAqlRetriever(Renamed([]), RuleTiering(RULES), as_of=AS_OF)
    with pytest.raises(RuntimeError, match="columns"):
        await retriever.retrieve(ask(), scope())


def test_rule_tiering_names_and_uses_the_rule_file() -> None:
    tiering = RuleTiering(RULES)
    assert tiering.rules_version == RULES.version
    record = make_record(1)
    assert tiering.assign(record, AS_OF).rules_version == RULES.version


# --- criterion 3: no index, no clock ---------------------------------------------


def test_the_module_reads_no_index_and_no_clock() -> None:
    source = Path(flat_aql.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    # The text form of a record is the index's own (serialise), so that the
    # modes search the same text; nothing else of the embedding package.
    imported -= {"ehr_strata.embed.serialise"}
    forbidden = ("ehr_strata.index", "ehr_strata.embed", "asyncpg", "psycopg", "time")
    reads = [
        m for m, f in itertools.product(imported, forbidden) if m == f or m.startswith(f + ".")
    ]
    assert not reads, f"the module imports {sorted(reads)}"
    called = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in {"now", "utcnow", "today", "time"}
    }
    assert not called, f"the module reads the clock: {sorted(called)}"


def test_importing_the_mode_loads_no_index_and_no_database_driver() -> None:
    # Importing the serialiser loads the ehr_strata.embed package, whose
    # __init__ imports the embedder backends (no model library); nothing of
    # the index and no database driver is loaded.
    code = "import sys, json, ehr_strata.retrieval.flat_aql; print(json.dumps(sorted(sys.modules)))"
    run = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True, timeout=120
    )
    loaded = json.loads(run.stdout)
    forbidden = ("ehr_strata.index", "asyncpg", "psycopg", "psycopg2", "model2vec")
    found = [m for m in loaded if any(m == f or m.startswith(f + ".") for f in forbidden)]
    assert found == []
    assert "ehr_strata.retrieval.flat_aql" in loaded
