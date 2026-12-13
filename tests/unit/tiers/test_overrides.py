"""Clinician overrides (issue 18, ADR-0019).

Criterion 1: an override replaces the rule result and is recorded with
author, time and reason.
Criterion 2: overrides are keyed on versioned object ID and entry path, so
they survive a rebuild and a new composition version.
Criterion 3: overrides are stored in a file under version control, not only
in the index; the choice is recorded in an ADR.

An override is a filing decision about where a record is kept for retrieval.
It is never clinical advice, and nothing here gives any.
"""

from __future__ import annotations

import copy
import pickle
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from tier_factory import (
    AS_OF,
    BLOOD_PRESSURE,
    FAMILY_HISTORY,
    PROBLEM,
    VARIANT_CLUSTER,
    aware_datetimes,
    make_record,
    records,
)

from ehr_strata.contracts import CanonicalRecord, OverrideRef, Provenance, TierAssignment
from ehr_strata.tiers import EMPTY, OverrideSet, RuleSet, assign, load_rules
from ehr_strata.tiers.overrides import (
    OVERRIDE_FORMAT,
    Override,
    OverrideConflictError,
    OverrideDocumentError,
    OverrideMismatchError,
    load_overrides,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

# The record make_record builds: its versioned object ID and entry path.
VOID = "8849182c-82ad-4088-a07f-48ead4180515"
PATH = "/content[openEHR-EHR-SECTION.adhoc.v1]/items[0]"
OTHER_VOID = "0b6d9c1e-2f43-4a8e-9a57-3c1d2e4f5a6b"
OTHER_PATH = "/content[openEHR-EHR-SECTION.adhoc.v1]/items[1]"

TRUE = {"rm_type": "OBSERVATION"}
"""True of the records make_record builds by default."""

WHEN = datetime(2026, 11, 30, 14, 0, tzinfo=UTC)


def rule_set(*rules: tuple[str, dict[str, Any], list[int]]) -> RuleSet:
    """A rule set of (id, condition, tiers); every archetype is known."""
    documents = []
    for rule_id, when, tiers in rules:
        document: dict[str, Any] = {
            "id": rule_id,
            "description": f"Test rule {rule_id}.",
            "assign": tiers,
            "when": when,
        }
        if 0 in tiers:
            document["band"] = "current"
        documents.append(document)
    return RuleSet.from_document({"version": "test", "known_archetypes": ["*"], "rules": documents})


CHRONIC = rule_set(("T1-R", TRUE, [1]))
"""Puts the default record in tier 1."""


def entry(**changes: Any) -> dict[str, Any]:
    """One override entry as it is written in the file, parsed."""
    base: dict[str, Any] = {
        "override_id": "OVR-0001",
        "versioned_object_id": VOID,
        "entry_path": PATH,
        "tiers": [0],
        "band": "past",
        "author": "clinician-01",
        "time": WHEN,
        "reason": "Filed with the current episode for retrieval.",
    }
    return base | changes


def override(**changes: Any) -> Override:
    return Override.model_validate(entry(**changes))


def one(**changes: Any) -> OverrideSet:
    return OverrideSet((override(**changes),))


def document(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"format": OVERRIDE_FORMAT, "overrides": list(entries)}


def problems_of(raw: Any) -> tuple[str, ...]:
    with pytest.raises(OverrideDocumentError) as caught:
        OverrideSet.from_document(raw)
    assert caught.value.problems
    return caught.value.problems


def version_of(record: CanonicalRecord, composition_uid: str) -> CanonicalRecord:
    """The same entry in another version of its composition."""
    provenance = record.provenance.model_copy(update={"composition_uid": composition_uid})
    return record.model_copy(
        update={"provenance": Provenance.model_validate(provenance.model_dump())}
    )


# --- Criterion 1: the override replaces the rule result and is recorded -----


def test_an_override_replaces_the_rule_result() -> None:
    record = make_record()
    plain = assign(record, CHRONIC, AS_OF)
    assert plain.tiers == frozenset({1})
    result = assign(record, CHRONIC, AS_OF, one(tiers=[0], band="past"))
    assert result.tiers == frozenset({0})
    assert result.band == "past"


def test_the_assignment_records_who_when_and_why() -> None:
    result = assign(make_record(), CHRONIC, AS_OF, one())
    assert result.override == OverrideRef(
        override_id="OVR-0001",
        author="clinician-01",
        time=WHEN,
        reason="Filed with the current episode for retrieval.",
    )


def test_the_assignment_still_says_what_the_rules_said() -> None:
    # rules_fired and rules_version are the rules' own; with the rule file of
    # that version they give the tiers and band the rules would have given.
    record = make_record()
    rules = rule_set(("T0-R", TRUE, [0]), ("T1-R", TRUE, [1]), ("NO", {"not": TRUE}, [1]))
    plain = assign(record, rules, AS_OF)
    result = assign(record, rules, AS_OF, one(tiers=[1], band=None))
    assert result.rules_fired == plain.rules_fired == ("T0-R", "T1-R")
    assert result.rules_version == plain.rules_version
    assert result.as_of == plain.as_of and result.record_id == plain.record_id
    restored = result.model_copy(
        update={"tiers": plain.tiers, "band": plain.band, "override": None}
    )
    assert restored == plain


def test_an_override_can_unassign_a_record() -> None:
    result = assign(make_record(), CHRONIC, AS_OF, one(tiers=[], band=None))
    assert result.tiers == frozenset()
    assert result.band is None
    assert result.override is not None
    assert result.rules_fired == ("T1-R",)


def test_an_override_can_assign_a_record_no_rule_assigns() -> None:
    nothing = rule_set(("NO", {"not": TRUE}, [1]))
    result = assign(make_record(), nothing, AS_OF, one(tiers=[0, 1], band="current"))
    assert result.tiers == frozenset({0, 1})
    assert result.band == "current"
    assert result.rules_fired == ()


def test_an_override_that_agrees_with_the_rules_is_still_recorded() -> None:
    result = assign(make_record(), CHRONIC, AS_OF, one(tiers=[1], band=None))
    assert result.tiers == frozenset({1})
    assert result.override is not None and result.override.override_id == "OVR-0001"


def test_an_override_applies_only_to_its_own_entry() -> None:
    overrides = one(tiers=[], band=None)
    plain_other_path = make_record(
        provenance=make_record().provenance.model_copy(update={"entry_path": OTHER_PATH})
    )
    other_composition = version_of(make_record(), f"{OTHER_VOID}::local.ehrbase.org::1")
    for record in (plain_other_path, other_composition):
        assert assign(record, CHRONIC, AS_OF, overrides) == assign(record, CHRONIC, AS_OF)


def test_the_result_is_a_valid_assignment_that_round_trips() -> None:
    result = assign(make_record(), CHRONIC, AS_OF, one())
    assert TierAssignment.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"tiers": [0], "band": None}, "band is required"),
        ({"tiers": [1], "band": "past"}, "band is only allowed"),
        ({"tiers": [0], "band": "soon"}, "band"),
        ({"tiers": [3], "band": None}, "tiers"),
        ({"tiers": [True], "band": None}, "tiers"),
        ({"tiers": ["1"], "band": None}, "tiers"),
        ({"tiers": [1.0], "band": None}, "tiers"),
        ({"tiers": "1", "band": None}, "tiers"),
        ({"author": ""}, "author"),
        ({"author": "   "}, "author"),
        ({"reason": ""}, "reason"),
        ({"reason": "\n\t"}, "reason"),
        ({"time": datetime(2026, 11, 30, 14, 0)}, "timezone-aware"),
        ({"time": "2026-11-30T14:00:00"}, "timezone-aware"),
        ({"time": "2026-11-30"}, "timezone-aware"),
        ({"time": "yesterday"}, "time"),
        ({"entry_path": ""}, "entry_path"),
        ({"entry_path": f" {PATH}"}, "entry_path"),
        ({"versioned_object_id": "not-a-uuid"}, "versioned_object_id"),
        ({"surprise": "x"}, "surprise"),
    ],
)
def test_a_malformed_override_is_rejected(changes: dict[str, Any], fragment: str) -> None:
    (problem,) = problems_of(document(entry(**changes)))
    assert problem.startswith("overrides[0] (OVR-0001)")
    assert fragment in problem


