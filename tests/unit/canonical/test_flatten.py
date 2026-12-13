"""Acceptance tests for the flattener (issue 16) on hand-built fixtures.

The fixtures in ``fixtures/`` are synthetic canonical JSON compositions written
for these tests. Nothing in them is patient data: every free text starts with
``SYNTHETIC``. Archetype IDs, node ids and at-codes were read from the openEHR
CKM mirror at commit ``1801d13`` (``local/archetypes/...``), openEHR terminology
codes from ``specifications-TERM`` (``computable/XML/en/openehr_terminology.xml``),
and ``openEHR-EHR-OBSERVATION.minimal.v1`` with its node ids from EHRbase's test
template ``third_party/ehrbase/test-templates/minimal_observation.opt``. Codes
of the form ``synthetic-<n>`` in terminology ``local`` are placeholders and say
so.

``data_values.json`` puts many data value types into the one DV_TEXT element
of the minimal template, as EHRbase stores without complaint
(``docs/openehr-client.md``): the flattener reads ``_type`` and never the
template.
"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.canonical import Diagnostic, FlattenResult, flatten
from ehr_strata.contracts import CanonicalRecord, Coded, Quantity, RmLink

FIXTURES = Path(__file__).parent / "fixtures"
EHR_ID = UUID("11111111-1111-4111-8111-111111111111")
COMMITTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

SECTION = "openEHR-EHR-SECTION.adhoc.v1"
BP = "openEHR-EHR-OBSERVATION.blood_pressure.v2"
LAB = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
PD = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
GCS = "openEHR-EHR-OBSERVATION.glasgow_coma_scale.v1"
MINIMAL = "openEHR-EHR-OBSERVATION.minimal.v1"
ENTRY_TYPES = {"OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"}


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def run(composition: Any, **kwargs: Any) -> FlattenResult:
    return flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED, **kwargs)


def count_entries(node: Any) -> int:
    """Count ENTRY nodes anywhere in a composition, independently of the flattener."""
    if isinstance(node, list):
        return sum(count_entries(item) for item in node)
    if not isinstance(node, dict):
        return 0
    own = 1 if node.get("_type") in ENTRY_TYPES else 0
    return own + sum(count_entries(value) for value in node.values())


def by_path(result: FlattenResult) -> dict[str, CanonicalRecord]:
    return {record.provenance.entry_path: record for record in result.records}


ALL_FIXTURES = ["encounter.json", "unknown_archetype.json", "data_values.json"]


# --- criterion 1: one record per ENTRY; SECTION nesting does not change the count


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_every_entry_becomes_exactly_one_record(name: str) -> None:
    composition = load(name)
    result = run(composition)
    assert len(result.records) == count_entries(composition)
    paths = [record.provenance.entry_path for record in result.records]
    assert len(set(paths)) == len(paths)
    assert len({record.record_id for record in result.records}) == len(paths)


def test_the_encounter_fixture_has_nine_entries_at_three_depths() -> None:
    result = run(load("encounter.json"))
    assert len(result.records) == 9
    assert [record.rm_type for record in result.records] == [
        "OBSERVATION",
        "OBSERVATION",
        "OBSERVATION",
        "EVALUATION",
        "INSTRUCTION",
        "ACTION",
        "ADMIN_ENTRY",
        "EVALUATION",
        "EVALUATION",
    ]


def test_section_nesting_does_not_change_the_count() -> None:
    flat = load("encounter.json")
    nested = copy.deepcopy(flat)
    # Wrap every top-level item in two further SECTIONs.
    nested["content"] = [
        {
            "_type": "SECTION",
            "archetype_node_id": SECTION,
            "name": {"_type": "DV_TEXT", "value": f"SYNTHETIC outer {i}"},
            "items": [
                {
                    "_type": "SECTION",
                    "archetype_node_id": SECTION,
                    "name": {"_type": "DV_TEXT", "value": "SYNTHETIC inner"},
                    "items": [item],
                }
            ],
        }
        for i, item in enumerate(flat["content"])
    ]
    flat_result, nested_result = run(flat), run(nested)
    assert len(nested_result.records) == len(flat_result.records) == 9
    # The entries themselves are unchanged; only their paths are longer.
    assert [r.name for r in nested_result.records] == [r.name for r in flat_result.records]
    assert [r.quantities for r in nested_result.records] == [
        r.quantities for r in flat_result.records
    ]


def test_entry_paths_use_node_ids_and_names_only_where_siblings_repeat() -> None:
    paths = [r.provenance.entry_path for r in run(load("encounter.json")).records]
    assert paths == [
        f"/content[{SECTION}]/items[{BP},'Blood pressure']#1",
        f"/content[{SECTION}]/items[{BP},'Blood pressure']#2",
        f"/content[{SECTION}]/items[{SECTION}]/items[{LAB}]",
        f"/content[{PD},'Problem/Diagnosis']",
        "/content[openEHR-EHR-INSTRUCTION.medication_order.v3]",
        "/content[openEHR-EHR-ACTION.medication.v1]",
        "/content[openEHR-EHR-ADMIN_ENTRY.translation_requirements.v1]",
        "/content[openEHR-EHR-EVALUATION.family_history.v2]",
        f"/content[{PD},'SYNTHETIC relative problem']",
    ]


# --- criterion 2: DV_QUANTITY, DV_CODED_TEXT and DV_TEXT, each with its path

BP_VALUE = "/data[at0001]/events[at0006]/data[at0003]/items[{}]/value"


def test_dv_quantity_becomes_a_quantity_with_magnitude_units_and_path() -> None:
    first = run(load("encounter.json")).records[0]
    assert first.quantities == (
        Quantity(
            name="Systolic",
            code=None,
            magnitude=120.0,
            units="mm[Hg]",
            path=BP_VALUE.format("at0004"),
        ),
        Quantity(
            name="Diastolic",
            code=None,
            magnitude=80.0,
            units="mm[Hg]",
            path=BP_VALUE.format("at0005"),
        ),
    )
    assert all(type(q.magnitude) is float for q in first.quantities)


def test_dv_coded_text_becomes_a_coded_with_terminology_code_and_path() -> None:
    first = run(load("encounter.json")).records[0]
    assert first.codes == (
        Coded(
            terminology="local",
            code="at1001",
            display="Sitting",
            path="/data[at0001]/events[at0006]/state[at0007]/items[at0008]/value",
        ),
    )


def test_dv_text_becomes_a_text_item() -> None:
    records = by_path(run(load("encounter.json")))
    lab = records[f"/content[{SECTION}]/items[{SECTION}]/items[{LAB}]"]
    assert ("Test name", "SYNTHETIC test panel") in lab.text_items
    assert ("Analyte name", "SYNTHETIC analyte") in lab.text_items
    assert ("Genotype", "SYNTHETIC genotype") in lab.text_items


def test_values_inside_archetyped_clusters_keep_their_full_path() -> None:
    records = by_path(run(load("encounter.json")))
    lab = records[f"/content[{SECTION}]/items[{SECTION}]/items[{LAB}]"]
    prefix = "/data[at0001]/events[at0002]/data[at0003]/items"
    assert lab.quantities == (
        Quantity(
            name="Analyte result",
            code=None,
            magnitude=5.4,
            units="mmol/L",
            path=f"{prefix}[openEHR-EHR-CLUSTER.laboratory_test_analyte.v1]/items[at0001]/value",
        ),
        Quantity(
            name="Genotype quality",
            code=None,
            magnitude=42.0,
            units="",
            path=f"{prefix}[openEHR-EHR-CLUSTER.genomic_variant_result.v1]/items[at0041]/value",
        ),
    )


# --- criterion 4: an archetype the code has never seen


def test_an_entry_of_an_archetype_never_seen_is_still_flattened() -> None:
    result = run(load("unknown_archetype.json"))
    (record,) = result.records
    assert record.provenance.archetype_node_id == GCS
    assert record.rm_type == "OBSERVATION"
    assert record.composition_category == "persistent"
    assert record.name == "Glasgow Coma Scale (GCS)"
    path = "/data[at0001]/events[at0002]/data[at0003]/items[at0009]/value"
    symbol = Coded(terminology="local", code="at0013", display="Spontaneous", path=f"{path}/symbol")
    assert record.codes == (symbol,)
    assert record.quantities == (
        Quantity(name="Best eye response (E)", code=symbol, magnitude=4.0, units="", path=path),
    )
    assert record.entry_time == datetime(2026, 11, 28, 22, 15, tzinfo=UTC)
    assert record.composition_start is None


def test_an_invented_archetype_id_is_flattened_like_any_other() -> None:
    composition = load("unknown_archetype.json")
    # Made up for this test, and not in the CKM mirror: the point is that the
    # flattener has no list of archetypes.
    made_up = "openEHR-EHR-OBSERVATION.synthetic_never_seen.v9"
    composition["content"][0]["archetype_node_id"] = made_up
    composition["content"][0]["archetype_details"]["archetype_id"]["value"] = made_up
    (record,) = run(composition).records
    assert record.provenance.archetype_node_id == made_up
    assert record.provenance.entry_path == f"/content[{made_up}]"
    assert len(record.quantities) == 1


# --- criterion 5: record_id is stable across versions


def expected_record_id(composition_uid: str, entry_path: str) -> str:
    object_id = composition_uid.split("::")[0]
    return hashlib.sha256((object_id + entry_path).encode("utf-8")).hexdigest()


def test_record_id_is_sha256_of_versioned_object_id_and_entry_path() -> None:
    for record in run(load("encounter.json")).records:
        uid = record.provenance.composition_uid
        assert record.record_id == expected_record_id(uid, record.provenance.entry_path)


def test_record_id_is_stable_across_versions_of_a_composition() -> None:
    v1 = load("encounter.json")
    v2 = copy.deepcopy(v1)
    v2["uid"]["value"] = v1["uid"]["value"].replace("::1", "::2")
    # A changed value in version 2: the systolic pressure of the first reading.
    v2["content"][0]["items"][0]["data"]["events"][0]["data"]["items"][0]["value"]["magnitude"] = (
        131
    )
    first, second = run(v1).records, run(v2).records
    assert [r.record_id for r in first] == [r.record_id for r in second]
    assert first[0].provenance.composition_uid != second[0].provenance.composition_uid
    assert first[0].quantities[0].magnitude == 120.0
    assert second[0].quantities[0].magnitude == 131.0


# --- provenance and the fields the rules read


def test_provenance_carries_composition_uid_template_and_entry_archetype() -> None:
    record = run(load("encounter.json")).records[0]
    assert record.provenance.ehr_id == EHR_ID
    assert record.provenance.composition_uid == (
        "c0000000-0000-4000-8000-000000000016::local.ehrbase.org::1"
    )
    assert record.provenance.template_id == "synthetic.fixture.encounter.v0"
    assert record.provenance.archetype_node_id == BP
    assert record.provenance.time_committed == COMMITTED
    assert record.composition_category == "event"


def test_contained_archetypes_lists_every_archetyped_node_inside_the_entry() -> None:
    records = by_path(run(load("encounter.json")))
    lab = records[f"/content[{SECTION}]/items[{SECTION}]/items[{LAB}]"]
    assert lab.contained_archetypes == (
        "openEHR-EHR-CLUSTER.genomic_variant_result.v1",
        "openEHR-EHR-CLUSTER.laboratory_test_analyte.v1",
    )
    problem = records[f"/content[{PD},'Problem/Diagnosis']"]
    assert problem.contained_archetypes == ("openEHR-EHR-CLUSTER.problem_qualifier.v2",)
    assert records[f"/content[{SECTION}]/items[{BP},'Blood pressure']#1"].contained_archetypes == ()


def test_qualifiers_come_from_problem_qualifier_and_problem_diagnosis() -> None:
    records = by_path(run(load("encounter.json")))
    problem = records[f"/content[{PD},'Problem/Diagnosis']"]
    assert dict(problem.qualifiers) == {
        "course_label": "at0094",
        "active": "at0026",
        "episodicity": "at0035",
        "diagnostic_status": "at0018",
    }
    relative = records[f"/content[{PD},'SYNTHETIC relative problem']"]
    assert dict(relative.qualifiers) == {"resolution_date": "2020-05-01T00:00:00Z"}


def test_subject_relationship_and_links() -> None:
    records = by_path(run(load("encounter.json")))
    relative = records[f"/content[{PD},'SYNTHETIC relative problem']"]
    assert relative.subject_is_relative is True
    assert relative.relationship == Coded(
        terminology="openehr", code="10", display="mother", path="/subject/relationship"
    )
    problem = records[f"/content[{PD},'Problem/Diagnosis']"]
    assert problem.subject_is_relative is False
    assert problem.relationship is None
    target = (
        "ehr://11111111-1111-4111-8111-111111111111/"
        "c0000000-0000-4000-8000-000000000099::local.ehrbase.org::1"
    )
    composition_link = RmLink(meaning="SYNTHETIC composition link", type="follow-up", target=target)
    entry_link = RmLink(meaning="SYNTHETIC entry link", type="issue", target=target)
    assert problem.links == (entry_link, composition_link)
    assert relative.links == (composition_link,)


def test_entry_times_by_rm_type() -> None:
    plus_one = timezone(timedelta(hours=1))
    records = run(load("encounter.json")).records
    # Observation: its event time.
    assert records[0].entry_time == datetime(2026, 11, 30, 8, 0, tzinfo=plus_one)
    assert records[1].entry_time == datetime(2026, 11, 30, 8, 5, tzinfo=plus_one)
    # Problem/diagnosis: onset, a partial date, in the context's offset.
    assert records[3].entry_time == datetime(2026, 11, 1, tzinfo=plus_one)
    assert ("Date/time of onset", "2026-11-01") in records[3].text_items
    # Instruction: the composition start.
    assert records[4].entry_time == datetime(2026, 11, 30, 8, 0, tzinfo=plus_one)
    # Action: its time.
    assert records[5].entry_time == datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    assert all(
        r.composition_start == datetime(2026, 11, 30, 8, 0, tzinfo=plus_one) for r in records
    )


def test_diagnostics_are_returned_with_the_records() -> None:
    result = run(load("data_values.json"))
    unknown_path = (
        "/content[openEHR-EHR-OBSERVATION.minimal.v1]/data[at0001]/events[at0002]"
        "/data[at0003]/items[at0004,'SYNTHETIC unknown type']/value"
    )
    assert Diagnostic(path=unknown_path, problem="unknown_data_value") in result.diagnostics
