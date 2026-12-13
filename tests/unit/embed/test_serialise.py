"""Tests for the record serialiser (issue 21, criterion 1).

The serialiser turns a canonical record into the short text that is embedded
and searched lexically. Its output for eight hand-made synthetic records is
compared with reviewed snapshot files in ``snapshots/``. The snapshots are
changed only by hand; there is no switch that rewrites them.

Every code in these records is either already in the repository
(``SNOMED-CT`` ``44054006`` and the at-codes of SPEC section 6, the two
archetype IDs named there, and three cluster archetype IDs of the CKM mirror
already used by the record contract tests), read from
``data/variant_catalogue.csv`` (the HGVS name and gene of the genomic record)
or an obvious placeholder prefixed ``SYNTHETIC-``. No clinical code, HGVS
string or archetype ID is typed from memory.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ehr_strata.contracts import CanonicalRecord, Coded, Provenance, Quantity
from ehr_strata.embed.serialise import (
    DEFAULT_MAX_CHARS,
    TRUNCATION_SUFFIX,
    format_number,
    serialise,
)

SNAPSHOTS = Path(__file__).parent / "snapshots"
VARIANT_CATALOGUE = Path(__file__).parents[3] / "data" / "variant_catalogue.csv"

EHR_ID = UUID("7d44b88c-4199-4bad-97dc-d78268e01398")
COMPOSITION_UID = "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1"
ISTANBUL = timezone(timedelta(hours=3))

# Verified archetype IDs (SPEC section 6). Everything else is a placeholder.
PROBLEM = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
FAMILY_HISTORY = "openEHR-EHR-EVALUATION.family_history.v2"
# Cluster archetypes of the CKM mirror (commit 1801d13), as used by
# tests/contract/test_records_contract.py.
QUALIFIER_CLUSTER = "openEHR-EHR-CLUSTER.problem_qualifier.v2"
ANALYTE_CLUSTER = "openEHR-EHR-CLUSTER.laboratory_test_analyte.v1"
VARIANT_CLUSTER = "openEHR-EHR-CLUSTER.genomic_variant_result.v1"


def coded(terminology: str, code: str, display: str | None) -> Coded:
    return Coded(terminology=terminology, code=code, display=display, path="/synthetic/value")


def quantity(name: str, magnitude: float, units: str, code: Coded | None = None) -> Quantity:
    return Quantity(
        name=name, code=code, magnitude=magnitude, units=units, path="/synthetic/quantity"
    )


def record(name: str, archetype: str = "SYNTHETIC-ARCHETYPE", **changes: Any) -> CanonicalRecord:
    base: dict[str, Any] = {
        "record_id": "a" * 64,
        "provenance": Provenance(
            ehr_id=EHR_ID,
            composition_uid=COMPOSITION_UID,
            entry_path=f"/content[{archetype}]",
            template_id="SYNTHETIC-TEMPLATE",
            archetype_node_id=archetype,
            time_committed=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
        ),
        "rm_type": "EVALUATION",
        "composition_category": "event",
        "composition_start": None,
        "entry_time": datetime(2026, 12, 1, 7, 15, tzinfo=ISTANBUL),
        "subject_is_relative": False,
        "relationship": None,
        "name": name,
        "codes": (),
        "quantities": (),
        "text_items": (),
        "qualifiers": {},
        "contained_archetypes": (),
        "links": (),
        "folder_paths": (),
    }
    return CanonicalRecord(**(base | changes))


def problem_with_qualifiers() -> CanonicalRecord:
    return record(
        "Problem/Diagnosis",
        PROBLEM,
        composition_category="persistent",
        entry_time=datetime(2026, 11, 30, 8, 0, tzinfo=UTC),
        codes=(coded("SNOMED-CT", "44054006", None),),
        text_items=(
            ("Problem/Diagnosis name", "Synthetic chronic condition"),
            ("Comment", "synthetic record, not a real patient"),
        ),
        qualifiers={"course_label": "at0094", "active": "at0026"},
    )


def lab_result() -> CanonicalRecord:
    analyte = coded("LOINC", "SYNTHETIC-0001", "Potassium in serum (synthetic code)")
    return record(
        "Laboratory test result",
        rm_type="OBSERVATION",
        quantities=(quantity("Potassium", 5.9, "mmol/L", analyte),),
        text_items=(("Specimen", "Serum"),),
        contained_archetypes=(ANALYTE_CLUSTER,),
    )


def blood_pressure() -> CanonicalRecord:
    return record(
        "Blood pressure",
        rm_type="OBSERVATION",
        quantities=(
            quantity("Systolic", 128.0, "mm[Hg]"),
            quantity("Diastolic", 82.0, "mm[Hg]"),
        ),
        text_items=(("Position", "Sitting"),),
    )


def medication_order() -> CanonicalRecord:
    return record(
        "Medication order",
        rm_type="INSTRUCTION",
        composition_category="persistent",
        entry_time=datetime(2026, 11, 28, 10, 0, tzinfo=UTC),
        codes=(coded("local", "SYNTHETIC-MEDICINE-A", "Synthetic medicine A"),),
        quantities=(quantity("Dose", 500.0, "mg"),),
        text_items=(("Route", "Oral"), ("Dose direction", "one tablet twice daily")),
    )


def adverse_reaction() -> CanonicalRecord:
    return record(
        "Adverse reaction risk",
        composition_category="persistent",
        entry_time=datetime(2025, 3, 2, 0, 0, tzinfo=UTC),
        codes=(
            coded("local", "SYNTHETIC-SUBSTANCE-B", "Synthetic substance B"),
            coded("local", "SYNTHETIC-MANIFESTATION-1", None),
        ),
        text_items=(("Comment", "rash after the first dose (synthetic)"),),
    )


def family_history() -> CanonicalRecord:
    return record(
        "Family history",
        FAMILY_HISTORY,
        composition_category="persistent",
        entry_time=datetime(2026, 10, 5, 12, 0, tzinfo=UTC),
        subject_is_relative=True,
        relationship=coded("local", "SYNTHETIC-RELATIONSHIP-1", "Mother"),
        codes=(coded("local", "SYNTHETIC-CONDITION-1", "Synthetic hereditary condition"),),
        quantities=(quantity("Age at onset", 45.0, "a"),),
    )


CATALOGUE_VARIATION_ID = "17660"


def catalogue_row() -> dict[str, str]:
    """One row of the variant catalogue, chosen by its ClinVar variation id."""
    with VARIANT_CATALOGUE.open(newline="", encoding="utf-8") as handle:
        rows = [
            row for row in csv.DictReader(handle) if row["variation_id"] == CATALOGUE_VARIATION_ID
        ]
    assert len(rows) == 1, (
        f"variation {CATALOGUE_VARIATION_ID} must be in the catalogue exactly once"
    )
    return rows[0]


def genomic_variant() -> CanonicalRecord:
    # The HGVS name, the gene symbol and the HGNC id are one row of
    # data/variant_catalogue.csv (ClinVar; see data/SOURCES.md), taken from
    # the file and not typed here. The entry around them is synthetic.
    row = catalogue_row()
    return record(
        "Genomic variant result",
        rm_type="OBSERVATION",
        entry_time=datetime(2026, 9, 14, 9, 0, tzinfo=UTC),
        codes=(
            coded("HGVS", row["name"], None),
            coded("HGNC", row["hgnc_id"], row["gene_symbol"]),
        ),
        quantities=(quantity("Variant allele fraction", 0.5, ""),),
        text_items=(("Interpretation", "synthetic record, not a real patient"),),
        contained_archetypes=(VARIANT_CLUSTER,),
    )


def entry_without_time() -> CanonicalRecord:
    return record(
        "Care plan",
        rm_type="INSTRUCTION",
        composition_category="persistent",
        entry_time=None,
        text_items=(("Description", "Synthetic follow-up plan\n  written over\ttwo lines "),),
    )


SNAPSHOT_RECORDS: dict[str, Callable[[], CanonicalRecord]] = {
    "problem_with_qualifiers": problem_with_qualifiers,
    "lab_result": lab_result,
    "blood_pressure": blood_pressure,
    "medication_order": medication_order,
    "adverse_reaction": adverse_reaction,
    "family_history": family_history,
    "genomic_variant": genomic_variant,
    "entry_without_time": entry_without_time,
}


# --- snapshots ---------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SNAPSHOT_RECORDS))
def test_serialised_record_matches_reviewed_snapshot(name: str) -> None:
    expected = (SNAPSHOTS / f"{name}.txt").read_text(encoding="utf-8")
    assert serialise(SNAPSHOT_RECORDS[name]()) + "\n" == expected


def test_every_snapshot_file_belongs_to_a_record() -> None:
    assert {path.stem for path in SNAPSHOTS.glob("*.txt")} == set(SNAPSHOT_RECORDS)


# --- what the text contains ----------------------------------------------------


def test_text_starts_with_the_entry_name() -> None:
    assert serialise(blood_pressure()).startswith("Blood pressure; ")


def test_coded_value_is_written_as_its_display() -> None:
    assert "Synthetic medicine A" in serialise(medication_order())
    assert "SYNTHETIC-MEDICINE-A" not in serialise(medication_order())


@pytest.mark.parametrize("display", [None, "", "  \n "])
def test_code_without_display_falls_back_to_terminology_and_code(display: str | None) -> None:
    text = serialise(record("Entry", codes=(coded("SNOMED-CT", "44054006", display),)))
    assert "SNOMED-CT:44054006" in text.split("; ")


def test_quantity_is_written_as_name_value_units() -> None:
    assert "Potassium 5.9 mmol/L" in serialise(lab_result()).split("; ")


def test_dimensionless_quantity_has_no_trailing_space() -> None:
    assert "Variant allele fraction 0.5" in serialise(genomic_variant()).split("; ")


def test_analyte_code_is_written_before_its_quantity() -> None:
    parts = serialise(lab_result()).split("; ")
    assert parts.index("Potassium in serum (synthetic code)") + 1 == parts.index(
        "Potassium 5.9 mmol/L"
    )


def test_a_label_is_written_once() -> None:
    analyte = coded("LOINC", "SYNTHETIC-0001", "Potassium in serum (synthetic code)")
    text = serialise(
        record(
            "Laboratory test result",
            codes=(analyte, analyte),
            quantities=(quantity("Potassium", 5.9, "mmol/L", analyte),),
        )
    )
    assert text.count("Potassium in serum (synthetic code)") == 1


def test_text_items_are_written_as_name_and_value() -> None:
    assert "Route: Oral" in serialise(medication_order()).split("; ")


def test_text_item_without_a_value_is_left_out() -> None:
    text = serialise(record("Entry", text_items=(("Comment", "  "), ("Note", "kept"))))
    assert text.split("; ")[-1] == "Note: kept"
    assert "Comment" not in text


def test_text_item_without_a_name_is_only_its_value() -> None:
    assert serialise(record("Entry", entry_time=None, text_items=(("", "kept"),))) == "Entry; kept"


def test_entry_date_is_the_iso_date_in_the_offset_of_the_record() -> None:
    # 23:30 at +03:00 is 20:30 UTC on the same day; one hour later it would
    # be the next local day while still the same UTC day.
    late = datetime(2026, 12, 1, 23, 30, tzinfo=ISTANBUL)
    assert "2026-12-01" in serialise(record("Entry", entry_time=late)).split("; ")
    after_midnight = datetime(2026, 12, 2, 0, 30, tzinfo=ISTANBUL)
    assert "2026-12-02" in serialise(record("Entry", entry_time=after_midnight)).split("; ")


def test_record_without_entry_time_has_no_date() -> None:
    assert re.search(r"\d{4}-\d{2}-\d{2}", serialise(entry_without_time())) is None


def test_relationship_of_a_relative_is_written() -> None:
    assert "relative: Mother" in serialise(family_history()).split("; ")


def test_relationship_without_display_falls_back_to_terminology_and_code() -> None:
    text = serialise(
        record(
            "Family history",
            subject_is_relative=True,
            relationship=coded("local", "SYNTHETIC-RELATIONSHIP-1", None),
        )
    )
    assert "relative: local:SYNTHETIC-RELATIONSHIP-1" in text.split("; ")


def test_relative_without_relationship_is_still_marked() -> None:
    text = serialise(record("Family history", subject_is_relative=True))
    assert "relative" in text.split("; ")


def test_entry_about_the_patient_is_not_marked_as_relative() -> None:
    assert "relative" not in serialise(problem_with_qualifiers())


def test_qualifiers_links_folders_and_provenance_are_not_serialised() -> None:
    text = serialise(problem_with_qualifiers())
    for absent in ("at0094", "at0026", "course_label", COMPOSITION_UID, PROBLEM, str(EHR_ID)):
        assert absent not in text


def test_contained_archetypes_are_not_serialised() -> None:
    # Contained archetype IDs are structural identifiers that the rules and
    # structured filters read, like the entry's own archetype ID in the
    # provenance; they are not words of the entry, so the text leaves them out.
    clusters = (QUALIFIER_CLUSTER, ANALYTE_CLUSTER, VARIANT_CLUSTER)
    without = problem_with_qualifiers()
    with_clusters = CanonicalRecord.model_validate(
        without.model_dump() | {"contained_archetypes": clusters}
    )
    assert with_clusters.contained_archetypes != ()
    text = serialise(with_clusters)
    assert text == serialise(without)
    for archetype_id in clusters:
        assert archetype_id not in text
    assert "CLUSTER" not in text


def test_qualifier_order_does_not_change_the_text() -> None:
    one = record("Entry", qualifiers={"course_label": "at0094", "active": "at0026"})
    two = record("Entry", qualifiers={"active": "at0026", "course_label": "at0094"})
    assert serialise(one) == serialise(two)


def test_order_follows_the_tuples_of_the_record() -> None:
    first = coded("local", "SYNTHETIC-1", "first")
    second = coded("local", "SYNTHETIC-2", "second")
    assert serialise(record("Entry", entry_time=None, codes=(first, second))) == (
        "Entry; first; second"
    )
    assert serialise(record("Entry", entry_time=None, codes=(second, first))) == (
        "Entry; second; first"
    )


def test_whitespace_inside_values_is_collapsed() -> None:
    text = serialise(record(" Blood \n pressure ", entry_time=None))
    assert text == "Blood pressure"


# --- numbers -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (7.2, "7.2"),
        (5.0, "5"),
        (128.0, "128"),
        (0.0, "0"),
        (-0.0, "0"),
        (-3.5, "-3.5"),
        (0.1 + 0.2, "0.3"),
        (7.199999, "7.199999"),
        (7.199999999999999, "7.2"),
        (1e-7, "0.0000001"),
        (1e22, "1" + "0" * 22),
        (1234567.891, "1234567.891"),
        (123456789012345.0, "123456789012000"),
    ],
)
def test_number_examples(value: float, expected: str) -> None:
    assert format_number(value) == expected


CANONICAL_NUMBER = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]*[1-9])?")
FINITE = st.floats(allow_nan=False, allow_infinity=False)


@pytest.mark.property
@given(FINITE)
def test_number_is_a_plain_decimal_without_noise(value: float) -> None:
    text = format_number(value)
    # No exponent, no trailing ".0", no leading zeros, no negative zero.
    assert CANONICAL_NUMBER.fullmatch(text), text
    assert text != "-0"


@pytest.mark.property
@given(FINITE)
def test_number_is_the_value_rounded_to_twelve_significant_digits(value: float) -> None:
    text = format_number(value)
    assert float(text) == float(f"{value:.12g}")
    assert len(text.replace("-", "").replace(".", "").strip("0")) <= 12


@pytest.mark.property
@given(FINITE)
def test_number_formatting_is_idempotent(value: float) -> None:
    text = format_number(value)
    assert format_number(float(text)) == text


@pytest.mark.property
@given(st.integers(-(10**12) + 1, 10**12 - 1), st.integers(0, 6))
def test_short_decimal_is_written_as_typed(digits: int, places: int) -> None:
    # A value somebody typed with at most twelve significant digits comes
    # back as typed, whatever binary noise its float carries.
    exact = Decimal(digits).scaleb(-places)
    expected = format(exact, "f")
    if "." in expected:
        expected = expected.rstrip("0").rstrip(".")
    assert format_number(digits / 10**places) == expected


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_number_is_rejected(value: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        format_number(value)


@pytest.mark.parametrize("value", [10**400, -(10**400)], ids=["positive", "negative"])
def test_integer_beyond_the_float_range_is_rejected(value: int) -> None:
    with pytest.raises(ValueError, match="finite"):
        format_number(value)


def test_integer_is_rounded_like_a_float() -> None:
    assert format_number(42) == "42"
    # Above 2**53 an integer is not exact as a float; like every number it is
    # written to twelve significant digits.
    assert format_number(2**53 + 1) == "9007199254740000"


# --- length bound ------------------------------------------------------------


def long_record() -> CanonicalRecord:
    return record(
        "Progress note",
        text_items=tuple((f"Item {n}", "alpha beta gamma delta") for n in range(200)),
    )


def test_default_limit_is_a_thousand_characters() -> None:
    assert DEFAULT_MAX_CHARS == 1000
    assert len(serialise(long_record())) <= DEFAULT_MAX_CHARS


def test_short_text_is_not_flagged() -> None:
    assert TRUNCATION_SUFFIX not in serialise(blood_pressure())


def test_truncated_text_is_flagged_and_keeps_whole_tokens() -> None:
    full = serialise(long_record(), max_chars=100_000)
    cut = serialise(long_record(), max_chars=120)
    assert len(cut) <= 120
    assert cut.endswith(" " + TRUNCATION_SUFFIX)
    kept = cut.removesuffix(TRUNCATION_SUFFIX).split()
    assert kept == full.split()[: len(kept)]
    # It keeps as much as fits: one more token would exceed the limit.
    next_token = full.split()[len(kept)]
    assert len(" ".join([*kept, next_token, TRUNCATION_SUFFIX])) > 120


def test_truncation_does_not_separate_a_value_from_its_unit() -> None:
    rec = record(
        "Entry",
        entry_time=None,
        quantities=(
            quantity("Systolic", 128.0, "mm[Hg]"),
            quantity("Body mass index", 31.4, "kg/m2"),
        ),
    )
    full = "Entry; Systolic 128 mm[Hg]; Body mass index 31.4 kg/m2"
    assert serialise(rec) == full
    second = "Body mass index 31.4 kg/m2"
    cut_after_first = "Entry; Systolic 128 mm[Hg]; [truncated]"
    # Whatever the limit, a quantity is written whole or not at all.
    for max_chars in range(len(TRUNCATION_SUFFIX), len(full) + 1):
        text = serialise(rec, max_chars=max_chars)
        assert len(text) <= max_chars
        body = text.removesuffix(TRUNCATION_SUFFIX).rstrip()
        assert body in ("", "Entry;", "Entry; Systolic 128 mm[Hg];", full), (max_chars, text)
    # One character short of the whole text: the second quantity goes as a
    # whole, although a cut between tokens could have kept "Body mass".
    assert serialise(rec, max_chars=len(full) - 1) == cut_after_first
    assert len("Entry; Systolic 128 mm[Hg]; Body mass [truncated]") <= len(full) - 1
    assert second not in serialise(rec, max_chars=len(full) - 1)
    # The first quantity fits exactly, with the flag, at this limit and not
    # one character below it.
    assert serialise(rec, max_chars=len(cut_after_first)) == cut_after_first
    assert serialise(rec, max_chars=len(cut_after_first) - 1) == "Entry; [truncated]"


def test_text_that_fits_exactly_is_not_truncated() -> None:
    full = serialise(blood_pressure())
    assert serialise(blood_pressure(), max_chars=len(full)) == full
    assert serialise(blood_pressure(), max_chars=len(full) - 1).endswith(TRUNCATION_SUFFIX)


def test_a_first_token_that_does_not_fit_leaves_only_the_flag() -> None:
    text = serialise(record("x" * 500, entry_time=None), max_chars=50)
    assert text == TRUNCATION_SUFFIX


@pytest.mark.parametrize("max_chars", [0, -1, len("[truncated]") - 1])
def test_limit_below_the_flag_is_rejected(max_chars: int) -> None:
    with pytest.raises(ValueError, match="max_chars"):
        serialise(blood_pressure(), max_chars=max_chars)


# --- properties over arbitrary records ---------------------------------------

TEXT = st.text(
    alphabet=st.sampled_from(list("abcXYZ019 ;:.,-/[]()\n\tçğöşü")),
    max_size=30,
)
NAME = TEXT.filter(lambda value: value.strip() != "")
CODED = st.builds(
    Coded,
    terminology=st.sampled_from(["SNOMED-CT", "LOINC", "HGVS", "local"]),
    code=st.sampled_from(["SYNTHETIC-1", "SYNTHETIC-2", "44054006"]),
    display=st.none() | TEXT,
    path=st.just("/synthetic/value"),
)
QUANTITY = st.builds(
    Quantity,
    name=NAME,
    code=st.none() | CODED,
    magnitude=FINITE,
    units=st.sampled_from(["", "mmol/L", "mm[Hg]", "mg", "a"]),
    path=st.just("/synthetic/quantity"),
)
AWARE = st.datetimes(
    min_value=datetime(1900, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.sampled_from([UTC, ISTANBUL, timezone(timedelta(hours=-8))]),
)


@st.composite
def records(draw: st.DrawFn) -> CanonicalRecord:
    relative = draw(st.booleans())
    return record(
        draw(NAME),
        entry_time=draw(st.none() | AWARE),
        subject_is_relative=relative,
        relationship=draw(st.none() | CODED) if relative else None,
        codes=tuple(draw(st.lists(CODED, max_size=4))),
        quantities=tuple(draw(st.lists(QUANTITY, max_size=4))),
        text_items=tuple(draw(st.lists(st.tuples(TEXT, TEXT), max_size=4))),
        qualifiers=draw(st.dictionaries(st.sampled_from(["a", "b", "c"]), TEXT, max_size=3)),
        contained_archetypes=tuple(
            draw(st.lists(st.sampled_from([QUALIFIER_CLUSTER, ANALYTE_CLUSTER, VARIANT_CLUSTER])))
        ),
    )


@pytest.mark.property
@given(records(), st.integers(len("[truncated]"), 400))
def test_text_is_tidy_bounded_and_deterministic(rec: CanonicalRecord, max_chars: int) -> None:
    text = serialise(rec, max_chars=max_chars)
    assert text == serialise(rec, max_chars=max_chars)
    assert 0 < len(text) <= max_chars
    assert text == text.strip()
    assert "\n" not in text and "\t" not in text and "  " not in text


@pytest.mark.property
@given(records(), st.integers(len("[truncated]"), 400))
def test_truncation_only_drops_whole_trailing_tokens(rec: CanonicalRecord, max_chars: int) -> None:
    full = serialise(rec, max_chars=1_000_000)
    text = serialise(rec, max_chars=max_chars)
    if len(full) <= max_chars:
        assert text == full
    else:
        assert text == TRUNCATION_SUFFIX or text.endswith(" " + TRUNCATION_SUFFIX)
        kept = text.removesuffix(TRUNCATION_SUFFIX).split()
        assert kept == full.split()[: len(kept)]


@st.composite
def records_without_quantities(draw: st.DrawFn) -> CanonicalRecord:
    return record(
        draw(NAME),
        entry_time=draw(st.none() | AWARE),
        codes=tuple(draw(st.lists(CODED, max_size=4))),
        text_items=tuple(draw(st.lists(st.tuples(TEXT, TEXT), max_size=6))),
    )


@pytest.mark.property
@given(records_without_quantities(), st.integers(len("[truncated]"), 400))
def test_truncation_keeps_as_many_tokens_as_fit(rec: CanonicalRecord, max_chars: int) -> None:
    # Without quantities every token may be cut off on its own, so the token
    # after the last one kept must be the one that no longer fits.
    full = serialise(rec, max_chars=1_000_000)
    text = serialise(rec, max_chars=max_chars)
    if len(full) > max_chars:
        kept = text.removesuffix(TRUNCATION_SUFFIX).split()
        following = full.split()[len(kept)]
        assert len(" ".join([*kept, following, TRUNCATION_SUFFIX])) > max_chars


@pytest.mark.property
@given(records(), st.integers(len("[truncated]"), 400))
def test_truncated_text_is_kept_whole_at_its_own_length(
    rec: CanonicalRecord, max_chars: int
) -> None:
    # A limit equal to the length of a truncated text is an exact fit and
    # must give the same text again, with or without quantities.
    text = serialise(rec, max_chars=max_chars)
    if len(serialise(rec, max_chars=1_000_000)) > max_chars:
        assert serialise(rec, max_chars=len(text)) == text


@pytest.mark.property
@given(records())
def test_untruncated_text_starts_with_the_name(rec: CanonicalRecord) -> None:
    assert serialise(rec, max_chars=1_000_000).startswith(" ".join(rec.name.split()))