@pytest.mark.parametrize("override_id", ["", "  "])
def test_an_entry_without_a_usable_id_is_named_by_its_index(override_id: str) -> None:
    (problem,) = problems_of(document(entry(override_id=override_id)))
    assert problem.startswith("overrides[0] (?): override_id")


@pytest.mark.parametrize("missing", ["override_id", "author", "time", "reason", "tiers"])
def test_every_field_but_band_is_required(missing: str) -> None:
    raw = entry()
    del raw[missing]
    (problem,) = problems_of(document(raw))
    assert missing in problem


def test_band_may_be_left_out_when_tier_0_is_not_pinned() -> None:
    raw = entry(tiers=[1])
    del raw["band"]
    assert Override.model_validate(raw).band is None


def test_an_override_is_immutable_hashable_and_picklable() -> None:
    first = override()
    with pytest.raises(ValueError, match="frozen"):
        first.reason = "other"  # type: ignore[misc]
    overrides = OverrideSet((first,))
    assert hash(overrides) == hash(one())
    assert pickle.loads(pickle.dumps(overrides)) == overrides
    assert copy.deepcopy(overrides) == overrides


# --- Criterion 2: keyed on versioned object ID and entry path ---------------


def test_the_key_is_the_versioned_object_id_and_the_entry_path() -> None:
    assert override().key == (UUID(VOID), PATH)


