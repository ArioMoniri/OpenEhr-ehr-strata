"""Date/time completion (ADR-0015 rule 1, settled in ADR-0021) and entry paths."""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.canonical import (
    Diagnostic,
    flatten,
    parse_date_time,
    record_id_for,
    split_entry_path,
    versioned_object_id,
)
from ehr_strata.canonical.paths import quote_name, step

FIXTURES = Path(__file__).parent / "fixtures"
EHR_ID = UUID("11111111-1111-4111-8111-111111111111")
COMMITTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
PLUS_TWO = timezone(timedelta(hours=2))


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


# --- times ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value", "completed"),
    [
        ("2026-11-30T08:00:00Z", datetime(2026, 11, 30, 8, tzinfo=UTC), False),
        ("2026-11-30T08:00:00+02:00", datetime(2026, 11, 30, 8, tzinfo=PLUS_TWO), False),
        ("2026-11-30T08:00:00+0200", datetime(2026, 11, 30, 8, tzinfo=PLUS_TWO), False),
        (
            "2026-11-30T08:00:00.5-03:30",
            datetime(
                2026, 11, 30, 8, 0, 0, 500000, tzinfo=timezone(-timedelta(hours=3, minutes=30))
            ),
            False,
        ),
        ("20261130T080000Z", datetime(2026, 11, 30, 8, tzinfo=UTC), False),
        # Completed: no offset, partial, or finer than a microsecond.
        ("2026-11-30T08:00:00", datetime(2026, 11, 30, 8, tzinfo=PLUS_TWO), True),
        ("2022-02-03T04:05:06.0", datetime(2022, 2, 3, 4, 5, 6, tzinfo=PLUS_TWO), True),
        ("2026-11-30T08:00+02:00", datetime(2026, 11, 30, 8, tzinfo=PLUS_TWO), True),
        ("2026-11-30T08", datetime(2026, 11, 30, 8, tzinfo=PLUS_TWO), True),
        ("2026-11-30", datetime(2026, 11, 30, tzinfo=PLUS_TWO), True),
        ("2019-06", datetime(2019, 6, 1, tzinfo=PLUS_TWO), True),
        ("2019", datetime(2019, 1, 1, tzinfo=PLUS_TWO), True),
        ("2026-11-30T08:00:00.1234567Z", datetime(2026, 11, 30, 8, 0, 0, 123456, tzinfo=UTC), True),
    ],
)
def test_date_times_are_read_and_completed(text: str, value: datetime, completed: bool) -> None:
    parsed = parse_date_time(text, PLUS_TWO)
    assert parsed is not None
    assert parsed.value == value
    assert parsed.value.utcoffset() == value.utcoffset()
    assert parsed.completed is completed


@pytest.mark.parametrize(
    "text",
    [
        "",
        "yesterday",
        "2026-13-01",
        "2026-02-30",
        "2026-11-30T25:00:00Z",
        "2026-11-30T08:00:00+24:00",
        "0000-01-01",
        20261130,
        None,
        "2026-11-30 08:00:00Z",
    ],
)
def test_what_is_not_a_date_time_gives_none(text: Any) -> None:
    assert parse_date_time(text) is None


def test_an_invalid_event_time_is_reported_and_the_composition_start_used() -> None:
    composition = load("encounter.json")
    bp = composition["content"][0]["items"][0]
    bp["data"]["events"][0]["time"]["value"] = "SYNTHETIC not a time"
    result = flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED)
    first = result.records[0]
    assert first.entry_time == first.composition_start
    assert (
        Diagnostic(path=first.provenance.entry_path + "/data/events/time", problem="invalid_time")
        in result.diagnostics
    )


