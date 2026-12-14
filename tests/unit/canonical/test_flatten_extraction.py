"""The extraction map: qualifier keys and entry times as data (ADR-0016, ADR-0021)."""

from __future__ import annotations

import copy
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml  # type: ignore[import-untyped]

from ehr_strata.canonical import (
    EMPTY,
    Diagnostic,
    ExtractionMapError,
    default_extraction_map,
    extraction_map_from_document,
    flatten,
    load_extraction_map,
)

FIXTURES = Path(__file__).parent / "fixtures"
EHR_ID = UUID("11111111-1111-4111-8111-111111111111")
COMMITTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
PD = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
PQ = "openEHR-EHR-CLUSTER.problem_qualifier.v2"
PROBLEM = f"/content[{PD},'Problem/Diagnosis']"
MO = "openEHR-EHR-INSTRUCTION.medication_order.v3"
TD = "openEHR-EHR-CLUSTER.therapeutic_direction.v1"


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def problem_record(composition: dict[str, Any], **kwargs: Any) -> Any:
    result = flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED, **kwargs)
    (record,) = [r for r in result.records if r.provenance.entry_path == PROBLEM]
    return record, result.diagnostics


def qualifier_cluster(composition: dict[str, Any]) -> dict[str, Any]:
    items = composition["content"][1]["data"]["items"]
    (cluster,) = [item for item in items if item["archetype_node_id"] == PQ]
    return cluster


def test_the_shipped_map_has_the_keys_of_adr_0016() -> None:
    shipped = default_extraction_map()
    assert {(q.key, q.archetype, q.path, q.value) for q in shipped.qualifiers} == {
        ("course_label", PQ, "/items[at0077]", "code"),
        ("active", PQ, "/items[at0003]", "code"),
        ("episodicity", PQ, "/items[at0001]", "code"),
        ("diagnostic_status", PQ, "/items[at0004]", "code"),
        ("resolution_date", PD, "/data[at0001]/items[at0030]", "text"),
        # Issue 111: CLUSTER.therapeutic_direction.v1 (1.4.2) at0066 Direction
        # duration, coded Indefinite at0067 or Indefinite - not to be
        # discontinued at0068 (CKM mirror at 1801d13).
        ("direction_duration", TD, "/items[at0066]", "code"),
    }
    assert [(t.archetype, t.path) for t in shipped.entry_times] == [
        (PD, "/data[at0001]/items[at0077]")
    ]


def test_every_qualifier_the_rule_file_reads_is_in_the_map(repo_root: Path) -> None:
    rules = (repo_root / "rules" / "tier_model.yaml").read_text(encoding="utf-8")
    read = set(re.findall(r"qualifier: \{name: ([a-z_]+)", rules))
    # The `resolved` predicate reads resolution_date (ADR-0016).
    read.add("resolution_date")
    assert read <= {q.key for q in default_extraction_map().qualifiers}


def test_the_walker_names_no_archetype_and_no_at_code(repo_root: Path) -> None:
    package = repo_root / "src" / "ehr_strata" / "canonical"
    for module in ("flatten.py", "values.py", "paths.py", "times.py", "diagnostics.py"):
        source = (package / module).read_text(encoding="utf-8")
        assert "openEHR-EHR" not in source, module
        assert re.search(r"\bat[0-9]{4}\b", source) is None, module


def test_a_coded_qualifier_needs_a_local_code() -> None:
    composition = load("encounter.json")
    items = qualifier_cluster(composition)["items"]
    course, active, episodicity = (
        next(i for i in items if i["archetype_node_id"] == code)
        for code in ("at0077", "at0003", "at0001")
    )
    course["value"] = {"_type": "DV_TEXT", "value": "SYNTHETIC free text course"}
    active["value"]["defining_code"]["terminology_id"]["value"] = "SNOMED-CT"
    episodicity["value"]["defining_code"]["code_string"] = " "
    record, _ = problem_record(composition)
    assert dict(record.qualifiers) == {"diagnostic_status": "at0018"}
    # The text is kept as a text item, not lost.
    assert ("Course label", "SYNTHETIC free text course") in record.text_items


def test_two_values_for_one_key_keep_the_first_and_report() -> None:
    composition = load("encounter.json")
    first = qualifier_cluster(composition)
    second = copy.deepcopy(first)
    second["name"]["value"] = "SYNTHETIC second qualifier"
    active = next(i for i in second["items"] if i["archetype_node_id"] == "at0003")
    active["value"]["value"] = "Inactive"
    active["value"]["defining_code"]["code_string"] = "at0027"
    composition["content"][1]["data"]["items"].append(second)
    record, diagnostics = problem_record(composition)
    assert record.qualifiers["active"] == "at0026"
    conflict = (
        f"{PROBLEM}/data[at0001]/items[{PQ},'SYNTHETIC second qualifier']/items[at0003]/value"
    )
    assert Diagnostic(path=conflict, problem="conflicting_qualifier") in diagnostics


def test_the_qualifier_cluster_is_read_wherever_it_sits_in_the_entry() -> None:
    composition = load("encounter.json")
    cluster = qualifier_cluster(composition)
    composition["content"][1]["data"]["items"].remove(cluster)
    wrapper = {
        "_type": "CLUSTER",
        "archetype_node_id": "at0043",
        "name": {"_type": "DV_TEXT", "value": "SYNTHETIC wrapper"},
        "items": [cluster],
    }
    composition["content"][1]["data"]["items"].append(wrapper)
    record, _ = problem_record(composition)
    assert record.qualifiers["course_label"] == "at0094"