@pytest.mark.parametrize(
    "composition_uid",
    [
        f"{VOID}::local.ehrbase.org::2",
        f"{VOID}::local.ehrbase.org::17",
        f"{VOID}::other.system:8080::3",
        f"{VOID}::local.ehrbase.org::1.2.1",
        f"{VOID.upper()}::local.ehrbase.org::4",
    ],
)
def test_an_override_still_applies_to_a_new_version_of_the_composition(
    composition_uid: str,
) -> None:
    second = version_of(make_record(), composition_uid)
    result = assign(second, CHRONIC, AS_OF, one())
    assert result.tiers == frozenset({0})
    assert result.override is not None


def test_an_override_survives_a_rebuild(tmp_path: Path) -> None:
    # A rebuild drops the index and derives every record again from the CDR,
    # and reads the override file again. Neither the record objects nor the
    # override set are kept from before; the assignment is the same.
    path = tmp_path / "overrides.yaml"
    path.write_text(SAMPLE, encoding="utf-8")
    before = assign(make_record(), CHRONIC, AS_OF, load_overrides(path))
    after = assign(make_record(), rebuilt_rules(), AS_OF, load_overrides(path))
    assert before == after
    assert after.override is not None and after.override.override_id == "OVR-0001"


def rebuilt_rules() -> RuleSet:
    return rule_set(("T1-R", TRUE, [1]))


def test_the_versioned_object_id_may_be_written_in_upper_case() -> None:
    result = assign(make_record(), CHRONIC, AS_OF, one(versioned_object_id=VOID.upper()))
    assert result.override is not None


def test_a_version_uid_is_refused_with_a_hint() -> None:
    (problem,) = problems_of(document(entry(versioned_object_id=f"{VOID}::local.ehrbase.org::1")))
    assert "versioned_object_id" in problem
    assert "::" in problem


def test_the_entry_path_is_matched_exactly() -> None:
    near = one(entry_path=PATH + "/")
    assert assign(make_record(), CHRONIC, AS_OF, near).override is None


# --- Duplicates ---------------------------------------------------------------


def test_two_overrides_for_the_same_entry_are_refused() -> None:
    problems = problems_of(
        document(
            entry(override_id="OVR-0001"),
            entry(override_id="OVR-0002", versioned_object_id=VOID.upper(), tiers=[1], band=None),
        )
    )
    assert any(
        "overrides[1] (OVR-0002)" in problem and "same entry as overrides[0] (OVR-0001)" in problem
        for problem in problems
    )


