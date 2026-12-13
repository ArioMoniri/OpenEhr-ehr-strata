"""Typed results of the openEHR client: parsing and small helpers (no services)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pydantic
import pytest

from ehr_strata.openehr import (
    AqlColumn,
    AqlResult,
    CompositionFormat,
    CompositionVersion,
    Ehr,
    ItemTag,
    VersionUid,
)
from ehr_strata.openehr.models import parse_datetime

OBJECT_ID = UUID("13639306-5962-422b-b177-951619c6ed0a")
EHR_ID = UUID("f1d74609-26b1-4f4b-8f33-0652b48dbf02")


def test_version_uid_parses_and_prints() -> None:
    uid = VersionUid.parse(f"{OBJECT_ID}::local.ehrbase.org::3")
    assert uid == VersionUid(object_id=OBJECT_ID, system_id="local.ehrbase.org", version=3)
    assert str(uid) == f"{OBJECT_ID}::local.ehrbase.org::3"
    # A system ID may hold single colons, e.g. a host and port.
    assert VersionUid.parse(f"{OBJECT_ID}::host:8080::12").system_id == "host:8080"


@pytest.mark.parametrize(
    "value",
    [
        "",
        str(OBJECT_ID),
        f"{OBJECT_ID}::local.ehrbase.org",
        f"{OBJECT_ID}::local.ehrbase.org::0",
        f"{OBJECT_ID}::local.ehrbase.org::x",
        f"{OBJECT_ID}::::1",
        "not-a-uuid::local.ehrbase.org::1",
        f"{OBJECT_ID}::local.ehrbase.org::1::2",
        f" {OBJECT_ID}::local.ehrbase.org::1",
    ],
)
def test_version_uid_rejects_anything_else(value: str) -> None:
    with pytest.raises(ValueError, match="version UID"):
        VersionUid.parse(value)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # EHRbase trims trailing zeros of the fraction, so its length varies.
        ("2026-12-13T12:19:38.462271Z", datetime(2026, 12, 13, 12, 19, 38, 462271, tzinfo=UTC)),
        ("2026-12-13T12:19:29.67777Z", datetime(2026, 12, 13, 12, 19, 29, 677770, tzinfo=UTC)),
        ("2026-12-13T12:19:29Z", datetime(2026, 12, 13, 12, 19, 29, tzinfo=UTC)),
        # Nanoseconds are cut to microseconds.
        ("2026-12-13T12:20:16.642536528Z", datetime(2026, 12, 13, 12, 20, 16, 642536, tzinfo=UTC)),
        (
            "2026-12-13T14:19:29.5+02:00",
            datetime(2026, 12, 13, 14, 19, 29, 500000, tzinfo=timezone(timedelta(hours=2))),
        ),
    ],
)
def test_parse_datetime_reads_what_ehrbase_writes(text: str, expected: datetime) -> None:
    parsed = parse_datetime(text)
    assert parsed == expected
    assert parsed.utcoffset() == expected.utcoffset()


@pytest.mark.parametrize("text", ["2026-12-13T12:19:29", "yesterday", ""])
def test_parse_datetime_refuses_naive_or_unreadable_values(text: str) -> None:
    with pytest.raises(ValueError):
        parse_datetime(text)


def test_composition_version_exposes_the_parts_of_its_uid() -> None:
    version = CompositionVersion(
        ehr_id=EHR_ID,
        uid=f"{OBJECT_ID}::local.ehrbase.org::2",
        format=CompositionFormat.CANONICAL,
        body=None,
    )
    assert version.versioned_object_id == OBJECT_ID
    assert version.version == 2
    assert version.system_id == "local.ehrbase.org"

    with pytest.raises(pydantic.ValidationError):
        CompositionVersion(ehr_id=EHR_ID, uid=str(OBJECT_ID), format=CompositionFormat.FLAT)


def test_frozen_is_shallow_and_results_with_a_body_are_not_hashable() -> None:
    version = CompositionVersion(
        ehr_id=EHR_ID,
        uid=f"{OBJECT_ID}::local.ehrbase.org::1",
        format=CompositionFormat.CANONICAL,
        body={"_type": "COMPOSITION"},
    )
    # The body is the server's JSON as a plain dict: the caller may change it.
    assert version.body is not None
    version.body["name"] = {"value": "changed"}
    with pytest.raises(TypeError, match="unhashable"):
        hash(version)


def test_results_are_frozen() -> None:
    ehr = Ehr(
        ehr_id=EHR_ID,
        system_id="local.ehrbase.org",
        ehr_status_uid=f"{OBJECT_ID}::local.ehrbase.org::1",
        time_created=datetime(2026, 12, 13, tzinfo=UTC),
    )
    with pytest.raises(pydantic.ValidationError):
        ehr.system_id = "other"  # type: ignore[misc]


def test_composition_formats_are_the_media_types_ehrbase_uses() -> None:
    assert CompositionFormat.CANONICAL.value == "application/json"
    assert CompositionFormat.FLAT.value == "application/openehr.wt.flat.schema+json"


def test_aql_result_gives_rows_as_records_by_column_name() -> None:
    result = AqlResult(
        columns=(AqlColumn(name="uid", path="c/uid/value"), AqlColumn(name="#1", path="c/name")),
        rows=(("a", {"value": "x"}), ("b", None)),
    )
    assert result.records() == [
        {"uid": "a", "#1": {"value": "x"}},
        {"uid": "b", "#1": None},
    ]
    assert result.column_names == ("uid", "#1")
    assert (result.offset, result.fetch, result.executed_aql) == (None, None, None)


def test_aql_result_refuses_rows_that_do_not_match_the_columns() -> None:
    with pytest.raises(pydantic.ValidationError, match="columns"):
        AqlResult(columns=(AqlColumn(name="uid", path=None),), rows=(("a", "b"),))


def test_item_tag_request_body_leaves_out_what_is_not_set() -> None:
    assert ItemTag(key="k", value="v").to_request() == {"key": "k", "value": "v"}
    assert ItemTag(key="flag").to_request() == {"key": "flag"}
    tag_id = UUID("d40b7980-b752-4107-812c-386efdefbe83")
    full = ItemTag(
        id=tag_id,
        key="k",
        value="v",
        target=OBJECT_ID,
        target_path="/content[openEHR-EHR-OBSERVATION.minimal.v1]",
        owner_id=EHR_ID,
        target_type="COMPOSITION",
    )
    # owner, target and target type come from the URL; only the ID identifies the tag.
    assert full.to_request() == {
        "id": str(tag_id),
        "key": "k",
        "value": "v",
        "target_path": "/content[openEHR-EHR-OBSERVATION.minimal.v1]",
    }


def test_item_tag_needs_a_key() -> None:
    with pytest.raises(pydantic.ValidationError):
        ItemTag(key="")
