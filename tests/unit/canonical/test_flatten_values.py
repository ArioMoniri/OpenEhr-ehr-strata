"""What each data value type becomes (ADR-0021), and that nothing is coerced.

``data_values.json`` holds one ELEMENT per data value type, all in the one
DV_TEXT element ``at0004`` of ``openEHR-EHR-OBSERVATION.minimal.v1``, as
EHRbase stores without complaint. Codes ``synthetic-<n>`` are placeholders.
"""

from __future__ import annotations

import copy
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.canonical import Diagnostic, FlattenResult, flatten
from ehr_strata.contracts import Coded, Quantity

FIXTURE = Path(__file__).parent / "fixtures" / "data_values.json"
EHR_ID = UUID("11111111-1111-4111-8111-111111111111")
COMMITTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
ENTRY = "/content[openEHR-EHR-OBSERVATION.minimal.v1]"
ITEMS = "/data[at0001]/events[at0002]/data[at0003]/items"


def value_path(name: str) -> str:
    return f"{ITEMS}[at0004,'{name}']/value"


def load() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data


def run(composition: Any) -> FlattenResult:
    return flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED)


def placeholder(n: int, path: str) -> Coded:
    return Coded(
        terminology="local",
        code=f"synthetic-{n}",
        display=f"SYNTHETIC placeholder {n}",
        path=path,
    )


def test_every_data_value_type_maps_as_documented() -> None:
    result = run(load())
    (record,) = result.records
    ordinal = placeholder(2, value_path("SYNTHETIC ordinal") + "/symbol")
    scale = placeholder(3, value_path("SYNTHETIC scale") + "/symbol")
    assert record.codes == (
        placeholder(1, value_path("SYNTHETIC coded")),
        Coded(
            terminology="local",
            code="synthetic-mapped-1",
            display=None,
            path=value_path("SYNTHETIC coded") + "/mappings",
        ),
        ordinal,
        scale,
        placeholder(4, value_path("SYNTHETIC state") + "/value"),
    )

    def q(
        name: str, magnitude: float, units: str, code: Coded | None = None, sub: str = ""
    ) -> Quantity:
        return Quantity(
            name=name, code=code, magnitude=magnitude, units=units, path=value_path(name) + sub
        )

    assert record.quantities == (
        q("SYNTHETIC quantity", 37.25, "Cel"),
        q("SYNTHETIC count", 3.0, ""),
        q("SYNTHETIC percent", 97.0, "%"),
        q("SYNTHETIC ordinal", 2.0, "", ordinal),
        q("SYNTHETIC scale", 1.5, "", scale),
        q("SYNTHETIC interval", 1.0, "mg", sub="/lower"),
        q("SYNTHETIC interval", 2.5, "mg", sub="/upper"),
    )
    target = (
        "ehr://11111111-1111-4111-8111-111111111111/"
        "c0000000-0000-4000-8000-000000000099::local.ehrbase.org::1"
    )
    assert record.text_items == (
        ("SYNTHETIC text", "SYNTHETIC free text"),
        ("SYNTHETIC ratio", "1.0/3.0"),
        ("SYNTHETIC duration", "P1M2DT3H"),
        ("SYNTHETIC date time", "2026-11-30T10:11:12.123456789+02:00"),
        ("SYNTHETIC date", "2026-11"),
        ("SYNTHETIC time", "10:11"),
        ("SYNTHETIC boolean", "false"),
        ("SYNTHETIC identifier", "SYNTHETIC-ID-1"),
        ("SYNTHETIC uri", "https://example.org/synthetic"),
        ("SYNTHETIC ehr uri", target),
        ("SYNTHETIC parsable", "SYNTHETIC parsable"),
        ("SYNTHETIC paragraph", "SYNTHETIC line one"),
        ("SYNTHETIC paragraph", "SYNTHETIC line two"),
        ("SYNTHETIC multimedia", "https://example.org/synthetic.txt"),
        # Times without an offset were completed; the strings are kept.
        ("entry_time", "2026-11-30T10:00:00"),
        ("composition_start", "2026-11-30T10:00:00"),
    )
    assert result.diagnostics == (
        Diagnostic(path=ENTRY + value_path("SYNTHETIC unknown type"), problem="unknown_data_value"),
    )
    assert record.composition_category == "episodic"
    assert record.entry_time == datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def with_value(value: Any, name: str = "SYNTHETIC probe") -> dict[str, Any]:
    """The fixture with a single ELEMENT holding ``value``."""
    composition = load()
    items = composition["content"][0]["data"]["events"][0]["data"]["items"]
    items[:] = [copy.deepcopy(items[0])]
    items[0]["name"]["value"] = name
    items[0]["value"] = value
    return composition


PROBE = ENTRY + "/data[at0001]/events[at0002]/data[at0003]/items[at0004]/value"