def test_the_earliest_event_is_the_observation_time() -> None:
    composition = load("encounter.json")
    bp = composition["content"][0]["items"][0]
    later = copy.deepcopy(bp["data"]["events"][0])
    later["time"]["value"] = "2026-11-30T07:00:00Z"
    bp["data"]["events"].insert(0, later)
    bp["data"]["events"][0]["time"]["value"] = "2026-11-30T09:00:00Z"
    first = flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED).records[0]
    # 08:00+01:00 is 07:00Z; it is earlier than 09:00Z and equal to the other.
    assert first.entry_time == datetime(2026, 11, 30, 7, tzinfo=UTC)


def test_a_naive_commit_time_is_a_caller_error() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        flatten(load("encounter.json"), ehr_id=EHR_ID, time_committed=datetime(2026, 11, 30))


# --- paths -------------------------------------------------------------------------


def test_names_are_quoted_for_aql() -> None:
    assert quote_name("Blood pressure") == "'Blood pressure'"
    assert quote_name("it's") == "'it\\'s'"
    assert quote_name("a\\b") == "'a\\\\b'"
    assert step("items", "at0004") == "/items[at0004]"
    assert step("items", "at0004", "x") == "/items[at0004,'x']"


@pytest.mark.parametrize(
    ("path", "split"),
    [
        ("/content[X]", ("/content[X]", None)),
        ("/content[X,'a']#2", ("/content[X,'a']", 2)),
        ("/content[X,'a#2']", ("/content[X,'a#2']", None)),
        ("/content[X,'a']#0", ("/content[X,'a']#0", None)),
        ("/content[X]#12", ("/content[X]", 12)),
    ],
)
def test_split_entry_path(path: str, split: tuple[str, int | None]) -> None:
    assert split_entry_path(path) == split


def test_record_id_encoding() -> None:
    uid = "C0000000-0000-4000-8000-000000000016::local.ehrbase.org::3"
    path = "/content[openEHR-EHR-SECTION.adhoc.v1]"
    assert versioned_object_id(uid) == "c0000000-0000-4000-8000-000000000016"
    expected = hashlib.sha256(
        ("c0000000-0000-4000-8000-000000000016" + path).encode("utf-8")
    ).hexdigest()
    assert record_id_for(uid, path) == expected
    with pytest.raises(ValueError):
        record_id_for("not-a-version-uid", path)


def test_ambiguous_ancestors_are_resolved_by_the_ordinal() -> None:
    composition = load("encounter.json")
    section = composition["content"][0]
    twin = copy.deepcopy(section)
    composition["content"].insert(1, twin)
    paths = [
        r.provenance.entry_path
        for r in flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED).records
    ]
    assert len(paths) == len(set(paths)) == 12
    outer = "/content[openEHR-EHR-SECTION.adhoc.v1,'SYNTHETIC vital signs']"
    bp = "/items[openEHR-EHR-OBSERVATION.blood_pressure.v2,'Blood pressure']"
    lab = (
        "/items[openEHR-EHR-SECTION.adhoc.v1]"
        "/items[openEHR-EHR-OBSERVATION.laboratory_test_result.v1]"
    )
    assert paths[:6] == [
        f"{outer}{bp}#1",
        f"{outer}{bp}#2",
        f"{outer}{lab}#1",
        f"{outer}{bp}#3",
        f"{outer}{bp}#4",
        f"{outer}{lab}#2",
    ]


def test_record_ids_follow_positions_when_entries_are_reordered() -> None:
    """The known limitation (ADR-0019, ADR-0021): an ordinal is a position."""
    v1 = load("encounter.json")
    v2 = copy.deepcopy(v1)
    v2["uid"]["value"] = v1["uid"]["value"].replace("::1", "::2")
    readings = v2["content"][0]["items"]
    readings[0], readings[1] = readings[1], readings[0]
    first = flatten(v1, ehr_id=EHR_ID, time_committed=COMMITTED).records
    second = flatten(v2, ehr_id=EHR_ID, time_committed=COMMITTED).records
    assert first[0].record_id == second[0].record_id
    assert first[0].quantities != second[0].quantities
