"""Commit synthetic compositions to EHRbase and describe them as canonical records.

For integration tests of the link sources while the flattener (#16) is not
merged: the records are built from what EHRbase stored and answered (the
version UID, the archetype of the one ENTRY, the commit time from the
revision history), not from ``ehr_strata.canonical``.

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

from ehr_strata.contracts import CanonicalRecord, Provenance
from ehr_strata.openehr import CompositionVersion, ConflictError, OpenEhrClient
from support.index_examples import record_id_for

TEMPLATE_ID = "minimal_observation.en.v1"
TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
# openEHR terminology, group "composition category" (specifications-TERM,
# computable/XML/en/openehr_terminology.xml): 431 persistent, 433 event,
# 451 episodic.
CATEGORIES = {"431": "persistent", "433": "event", "451": "episodic"}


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
    """Return the canonical record of the one ENTRY of ``stored``."""
    assert stored.body is not None
    (entry,) = stored.body["content"]
    archetype = str(entry["archetype_node_id"])
    entry_path = f"/content[{archetype}]"
    (first, *_) = await client.get_revision_history(stored.ehr_id, stored.versioned_object_id)
    object_id = str(stored.versioned_object_id)
    return CanonicalRecord(
        record_id=record_id_for(object_id, entry_path),
        provenance=Provenance(
            ehr_id=stored.ehr_id,
            composition_uid=stored.uid,
            entry_path=entry_path,
            template_id=TEMPLATE_ID,
            archetype_node_id=archetype,
            time_committed=first.time_committed,
        ),
        rm_type=entry["_type"],
        composition_category=CATEGORIES[stored.body["category"]["defining_code"]["code_string"]],
        composition_start=None,
        entry_time=None,
        subject_is_relative=False,
        relationship=None,
        name=str(entry["name"]["value"]),
        codes=(),
        quantities=(),
        text_items=(),
        qualifiers={},
        contained_archetypes=(),
        links=(),
        folder_paths=tuple(folder_paths),
    )
