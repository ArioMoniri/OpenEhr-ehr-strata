"""Contract tests for the relative link (issue 30, ADR-0012 amendment of 2026-12-13).

A relative link names the proband's EHR, the relative's EHR, exactly which
entries of the proband it covers (by versioned object ID and entry path,
stable across versions as override keys are, ADR-0019), the relationship
code those entries carry, and a strict disclosure flag.
"""

from __future__ import annotations

from typing import Any, get_type_hints
from uuid import UUID

import pytest
from pydantic import ValidationError

from ehr_strata import contracts
from ehr_strata.contracts import EntryRef, RelativeLink
from support.index_examples import EHR_A, EHR_B, make_record, versioned_object_id


def link_kwargs(**overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "link_id": "synthetic-link-1",
        "proband_ehr_id": EHR_A,
        "relative_ehr_id": EHR_B,
        "proband_entries": [{"versioned_object_id": versioned_object_id(1), "entry_path": "/c"}],
        "relationship_terminology": "local",
        "relationship_code": "SYNTHETIC-RELATIONSHIP-1",
        "disclosure_allowed": True,
    }
    kwargs.update(overrides)
    return kwargs


def test_both_models_are_exported() -> None:
    assert "RelativeLink" in contracts.__all__
    assert "EntryRef" in contracts.__all__


def test_entry_ref_fields() -> None:
    assert get_type_hints(EntryRef) == {"versioned_object_id": UUID, "entry_path": str}


def test_relative_link_fields() -> None:
    assert get_type_hints(RelativeLink) == {
        "link_id": str,
        "proband_ehr_id": UUID,
        "relative_ehr_id": UUID,
        "proband_entries": frozenset[EntryRef],
        "relationship_terminology": str,
        "relationship_code": str,
        "disclosure_allowed": bool,
    }


def test_entry_ref_of_a_record_drops_system_and_version() -> None:
    for version in (1, 2, 7):
        record = make_record(4, version=version)
        ref = EntryRef.of_record(record)
        assert ref.versioned_object_id == UUID(versioned_object_id(4))
        assert ref.entry_path == record.provenance.entry_path


def test_a_valid_link_is_frozen_and_hashable() -> None:
    link = RelativeLink(**link_kwargs())
    assert hash(link) == hash(RelativeLink(**link_kwargs()))
    with pytest.raises(ValidationError):
        link.link_id = "other"  # type: ignore[misc]


@pytest.mark.parametrize(
    "overrides",
    [
        {"proband_entries": []},
        {"relative_ehr_id": EHR_A},
        {"disclosure_allowed": 1},
        {"disclosure_allowed": "true"},
        {"disclosure_allowed": None},
        {"link_id": " "},
        {"relationship_code": ""},
        {"relationship_terminology": " "},
        {"proband_entries": [{"versioned_object_id": versioned_object_id(1), "entry_path": " "}]},
        {"extra": "x"},
    ],
)
def test_a_malformed_link_is_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RelativeLink(**link_kwargs(**overrides))