def test_two_overrides_with_the_same_id_are_refused() -> None:
    problems = problems_of(document(entry(), entry(entry_path=OTHER_PATH)))
    assert any(
        "overrides[1] (OVR-0001)" in problem and "duplicate override_id" in problem
        for problem in problems
    )


def test_a_set_built_directly_refuses_duplicates_too() -> None:
    with pytest.raises(OverrideDocumentError, match="same entry"):
        OverrideSet((override(), override(override_id="OVR-0002")))


def test_all_problems_of_a_document_are_reported_together() -> None:
    problems = problems_of(
        document(
            entry(override_id="OVR-A", author=""),
            entry(override_id="OVR-B", entry_path=OTHER_PATH, tiers=[2, 1], band=None),
            entry(override_id="OVR-C", entry_path="/x", time="2026-11-30T14:00:00"),
        )
    )
    assert {problem.split(":")[0] for problem in problems} == {
        "overrides[0] (OVR-A)",
        "overrides[1] (OVR-B)",
        "overrides[2] (OVR-C)",
    }


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        "overrides",
        {"overrides": []},
        {"format": 2, "overrides": []},
        {"format": "1", "overrides": []},
        {"format": OVERRIDE_FORMAT},
        {"format": OVERRIDE_FORMAT, "overrides": {}},
        {"format": OVERRIDE_FORMAT, "overrides": [], "extra": 1},
        {"format": OVERRIDE_FORMAT, "overrides": ["OVR-0001"]},
    ],
)
def test_a_malformed_document_is_rejected(raw: Any) -> None:
    problems_of(raw)


def test_an_empty_document_gives_the_empty_set() -> None:
    assert OverrideSet.from_document(document()) == EMPTY
    assert len(EMPTY) == 0
    assert OverrideSet() == EMPTY


# --- Tier 2 (rule 6, invariant I4) --------------------------------------------

HEREDITARY = rule_set(
    ("T2-FAMILY", {"archetype": FAMILY_HISTORY}, [2]),
    ("T1-R", {"all": [{"rm_type": "EVALUATION"}, {"not": {"archetype": FAMILY_HISTORY}}]}, [1]),
)


def family_history() -> CanonicalRecord:
    return make_record(archetype=FAMILY_HISTORY)


@pytest.mark.parametrize("tiers", [[2, 0], [2, 1], [0, 1, 2]])
def test_an_override_that_pins_tier_2_pins_tier_2_alone(tiers: list[int]) -> None:
    (problem,) = problems_of(document(entry(tiers=tiers, band="past" if 0 in tiers else None)))
    assert "tier 2" in problem.lower()


@pytest.mark.parametrize(
    ("tiers", "band"), [([0], "past"), ([1], None), ([0, 1], "current"), ([], None)]
)
def test_an_override_never_takes_a_record_out_of_tier_2(tiers: list[int], band: str | None) -> None:
    record = family_history()
    assert assign(record, HEREDITARY, AS_OF).tiers == frozenset({2})
    with pytest.raises(OverrideConflictError) as caught:
        assign(record, HEREDITARY, AS_OF, one(tiers=tiers, band=band))
    message = str(caught.value)
    assert "OVR-0001" in message
    assert "T2-FAMILY" in message
    assert "Tier 2" in message


def test_an_override_may_confirm_tier_2() -> None:
    result = assign(family_history(), HEREDITARY, AS_OF, one(tiers=[2], band=None))
    assert result.tiers == frozenset({2})
    assert result.override is not None


def test_an_override_may_move_a_record_into_tier_2_alone() -> None:
    record = make_record(archetype=PROBLEM)
    assert assign(record, HEREDITARY, AS_OF).tiers == frozenset({1})
    result = assign(record, HEREDITARY, AS_OF, one(tiers=[2], band=None))
    assert result.tiers == frozenset({2})
    assert result.band is None
    assert result.rules_fired == ("T1-R",)


