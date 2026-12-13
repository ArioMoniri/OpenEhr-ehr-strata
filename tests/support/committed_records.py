"""Commit synthetic compositions to EHRbase and flatten them into canonical records.

For integration tests of the link sources: each record is what
``ehr_strata.canonical.flatten`` makes of the composition EHRbase stored,
with the commit time from its revision history and the folder paths the test
read from the directory.

The compositions come from EHRbase's own example for its test template
``minimal_observation`` (``third_party/ehrbase/test-templates/``), whose one
ENTRY models nothing clinical, with the free text replaced by an obviously
synthetic marker. Nothing here is patient data.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from ehr_strata.canonical import flatten
from ehr_strata.contracts import CanonicalRecord
from ehr_strata.openehr import CompositionVersion, ConflictError, OpenEhrClient

TEMPLATE_ID = "minimal_observation.en.v1"
TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")


async def ensure_template(client: OpenEhrClient, repo_root: Path) -> str:
    """Upload the test template unless the server has it already."""
    try:
        return await client.upload_template((repo_root / TEMPLATE_FILE).read_text("utf-8"))
    except ConflictError:
        return TEMPLATE_ID


def _text_values(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        value = node.get("value")
        is_element = node.get("_type") == "ELEMENT" and isinstance(value, dict)
        if is_element and value.get("_type") == "DV_TEXT":
            found.append(value)
        for child in node.values():
            found.extend(_text_values(child))
    elif isinstance(node, list):
        for child in node:
            found.extend(_text_values(child))
    return found


def marker(label: str) -> str:
    """Return an obviously synthetic, unique text."""
    return f"SYNTHETIC-{label}-{uuid.uuid4().hex}"


async def commit_synthetic(client: OpenEhrClient, ehr_id: UUID, label: str) -> CompositionVersion:
    """Commit the template's example with a synthetic marker and return it as stored."""
    composition = await client.get_template_example(TEMPLATE_ID)
    composition["composer"] = {"_type": "PARTY_IDENTIFIED", "name": "Synthetic Test Clinician"}
    composition["context"]["health_care_facility"]["name"] = "Synthetic Test Facility"
    (text,) = _text_values(composition)
    text["value"] = marker(label)
    stored = await client.create_composition(ehr_id, composition, return_body=True)
    assert stored.body is not None
    return stored


async def record_of(
    client: OpenEhrClient,
    stored: CompositionVersion,
    *,
    folder_paths: Sequence[str] = (),
) -> CanonicalRecord:
    """Return the canonical record of the one ENTRY of ``stored``, from the flattener."""
    assert stored.body is not None
    (first, *_) = await client.get_revision_history(stored.ehr_id, stored.versioned_object_id)
    result = flatten(
        stored.body,
        ehr_id=stored.ehr_id,
        time_committed=first.time_committed,
        folder_paths=folder_paths,
        composition_uid=stored.uid,
    )
    (record,) = result.records
    assert record.provenance.composition_uid == stored.uid
    return record
