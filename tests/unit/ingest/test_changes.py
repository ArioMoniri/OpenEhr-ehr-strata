"""Change detection over AQL (issue 23, ADR-0008), on the in-memory ``FakeCdr``.

Criterion 2: the change query uses VERSION and ``commit_audit/time_committed``
as in ADR-0008: ``>= watermark - overlap``, ordered by (commit time, version
UID), paged by keyset. ``tests/integration/test_ingest.py`` runs the same
queries against EHRbase 2.40.0.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from ehr_strata.ingest.changes import (
    CHANGE_QUERY,
    CHANGE_QUERY_AFTER,
    DEFAULT_OVERLAP,
    EPOCH,
    LIVE_QUERY,
    LIVE_QUERY_AFTER,
    VersionRow,
    read_changes,
    read_live_versions,
    window_start,
)
from support.ingest_fakes import FakeCdr

pytestmark = pytest.mark.anyio

EHR = UUID("11111111-1111-4111-8111-111111111111")
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
BODY = {"_type": "COMPOSITION"}


def test_the_change_query_is_the_query_of_adr_0008() -> None:
    assert CHANGE_QUERY == (
        "SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid, "
        "v/commit_audit/time_committed AS committed, "
        "v/commit_audit/change_type/defining_code/code_string AS change_type "
        "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c "
        "WHERE v/commit_audit/time_committed >= $from "
        "ORDER BY v/commit_audit/time_committed ASC, v/uid/value ASC"
    )
    # The keyset page keeps the lower bound and adds (time, uid) > (last row).
    assert CHANGE_QUERY_AFTER == (
        "SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid, "
        "v/commit_audit/time_committed AS committed, "
        "v/commit_audit/change_type/defining_code/code_string AS change_type "
        "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c "
        "WHERE v/commit_audit/time_committed >= $from "
        "AND (v/commit_audit/time_committed > $after_time OR "
        "(v/commit_audit/time_committed = $after_time AND v/uid/value > $after_uid)) "
        "ORDER BY v/commit_audit/time_committed ASC, v/uid/value ASC"
    )
    # EHRbase 2.40.0 answers 400 for the /value form in WHERE and ORDER BY.
    for query in (CHANGE_QUERY, CHANGE_QUERY_AFTER, LIVE_QUERY, LIVE_QUERY_AFTER):
        assert "time_committed/value" not in query


def test_the_live_listing_reads_every_live_version_in_uid_order() -> None:
    assert LIVE_QUERY == (
        "SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid, "
        "v/commit_audit/time_committed AS committed "
        "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c "
        "ORDER BY v/uid/value ASC"
    )
    assert LIVE_QUERY_AFTER == (
        "SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid, "
        "v/commit_audit/time_committed AS committed "
        "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c "
        "WHERE v/uid/value > $after_uid "
        "ORDER BY v/uid/value ASC"
    )


def test_the_window_starts_an_overlap_before_the_watermark() -> None:
    assert window_start(None, DEFAULT_OVERLAP) == EPOCH
    assert window_start(T0, timedelta(minutes=5)) == T0 - timedelta(minutes=5)
    assert window_start(T0, timedelta(0)) == T0
    assert timedelta(seconds=3) < DEFAULT_OVERLAP
    with pytest.raises(ValueError, match="overlap"):
        window_start(T0, timedelta(seconds=-1))
    with pytest.raises(ValueError):
        window_start(datetime(2026, 11, 30, 12, 0), DEFAULT_OVERLAP)


async def test_changes_are_read_from_the_window_start_with_microseconds_and_offset() -> None:
    cdr = FakeCdr()
    cdr.commit(EHR, BODY, T0 - timedelta(hours=1))
    recent = cdr.commit(EHR, BODY, T0 + timedelta(microseconds=120000))

    rows = await read_changes(cdr, T0)

    assert [row.uid for row in rows] == [recent]
    (row,) = rows
    assert row == VersionRow(
        ehr_id=EHR, uid=recent, committed=T0 + timedelta(microseconds=120000), change_type="249"
    )
    assert row.versioned_object_id == recent.split("::")[0].lower()
    query, params, _ = cdr.queries[0]
    assert query == CHANGE_QUERY
    assert params == {"from": "2026-11-30T12:00:00.000000+00:00"}


async def test_changes_are_paged_by_keyset_through_a_tie() -> None:
    cdr = FakeCdr()
    # One contribution: five versions with one commit time.
    tied = sorted(cdr.commit(EHR, BODY, T0) for _ in range(5))
    later = cdr.commit(EHR, BODY, T0 + timedelta(seconds=1))

    rows = await read_changes(cdr, EPOCH, page_size=2)

    assert [row.uid for row in rows] == [*tied, later]
    assert [q for q, _, _ in cdr.queries] == [CHANGE_QUERY] + [CHANGE_QUERY_AFTER] * 3
    assert {fetch for _, _, fetch in cdr.queries} == {2}
    _, second, _ = cdr.queries[1]
    assert second["after_uid"] == tied[1]
    assert second["after_time"] == "2026-11-30T12:00:00.000000+00:00"


async def test_a_deleted_composition_is_not_a_change_and_not_live() -> None:
    cdr = FakeCdr()
    kept = cdr.commit(EHR, BODY, T0)
    gone = cdr.commit(EHR, BODY, T0)
    cdr.delete(gone, T0 + timedelta(seconds=1))

    assert [row.uid for row in await read_changes(cdr, EPOCH)] == [kept]
    live = await read_live_versions(cdr)
    assert list(live) == [kept.split("::")[0]]


async def test_the_live_listing_is_paged_by_uid_and_keyed_by_versioned_object_id() -> None:
    cdr = FakeCdr()
    first = [cdr.commit(EHR, BODY, T0) for _ in range(5)]
    updated = cdr.update(first[0], BODY, T0 + timedelta(seconds=2))

    live = await read_live_versions(cdr, page_size=2)

    assert sorted(row.uid for row in live.values()) == sorted([updated, *first[1:]])
    assert live[updated.split("::")[0]].committed == T0 + timedelta(seconds=2)
    assert [q for q, _, _ in cdr.queries] == [LIVE_QUERY] + [LIVE_QUERY_AFTER] * 2
    assert all(row.change_type is None for row in live.values())