def test_the_shipped_rules_keep_a_variant_result_in_tier_2_against_an_override() -> None:
    record = make_record(archetype=PROBLEM, contained_archetypes=(VARIANT_CLUSTER,))
    shipped = load_rules()
    assert assign(record, shipped, AS_OF).tiers == frozenset({2})
    with pytest.raises(OverrideConflictError):
        assign(record, shipped, AS_OF, one(tiers=[1], band=None))


# --- Purity -------------------------------------------------------------------

property_test = pytest.mark.property

_OVERRIDE_TIERS = st.sampled_from([(), (0,), (1,), (0, 1), (2,)])


@st.composite
def overrides_for(draw: st.DrawFn, record: CanonicalRecord) -> Override:
    tiers = draw(_OVERRIDE_TIERS)
    return override(
        versioned_object_id=record.provenance.composition_uid.split("::")[0],
        entry_path=record.provenance.entry_path,
        tiers=list(tiers),
        band=draw(st.sampled_from(["current", "past"])) if 0 in tiers else None,
        time=draw(aware_datetimes),
    )


@pytest.fixture(scope="module")
def shipped() -> RuleSet:
    return load_rules()


@property_test
@settings(deadline=None)
@given(record=records(), as_of=aware_datetimes, data=st.data())
def test_assign_with_overrides_is_pure_and_keeps_tier_2_apart(
    shipped: RuleSet, record: CanonicalRecord, as_of: datetime, data: st.DataObject
) -> None:
    pinned = data.draw(overrides_for(record))
    overrides = OverrideSet((pinned,))
    plain = assign(record, shipped, as_of)
    if 2 in plain.tiers and pinned.tiers != frozenset({2}):
        with pytest.raises(OverrideConflictError):
            assign(record, shipped, as_of, overrides)
        return
    first = assign(record, shipped, as_of, overrides)
    second = assign(copy.deepcopy(record), shipped, as_of, copy.deepcopy(overrides))
    assert first == second
    assert first.tiers == pinned.tiers
    assert first.band == pinned.band
    assert first.rules_fired == plain.rules_fired
    assert first.override == pinned.ref
    # Tier 2 stays apart: in tier 2 means in tier 2 only.
    assert 2 not in first.tiers or first.tiers == frozenset({2})


@property_test
@settings(deadline=None)
@given(record=records(), as_of=aware_datetimes)
def test_an_override_for_another_entry_changes_nothing(
    shipped: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    elsewhere = one(entry_path=record.provenance.entry_path + "/other", tiers=[], band=None)
    assert assign(record, shipped, as_of, elsewhere) == assign(record, shipped, as_of)


# --- Criterion 3: a file under version control, decided in an ADR -------------

SAMPLE = f"""\
# Clinician overrides (ADR-0019). Synthetic identifiers only.
format: 1
overrides:
  - override_id: OVR-0001
    versioned_object_id: {VOID}
    entry_path: "{PATH}"
    tiers: [0]
    band: past
    author: clinician-01
    time: 2026-11-30T14:00:00Z
    reason: Filed with the current episode for retrieval.
  - override_id: OVR-0002
    versioned_object_id: {OTHER_VOID}
    entry_path: "{PATH}"
    tiers: []
    author: clinician-02
    time: 2026-12-01T09:30:00+01:00
    reason: Duplicate entry of a record kept elsewhere.
"""


def write(tmp_path: Path, text: str | bytes) -> Path:
    path = tmp_path / "overrides.yaml"
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def test_overrides_are_read_from_a_yaml_file(tmp_path: Path) -> None:
    overrides = load_overrides(write(tmp_path, SAMPLE))
    assert len(overrides) == 2
    first, second = overrides
    assert first == override()
    assert second.key == (UUID(OTHER_VOID), PATH)
    assert second.tiers == frozenset() and second.band is None
    assert second.time == datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
    assert second.time.utcoffset() == timedelta(hours=1)


def test_reading_the_file_twice_gives_equal_sets(tmp_path: Path) -> None:
    path = write(tmp_path, SAMPLE)
    assert load_overrides(path) == load_overrides(path)


def test_a_date_without_a_time_is_refused_in_the_file(tmp_path: Path) -> None:
    text = SAMPLE.replace("2026-11-30T14:00:00Z", "2026-11-30")
    with pytest.raises(OverrideDocumentError, match=r"overrides\[0\] \(OVR-0001\).*time"):
        load_overrides(write(tmp_path, text))


def test_a_duplicate_key_in_the_file_is_refused(tmp_path: Path) -> None:
    text = SAMPLE.replace("    tiers: [0]\n", "    tiers: [0]\n    tiers: [1]\n", 1)
    with pytest.raises(OverrideDocumentError, match="duplicate key 'tiers'"):
        load_overrides(write(tmp_path, text))


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        (b"\xff\xfe not utf-8", "not UTF-8"),
        ("format: [1\n", "not valid YAML"),
        ("a: &x [*x]\n", "refers to itself"),
        ("!!python/object:object {}\n", "not valid YAML"),
    ],
)
def test_a_file_that_is_not_an_override_document_is_refused(
    tmp_path: Path, content: str | bytes, fragment: str
) -> None:
    path = write(tmp_path, content)
    with pytest.raises(OverrideDocumentError, match=fragment) as caught:
        load_overrides(path)
    assert str(path) in str(caught.value)