@pytest.mark.parametrize(
    "value",
    [
        {"_type": "DV_QUANTITY", "magnitude": "120", "units": "mm[Hg]"},
        {"_type": "DV_QUANTITY", "magnitude": True, "units": "mm[Hg]"},
        {"_type": "DV_QUANTITY", "magnitude": math.nan, "units": "mm[Hg]"},
        {"_type": "DV_QUANTITY", "magnitude": math.inf, "units": "mm[Hg]"},
        {"_type": "DV_QUANTITY", "magnitude": 120},
        {"_type": "DV_QUANTITY", "magnitude": 120, "units": None},
        {"_type": "DV_QUANTITY", "units": "mm[Hg]"},
        {"_type": "DV_COUNT", "magnitude": 2**53 + 1},
        {"_type": "DV_COUNT", "magnitude": 2.5},
        {"_type": "DV_COUNT", "magnitude": "3"},
        {"_type": "DV_PROPORTION", "numerator": 97, "denominator": 50, "type": 2},
        {"_type": "DV_PROPORTION", "numerator": 1, "denominator": 3, "type": True},
        {"_type": "DV_PROPORTION", "numerator": "1", "denominator": 3, "type": 0},
        {"_type": "DV_ORDINAL", "value": True},
        {"_type": "DV_ORDINAL", "value": 1.5},
        {"_type": "DV_CODED_TEXT", "value": "SYNTHETIC"},
        {"_type": "DV_CODED_TEXT", "value": "SYNTHETIC", "defining_code": {"code_string": "x"}},
        {"_type": "DV_TEXT", "value": None},
        {"_type": "DV_TEXT", "value": 5},
        {"_type": "DV_BOOLEAN", "value": "true"},
        {"_type": "DV_PARAGRAPH", "items": "SYNTHETIC"},
        {"_type": "DV_STATE", "value": "SYNTHETIC"},
    ],
)
def test_a_malformed_value_is_reported_and_never_coerced(value: dict[str, Any]) -> None:
    result = run(with_value(value))
    (record,) = result.records
    assert record.quantities == ()
    assert record.codes == ()
    assert [item for item in record.text_items if item[0] == "SYNTHETIC probe"] == []
    assert Diagnostic(path=PROBE, problem="malformed_data_value") in result.diagnostics


@pytest.mark.parametrize(
    "value",
    [
        {"_type": "DV_NO_SUCH_TYPE", "value": 1},
        {"value": "SYNTHETIC without a type"},
        {"_type": None},
        {"_type": "CLUSTER", "items": []},
    ],
)
def test_an_unknown_value_type_is_reported(value: dict[str, Any]) -> None:
    result = run(with_value(value))
    (record,) = result.records
    assert (record.quantities, record.codes) == ((), ())
    assert Diagnostic(path=PROBE, problem="unknown_data_value") in result.diagnostics


@pytest.mark.parametrize("value", ["SYNTHETIC", 5, [], True])
def test_a_value_that_is_not_an_object_is_reported(value: Any) -> None:
    result = run(with_value(value))
    assert len(result.records) == 1
    assert Diagnostic(path=PROBE, problem="malformed_data_value") in result.diagnostics


def test_magnitudes_and_units_are_kept_as_written() -> None:
    value = {"_type": "DV_QUANTITY", "magnitude": 0.1 + 0.2, "units": " mm[Hg] ", "precision": 0}
    (record,) = run(with_value(value)).records
    (quantity,) = record.quantities
    # Not rounded to the precision, units not trimmed or normalised.
    assert quantity.magnitude == 0.1 + 0.2
    assert quantity.units == " mm[Hg] "


def test_an_integer_magnitude_becomes_an_equal_float() -> None:
    value = {"_type": "DV_COUNT", "magnitude": 2**53}
    (record,) = run(with_value(value)).records
    assert record.quantities[0].magnitude == float(2**53)


def test_a_parameterised_interval_type_is_read() -> None:
    value = {
        "_type": "DV_INTERVAL<DV_QUANTITY>",
        "lower": {"_type": "DV_QUANTITY", "magnitude": 1, "units": "mg"},
    }
    (record,) = run(with_value(value)).records
    assert [(q.magnitude, q.path.rsplit("/", 1)[1]) for q in record.quantities] == [(1.0, "lower")]


def test_a_coded_element_name_is_the_code_of_its_quantity() -> None:
    composition = with_value({"_type": "DV_QUANTITY", "magnitude": 5, "units": "mmol/L"})
    element = composition["content"][0]["data"]["events"][0]["data"]["items"][0]
    element["name"] = {
        "_type": "DV_CODED_TEXT",
        "value": "SYNTHETIC analyte",
        "defining_code": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "local"},
            "code_string": "synthetic-9",
        },
    }
    (record,) = run(composition).records
    (quantity,) = record.quantities
    assert quantity.name == "SYNTHETIC analyte"
    assert quantity.code == Coded(
        terminology="local",
        code="synthetic-9",
        display="SYNTHETIC analyte",
        path=f"{ITEMS}[at0004]/name",
    )


def test_an_element_without_value_gives_nothing_and_no_diagnostic() -> None:
    composition = with_value(None)
    element = composition["content"][0]["data"]["events"][0]["data"]["items"][0]
    del element["value"]
    element["null_flavour"] = {
        "_type": "DV_CODED_TEXT",
        "value": "unknown",
        "defining_code": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "openehr"},
            "code_string": "253",
        },
    }
    result = run(composition)
    (record,) = result.records
    assert (record.codes, record.quantities) == ((), ())
    assert result.diagnostics == ()