def _direction(code: str, text: str) -> dict[str, Any]:
    return {
        "_type": "CLUSTER",
        "archetype_node_id": TD,
        "name": {"_type": "DV_TEXT", "value": "SYNTHETIC direction"},
        "archetype_details": {
            "_type": "ARCHETYPED",
            "archetype_id": {"_type": "ARCHETYPE_ID", "value": TD},
            "rm_version": "1.1.0",
        },
        "items": [
            {
                "_type": "ELEMENT",
                "archetype_node_id": "at0066",
                "name": {"_type": "DV_TEXT", "value": "Direction duration"},
                "value": {
                    "_type": "DV_CODED_TEXT",
                    "value": text,
                    "defining_code": {
                        "_type": "CODE_PHRASE",
                        "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "local"},
                        "code_string": code,
                    },
                },
            }
        ],
    }


@pytest.mark.parametrize(
    ("code", "text"), [("at0067", "Indefinite"), ("at0068", "Indefinite - not to be discontinued")]
)
def test_the_direction_duration_of_a_medication_order_is_a_qualifier(code: str, text: str) -> None:
    # Issue 111: the coded basis of the long-term medication rule.
    composition = load("encounter.json")
    order = composition["content"][2]
    assert order["archetype_node_id"] == MO
    order["activities"][0]["description"]["items"].append(_direction(code, text))
    result = flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED)
    (record,) = [r for r in result.records if r.provenance.archetype_node_id == MO]
    assert record.qualifiers["direction_duration"] == code


def test_without_a_map_no_qualifier_and_no_mapped_entry_time() -> None:
    record, _ = problem_record(load("encounter.json"), extraction=EMPTY)
    assert dict(record.qualifiers) == {}
    assert record.entry_time == record.composition_start


def test_a_map_can_name_an_archetype_the_flattener_never_saw() -> None:
    document = {
        "format": 1,
        "qualifiers": [
            {
                "key": "synthetic_eye",
                "archetype": "openEHR-EHR-OBSERVATION.glasgow_coma_scale.v1",
                "path": "/data[at0001]/events[at0002]/data[at0003]/items[at0009]",
                "value": "text",
            }
        ],
    }
    composition = load("unknown_archetype.json")
    element = composition["content"][0]["data"]["events"][0]["data"]["items"][0]
    element["value"] = {"_type": "DV_TEXT", "value": "SYNTHETIC"}
    result = flatten(
        composition,
        ehr_id=EHR_ID,
        time_committed=COMMITTED,
        extraction=extraction_map_from_document(document),
    )
    assert dict(result.records[0].qualifiers) == {"synthetic_eye": "SYNTHETIC"}


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "not a mapping"),
        ({"format": 2}, "format"),
        ({"format": True}, "format"),
        ({"format": 1, "other": []}, "unknown key 'other'"),
        ({"format": 1, "qualifiers": {}}, "qualifiers: not a list"),
        ({"format": 1, "qualifiers": [{"key": "a"}]}, "missing 'archetype'"),
        (
            {
                "format": 1,
                "qualifiers": [
                    {"key": "A", "archetype": PQ, "path": "/items[at0001]", "value": "code"}
                ],
            },
            "key: not a lower-case identifier",
        ),
        (
            {
                "format": 1,
                "qualifiers": [
                    {
                        "key": "a",
                        "archetype": "problem_qualifier",
                        "path": "/items[at0001]",
                        "value": "code",
                    }
                ],
            },
            "archetype: not an archetype ID",
        ),
        (
            {
                "format": 1,
                "qualifiers": [
                    {"key": "a", "archetype": PQ, "path": "/items[at0001]/value", "value": "code"}
                ],
            },
            "path: not a path of node ids",
        ),
        (
            {
                "format": 1,
                "qualifiers": [
                    {"key": "a", "archetype": PQ, "path": "/items[at0001]", "value": "number"}
                ],
            },
            "value: must be",
        ),
        (
            {
                "format": 1,
                "qualifiers": [
                    {"key": "a", "archetype": PQ, "path": "/items[at0001]", "value": "code"},
                    {"key": "b", "archetype": PQ, "path": "/items[at0001]", "value": "code"},
                ],
            },
            "the same element as qualifiers[0]",
        ),
        (
            {"format": 1, "entry_time": [{"archetype": PD, "path": "x", "extra": 1}]},
            "unknown key 'extra'",
        ),
        (
            {"format": 1, "entry_time": [{"archetype": PD, "path": "/data[at0001]"}] * 2},
            "listed twice",
        ),
    ],
)
def test_an_invalid_map_is_refused(document: Any, message: str) -> None:
    with pytest.raises(ExtractionMapError, match=re.escape(message)):
        extraction_map_from_document(document)


def test_a_map_file_with_a_duplicate_key_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "map.yaml"
    path.write_text("format: 1\nformat: 1\n", encoding="utf-8")
    with pytest.raises(ExtractionMapError, match="duplicate key"):
        load_extraction_map(path)


def test_the_shipped_file_loads_from_a_path_as_well(repo_root: Path) -> None:
    path = repo_root / "src" / "ehr_strata" / "canonical" / "extraction.yaml"
    assert load_extraction_map(path) == default_extraction_map()
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["format"] == 1