def test_a_missing_file_is_an_os_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_overrides(tmp_path / "absent.yaml")


def test_the_storage_decision_is_recorded_in_an_adr() -> None:
    (adr,) = (REPO_ROOT / "docs" / "adr").glob("0019-*.md")
    text = adr.read_text(encoding="utf-8")
    assert "override" in text.lower()
    assert "ITEM_TAG" in text


# --- Review of PR #76: time, UUID spelling, format, positional paths ---------


@pytest.mark.parametrize(
    "value",
    [1764511200, "1764511200", 1.7e9, 0, -1, "1764511200.5", True, 20261130],
    ids=repr,
)
def test_a_number_is_not_a_time(value: Any) -> None:
    # Lax pydantic would read these as Unix timestamps.
    (problem,) = problems_of(document(entry(time=value)))
    assert problem.startswith("overrides[0] (OVR-0001): time")
    assert "ISO 8601" in problem


def test_a_number_is_not_a_time_in_the_file(tmp_path: Path) -> None:
    text = SAMPLE.replace("2026-11-30T14:00:00Z", "20261130")
    with pytest.raises(OverrideDocumentError, match=r"overrides\[0\] \(OVR-0001\): time.*ISO"):
        load_overrides(write(tmp_path, text))


@pytest.mark.parametrize(
    "value",
    [
        "2026-11-30T14:00:00+00:00",
        "2026-11-30T14:00:00.250Z",
        "2026-11-30T15:00:00+01:00",
        datetime(2026, 11, 30, 14, 0, tzinfo=UTC),
    ],
    ids=str,
)
def test_an_iso_time_with_an_offset_is_accepted(value: Any) -> None:
    assert override(time=value).time.utcoffset() is not None


@pytest.mark.parametrize(
    "value",
    [
        f"urn:uuid:{VOID}",
        "{" + VOID + "}",
        VOID.replace("-", ""),
        f" {VOID}",
        f"{VOID}\n",
        UUID(VOID).int,
    ],
    ids=repr,
)
def test_only_the_canonical_uuid_spelling_is_accepted(value: Any) -> None:
    (problem,) = problems_of(document(entry(versioned_object_id=value)))
    assert "versioned_object_id" in problem
    assert "8-4-4-4-12" in problem


def test_a_canonical_uuid_in_any_case_is_normalised() -> None:
    mixed = VOID[:8].upper() + VOID[8:]
    assert override(versioned_object_id=mixed).versioned_object_id == UUID(VOID)
    assert str(override(versioned_object_id=VOID.upper()).versioned_object_id) == VOID


@pytest.mark.parametrize("fmt", [True, 1.0, "1", None])
def test_format_must_be_the_integer_1(fmt: Any) -> None:
    problems = problems_of({"format": fmt, "overrides": []})
    assert any(problem.startswith("format:") for problem in problems)


def entry_at(record: CanonicalRecord, archetype: str, version: int) -> CanonicalRecord:
    """Another entry, of ``archetype``, at the same path in version ``version``."""
    moved = make_record(archetype=archetype)
    return version_of(moved, f"{VOID}::local.ehrbase.org::{version}")


def test_a_path_is_positional_and_an_override_follows_the_position() -> None:
    # Version 1 has entry A (a blood pressure) at items[0]; the override is
    # for it. Version 2 has another entry B (a problem) at items[0]. The key
    # is the same, so without a guard the override applies to B. This pins
    # the behaviour ADR-0019 describes; it is a question for clinical review.
    rules = rule_set(("T1-R", TRUE, [1]), ("T1-P", {"rm_type": "EVALUATION"}, [1]))
    pinned = one(tiers=[0], band="past")
    first = assign(make_record(), rules, AS_OF, pinned)
    assert first.override is not None
    second = assign(entry_at(make_record(), PROBLEM, 2), rules, AS_OF, pinned)
    assert second.tiers == frozenset({0})
    assert second.override is not None


def test_an_override_that_follows_its_position_into_tier_2_is_refused() -> None:
    record = entry_at(make_record(), FAMILY_HISTORY, 2)
    assert assign(record, HEREDITARY, AS_OF).tiers == frozenset({2})
    with pytest.raises(OverrideConflictError, match="T2-FAMILY"):
        assign(record, HEREDITARY, AS_OF, one(tiers=[1], band=None))


def test_the_archetype_guard_applies_while_the_entry_is_the_same() -> None:
    guarded = one(archetype_id=BLOOD_PRESSURE)
    result = assign(
        version_of(make_record(), f"{VOID}::local.ehrbase.org::2"), CHRONIC, AS_OF, guarded
    )
    assert result.tiers == frozenset({0})
    assert result.override is not None


def test_the_archetype_guard_refuses_another_entry_at_the_same_path() -> None:
    guarded = one(archetype_id=BLOOD_PRESSURE)
    record = entry_at(make_record(), PROBLEM, 2)
    with pytest.raises(OverrideMismatchError) as caught:
        assign(record, CHRONIC, AS_OF, guarded)
    message = str(caught.value)
    assert "OVR-0001" in message
    assert BLOOD_PRESSURE in message and PROBLEM in message
    # Never applied: it is not an OverrideConflictError about Tier 2 either.
    assert not isinstance(caught.value, OverrideConflictError)


def test_the_archetype_guard_is_checked_before_tier_2() -> None:
    with pytest.raises(OverrideMismatchError):
        assign(
            entry_at(make_record(), FAMILY_HISTORY, 2),
            HEREDITARY,
            AS_OF,
            one(tiers=[1], band=None, archetype_id=BLOOD_PRESSURE),
        )


@pytest.mark.parametrize("value", ["", "  ", f" {PROBLEM}", 3])
def test_a_malformed_archetype_guard_is_rejected(value: Any) -> None:
    (problem,) = problems_of(document(entry(archetype_id=value)))
    assert problem.startswith("overrides[0] (OVR-0001): archetype_id")


def test_the_archetype_guard_does_not_change_the_contract() -> None:
    result = assign(make_record(), CHRONIC, AS_OF, one(archetype_id=BLOOD_PRESSURE))
    assert set(OverrideRef.model_fields) == {"override_id", "author", "time", "reason"}
    assert result.override == override().ref


def test_the_archetype_guard_is_read_from_the_file(tmp_path: Path) -> None:
    text = SAMPLE.replace(
        "    tiers: [0]\n", f"    archetype_id: {BLOOD_PRESSURE}\n    tiers: [0]\n", 1
    )
    first, second = load_overrides(write(tmp_path, text))
    assert first.archetype_id == BLOOD_PRESSURE
    assert second.archetype_id is None


def test_a_uuid_object_is_accepted_as_it_is() -> None:
    assert override(versioned_object_id=UUID(VOID)).versioned_object_id == UUID(VOID)
