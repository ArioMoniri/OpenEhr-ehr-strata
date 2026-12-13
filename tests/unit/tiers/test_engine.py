"""The rules engine: predicate semantics, purity and totality (issue 17).

Criterion 4: ``assign`` reads no clock and no global state. Same inputs give
the same output, and changing only ``as_of`` can change only rules that read
it (``within_days``).
The predicate semantics tested here are the ones recorded in ADR-0016.
"""

from __future__ import annotations

import ast
import copy
import json
import pickle
import re
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from tier_factory import (
    ACTIVE,
    AS_OF,
    BLOOD_PRESSURE,
    INACTIVE,
    LAB_RESULT,
    PROBLEM,
    aware_datetimes,
    days_ago,
    make_record,
    records,
)

import ehr_strata.tiers.engine as engine_module
from ehr_strata.contracts import CanonicalRecord, Coded, RuleDocumentError, TierAssignment
from ehr_strata.tiers import EMPTY, OverrideSet, Rule, RuleSet, assign, load_rules

CONTRACT_DATA = Path(__file__).resolve().parents[2] / "contract" / "data"


def rule(rule_id: str, when: dict[str, Any], tiers: list[int], **more: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "id": rule_id,
        "description": f"Test rule {rule_id}.",
        "assign": tiers,
        "when": when,
    }
    if 0 in tiers:
        document["band"] = "current"
    document.update(more)
    return document


def rule_set(*rules: dict[str, Any], **settings_: int) -> RuleSet:
    document: dict[str, Any] = {"version": "test", "rules": list(rules)}
    if settings_:
        document["settings"] = settings_
    return RuleSet.from_document(document)


def holds(when: dict[str, Any], record: CanonicalRecord, as_of: datetime = AS_OF) -> bool:
    """Whether a single condition holds for ``record``."""
    rules = rule_set(rule("R", when, [1]), recent_days=30, episode_window_days=14)
    return assign(record, rules, as_of).rules_fired == ("R",)


@pytest.fixture(scope="module")
def v01() -> RuleSet:
    return load_rules()


@pytest.fixture(scope="module")
def all_predicates() -> RuleSet:
    """The contract example that uses every predicate and combinator."""
    document = json.loads((CONTRACT_DATA / "valid_all_predicates.json").read_text("utf-8"))
    return RuleSet.from_document(document)


# --- Leaf predicates --------------------------------------------------------


def test_rm_type() -> None:
    assert holds({"rm_type": "OBSERVATION"}, make_record())
    assert not holds({"rm_type": "EVALUATION"}, make_record())


def test_composition_category() -> None:
    assert holds({"composition_category": "event"}, make_record())
    assert not holds({"composition_category": "persistent"}, make_record())


def test_subject_is_relative_compares_with_the_stated_value() -> None:
    relative = make_record(subject_is_relative=True)
    assert holds({"subject_is_relative": True}, relative)
    assert not holds({"subject_is_relative": False}, relative)
    assert holds({"subject_is_relative": False}, make_record())


@pytest.mark.parametrize(
    ("pattern", "archetype", "expected"),
    [
        (BLOOD_PRESSURE, BLOOD_PRESSURE, True),
        (BLOOD_PRESSURE, BLOOD_PRESSURE + "x", False),
        (BLOOD_PRESSURE, "x" + BLOOD_PRESSURE, False),
        # A dot is a dot, not "any character".
        (BLOOD_PRESSURE, BLOOD_PRESSURE.replace(".", "x"), False),
        ("openEHR-EHR-OBSERVATION.blood_pressure.v*", BLOOD_PRESSURE, True),
        (
            "openEHR-EHR-OBSERVATION.blood_pressure.v*",
            "openEHR-EHR-OBSERVATION.blood_pressure.v",
            True,
        ),
        ("openEHR-EHR-OBSERVATION.*", BLOOD_PRESSURE, True),
        ("openEHR-EHR-OBSERVATION.*", PROBLEM, False),
        ("*.blood_pressure.*", BLOOD_PRESSURE, True),
        ("*", "anything at all\n", True),
        ("openEHR-EHR-*.v2", BLOOD_PRESSURE, True),
        ("openEHR-EHR-*.v2", BLOOD_PRESSURE + "\n", False),
    ],
)
def test_archetype_pattern(pattern: str, archetype: str, expected: bool) -> None:
    assert holds({"archetype": pattern}, make_record(archetype=archetype)) is expected


def test_qualifier() -> None:
    when = {"qualifier": {"name": "course_label", "in": ["at0079", "at0094"]}}
    assert holds(when, make_record(qualifiers={"course_label": "at0094"}))
    assert not holds(when, make_record(qualifiers={"course_label": "at0081"}))
    assert not holds(when, make_record(qualifiers={"active": "at0094"}))
    assert not holds(when, make_record())


def test_has_code() -> None:
    code = Coded(terminology="SNOMED-CT", code="44054006", display=None, path="/data")
    record = make_record(codes=(code,))
    assert holds({"has_code": {"terminology": "SNOMED-CT"}}, record)
    assert holds({"has_code": {"terminology": "SNOMED-CT", "code": "44054006"}}, record)
    assert not holds({"has_code": {"terminology": "SNOMED-CT", "code": "4405400"}}, record)
    assert not holds({"has_code": {"terminology": "LOINC"}}, record)
    assert not holds({"has_code": {"terminology": "LOINC", "code": "44054006"}}, record)
    assert not holds({"has_code": {"terminology": "SNOMED-CT"}}, make_record())


@pytest.mark.parametrize(
    ("entry_time", "expected"),
    [
        (AS_OF, True),
        (days_ago(29.99), True),
        (days_ago(30), True),  # the boundary is inside the window
        (days_ago(30) - timedelta(microseconds=1), False),
        (days_ago(4000), False),
        (None, False),  # a missing time is never "within"
        (AS_OF + timedelta(days=3), True),  # not before as_of at all
    ],
)
def test_within_days(entry_time: datetime | None, expected: bool) -> None:
    when = {"within_days": {"field": "entry_time", "days": 30}}
    assert holds(when, make_record(entry_time=entry_time)) is expected


def test_within_days_reads_the_named_field() -> None:
    record = make_record(entry_time=days_ago(100), composition_start=days_ago(2))
    assert not holds({"within_days": {"field": "entry_time", "days": 30}}, record)
    assert holds({"within_days": {"field": "composition_start", "days": 30}}, record)


def test_within_days_resolves_setting_references() -> None:
    record = make_record(entry_time=days_ago(20))
    assert holds({"within_days": {"field": "entry_time", "days": "$recent_days"}}, record)
    assert not holds(
        {"within_days": {"field": "entry_time", "days": "$episode_window_days"}}, record
    )


def test_within_days_compares_instants_not_wall_clock_times() -> None:
    plus_14 = timezone(timedelta(hours=14))
    boundary = days_ago(30).astimezone(plus_14)
    when = {"within_days": {"field": "entry_time", "days": 30}}
    assert holds(when, make_record(entry_time=boundary))
    assert holds(
        when, make_record(entry_time=boundary), AS_OF.astimezone(timezone(timedelta(hours=-12)))
    )
    assert not holds(when, make_record(entry_time=boundary - timedelta(seconds=1)))


@pytest.mark.parametrize(
    ("qualifiers", "expected"),
    [
        ({}, False),
        ({"active": ACTIVE}, False),
        # Inactive is not the engine's business: the rule file says what an
        # at-code means (tier rules are data), see the not_resolved anchor.
        ({"active": INACTIVE}, False),
        ({"resolution_date": "2026-11-30T09:00:00Z"}, True),
        ({"resolution_date": "2026-11-30T09:00:00Z", "active": ACTIVE}, True),
        ({"resolution_date": ""}, False),  # an empty value is no date
        ({"resolution_date": " \t\n"}, False),  # nor is white space
        ({"resolution_date": " 2026-11-30 "}, True),
    ],
)
def test_resolved(qualifiers: dict[str, str], expected: bool) -> None:
    record = make_record(archetype=PROBLEM, qualifiers=qualifiers)
    assert holds({"resolved": True}, record) is expected
    assert holds({"resolved": False}, record) is not expected


def test_unknown_archetype_means_named_by_no_rule_in_the_set() -> None:
    rules = rule_set(
        rule("KNOWN-A", {"archetype": PROBLEM}, [1]),
        rule("KNOWN-B", {"all": [{"not": {"archetype": "openEHR-EHR-OBSERVATION.*"}}]}, [1]),
        rule("UNKNOWN", {"unknown_archetype": True}, [2]),
        rule("NOT-UNKNOWN", {"unknown_archetype": False}, [2]),
    )
    assert rules.known_archetypes == (PROBLEM, "openEHR-EHR-OBSERVATION.*")

    def fired(archetype: str) -> set[str]:
        return set(assign(make_record(archetype=archetype), rules, AS_OF).rules_fired)

    assert "NOT-UNKNOWN" in fired(PROBLEM) and "UNKNOWN" not in fired(PROBLEM)
    # Named only inside a "not": still an archetype the rule set knows.
    assert "NOT-UNKNOWN" in fired(LAB_RESULT) and "UNKNOWN" not in fired(LAB_RESULT)
    other = "openEHR-EHR-ACTION.medication.v1"
    assert "UNKNOWN" in fired(other) and "NOT-UNKNOWN" not in fired(other)


def test_knows_matches_the_whole_archetype_id() -> None:
    rules = rule_set(
        rule("A", {"archetype": PROBLEM}, [1]),
        rule("B", {"archetype": "openEHR-EHR-OBSERVATION.pulse.v*"}, [1]),
    )
    assert rules.knows(PROBLEM)
    assert rules.knows("openEHR-EHR-OBSERVATION.pulse.v2")
    # A known id is not known as the beginning or the end of a longer one.
    assert not rules.knows(PROBLEM + "0")
    assert not rules.knows(PROBLEM + ".extra")
    assert not rules.knows("x" + PROBLEM)
    assert not rules.knows("xopenEHR-EHR-OBSERVATION.pulse.v2")
    assert not rules.knows("")
    longer = make_record(archetype=PROBLEM + "0")
    unknown = rule_set(
        rule("A", {"archetype": PROBLEM}, [1]), rule("U", {"unknown_archetype": True}, [2])
    )
    assert assign(longer, unknown, AS_OF).rules_fired == ("U",)


def test_every_archetype_is_unknown_to_a_rule_set_that_names_none() -> None:
    rules = rule_set(rule("UNKNOWN", {"unknown_archetype": True}, [2]))
    assert rules.known_archetypes == ()
    assert assign(make_record(), rules, AS_OF).rules_fired == ("UNKNOWN",)


# --- Combinators ------------------------------------------------------------

TRUE = {"rm_type": "OBSERVATION"}
FALSE = {"rm_type": "ACTION"}


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        ({"all": [TRUE]}, True),
        ({"all": [TRUE, TRUE]}, True),
        ({"all": [TRUE, FALSE]}, False),
        ({"any": [FALSE]}, False),
        ({"any": [FALSE, TRUE]}, True),
        ({"not": FALSE}, True),
        ({"not": TRUE}, False),
        ({"not": {"any": [FALSE, {"all": [TRUE, {"not": TRUE}]}]}}, True),
    ],
)
def test_combinators(when: dict[str, Any], expected: bool) -> None:
    assert holds(when, make_record()) is expected


# --- assign -----------------------------------------------------------------


def test_assignment_carries_record_id_version_and_as_of() -> None:
    record = make_record(record_id="b" * 64)
    rules = rule_set(rule("R", TRUE, [1]))
    as_of = AS_OF.astimezone(timezone(timedelta(hours=5, minutes=30)))
    result = assign(record, rules, as_of)
    assert isinstance(result, TierAssignment)
    assert result.record_id == "b" * 64
    assert result.rules_version == "test"
    assert result.as_of == as_of
    assert result.as_of.utcoffset() == timedelta(hours=5, minutes=30)
    assert result.override is None


def test_tiers_are_the_union_of_the_rules_that_fire() -> None:
    rules = rule_set(
        rule("A", TRUE, [0], band="past"),
        rule("B", TRUE, [1, 2]),
        rule("C", FALSE, [2]),
        rule("D", TRUE, [1]),
    )
    result = assign(make_record(), rules, AS_OF)
    assert result.tiers == frozenset({0, 1, 2})
    assert result.rules_fired == ("A", "B", "D")
    assert result.band == "past"


def test_band_is_current_if_any_tier_0_rule_says_current() -> None:
    rules = rule_set(
        rule("PAST", TRUE, [0], band="past"),
        rule("CURRENT", TRUE, [0, 1], band="current"),
        rule("PAST-2", TRUE, [0], band="past"),
    )
    assert assign(make_record(), rules, AS_OF).band == "current"


def test_a_tier_0_rule_that_does_not_fire_has_no_say_in_the_band() -> None:
    rules = rule_set(rule("PAST", TRUE, [0], band="past"), rule("CURRENT", FALSE, [0]))
    assert assign(make_record(), rules, AS_OF).band == "past"


def test_no_rule_fires_gives_an_unassigned_record_not_an_error() -> None:
    result = assign(make_record(), rule_set(rule("R", FALSE, [1])), AS_OF)
    assert result.tiers == frozenset()
    assert result.band is None
    assert result.rules_fired == ()


def test_a_reporting_rule_is_named_although_it_assigns_nothing() -> None:
    rules = rule_set(rule("REPORT-ME", TRUE, [], report=True))
    result = assign(make_record(), rules, AS_OF)
    assert result.tiers == frozenset()
    assert result.rules_fired == ("REPORT-ME",)
    assert rules.rules[0].report is True


def test_rules_fired_is_in_rule_file_order_and_order_does_not_change_the_outcome() -> None:
    documents = [
        rule("Z-FIRST", TRUE, [1]),
        rule("A-SECOND", TRUE, [0], band="past"),
        rule("M-THIRD", TRUE, [0, 2]),
    ]
    forwards = assign(make_record(), rule_set(*documents), AS_OF)
    backwards = assign(make_record(), rule_set(*reversed(documents)), AS_OF)
    assert forwards.rules_fired == ("Z-FIRST", "A-SECOND", "M-THIRD")
    assert backwards.rules_fired == ("M-THIRD", "A-SECOND", "Z-FIRST")
    assert forwards.tiers == backwards.tiers == frozenset({0, 1, 2})
    assert forwards.band == backwards.band == "current"


def test_as_of_must_be_timezone_aware() -> None:
    rules = rule_set(rule("R", TRUE, [1]))
    with pytest.raises(ValueError, match="timezone-aware") as caught:
        assign(make_record(), rules, datetime(2026, 12, 1, 12, 0))
    # Refused by ensure_aware before any rule is evaluated, not later by the
    # result model, whose error is a subclass of ValueError.
    assert type(caught.value) is ValueError
    assert str(caught.value) == "datetime must be timezone-aware (it has no UTC offset)"


def test_overrides_are_accepted_and_do_nothing_yet() -> None:
    # Overrides arrive with issue 18. Until then the parameter exists so that
    # the signature of SPEC section 7 is already the real one.
    rules = rule_set(rule("R", TRUE, [1]))
    record = make_record()
    plain = assign(record, rules, AS_OF)
    assert assign(record, rules, AS_OF, EMPTY) == plain
    assert assign(record, rules, AS_OF, overrides=OverrideSet()) == plain
    assert plain.override is None
    assert OverrideSet() == EMPTY


# --- RuleSet ----------------------------------------------------------------


def test_rule_set_exposes_version_settings_and_rules() -> None:
    rules = rule_set(
        rule("A", {"within_days": {"field": "entry_time", "days": "$recent_days"}}, [0]),
        rule(
            "B", {"not": {"any": [TRUE, {"within_days": {"field": "entry_time", "days": 3}}]}}, [2]
        ),
        rule("C", TRUE, [1, 2]),
        recent_days=7,
    )
    assert rules.version == "test"
    assert rules.settings.recent_days == 7
    assert rules.settings.episode_window_days is None
    assert [r.id for r in rules.rules] == ["A", "B", "C"]
    assert all(isinstance(r, Rule) for r in rules.rules)
    first, second, third = rules.rules
    assert (first.tiers, first.band, first.report) == (frozenset({0}), "current", False)
    assert third.tiers == frozenset({1, 2}) and third.band is None
    assert first.description == "Test rule A."
    # Which rules read as_of is known without evaluating anything.
    assert (first.reads_as_of, second.reads_as_of, third.reads_as_of) == (True, True, False)


def test_rule_set_is_immutable_hashable_and_picklable() -> None:
    rules = rule_set(rule("A", {"archetype": "openEHR-EHR-*.v2"}, [1]), recent_days=7)
    with pytest.raises(FrozenInstanceError):
        rules.version = "other"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        rules.rules[0].tiers = frozenset({2})  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        rules.settings.recent_days = 1  # type: ignore[misc]
    assert isinstance(rules.rules, tuple)
    same = rule_set(rule("A", {"archetype": "openEHR-EHR-*.v2"}, [1]), recent_days=7)
    assert rules == same and hash(rules) == hash(same)
    assert pickle.loads(pickle.dumps(rules)) == rules
    assert copy.deepcopy(rules) == rules
    restored = pickle.loads(pickle.dumps(rules))
    assert assign(make_record(), restored, AS_OF) == assign(make_record(), rules, AS_OF)


def test_from_document_does_not_keep_or_change_the_document() -> None:
    document: dict[str, Any] = {
        "version": "test",
        "settings": {"recent_days": 7},
        "rules": [rule("A", {"qualifier": {"name": "active", "in": [ACTIVE]}}, [1])],
    }
    before = copy.deepcopy(document)
    rules = RuleSet.from_document(document)
    assert document == before
    record = make_record(qualifiers={"active": ACTIVE})
    expected = assign(record, rules, AS_OF)
    document["version"] = "changed"
    document["rules"][0]["when"]["qualifier"]["in"].clear()
    document["rules"][0]["assign"].append(2)
    assert assign(record, rules, AS_OF) == expected


@pytest.mark.parametrize(
    "document",
    [
        {"version": "x", "rules": []},
        {"version": "x", "rules": [{"id": "A", "description": "d", "assign": [1], "when": {}}]},
        {
            "version": "x",
            "rules": [
                rule("A", {"within_days": {"field": "entry_time", "days": "$recent_days"}}, [1])
            ],
        },
        {"version": "x", "rules": [rule("A", {"colour": "red"}, [1])]},
        None,
        [],
    ],
)
def test_from_document_rejects_an_invalid_document(document: Any) -> None:
    with pytest.raises(RuleDocumentError):
        RuleSet.from_document(document)


# --- Purity and totality ----------------------------------------------------

property_test = pytest.mark.property


@property_test
@settings(deadline=None)
@given(record=records(), as_of=aware_datetimes)
def test_same_inputs_give_the_same_output(
    v01: RuleSet, all_predicates: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    for rules in (v01, all_predicates):
        first = assign(record, rules, as_of)
        # A copy of every input: nothing may depend on object identity or on
        # state left behind by the first call.
        again = assign(record.model_copy(deep=True), pickle.loads(pickle.dumps(rules)), as_of)
        assert first == again
        assert first.model_dump_json() == again.model_dump_json()


@property_test
@settings(deadline=None)
@given(record=records(), as_of=aware_datetimes)
def test_assign_is_total_and_its_result_is_consistent(
    v01: RuleSet, all_predicates: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    for rules in (v01, all_predicates):
        result = assign(record, rules, as_of)  # must not raise
        by_id = {r.id: r for r in rules.rules}
        fired = [by_id[rule_id] for rule_id in result.rules_fired]
        assert result.record_id == record.record_id
        assert result.rules_version == rules.version
        assert result.as_of == as_of
        assert result.tiers == frozenset().union(*(r.tiers for r in fired))
        assert list(result.rules_fired) == [r.id for r in rules.rules if r.id in result.rules_fired]
        assert (result.band is not None) == (0 in result.tiers)


@property_test
@settings(deadline=None)
@given(record=records(), first=aware_datetimes, second=aware_datetimes)
def test_changing_only_as_of_changes_only_rules_that_read_it(
    v01: RuleSet,
    all_predicates: RuleSet,
    record: CanonicalRecord,
    first: datetime,
    second: datetime,
) -> None:
    for rules in (v01, all_predicates):
        recency = {r.id for r in rules.rules if r.reads_as_of}
        assert recency and recency != {r.id for r in rules.rules}
        one = assign(record, rules, first)
        two = assign(record, rules, second)
        assert set(one.rules_fired) ^ set(two.rules_fired) <= recency
        if not (set(one.rules_fired) | set(two.rules_fired)) & recency:
            assert one.model_copy(update={"as_of": second}) == two


@property_test
@settings(deadline=None)
@given(record=records(), first=aware_datetimes, second=aware_datetimes)
def test_a_rule_set_without_within_days_ignores_as_of(
    record: CanonicalRecord, first: datetime, second: datetime
) -> None:
    document = json.loads((CONTRACT_DATA / "valid_all_predicates.json").read_text("utf-8"))
    document["rules"] = [r for r in document["rules"] if "within_days" not in json.dumps(r)]
    rules = RuleSet.from_document(document)
    assert len(rules.rules) >= 5
    one = assign(record, rules, first)
    assert one.model_copy(update={"as_of": second}) == assign(record, rules, second)


@property_test
@settings(deadline=None)
@given(record=records(), as_of=aware_datetimes)
def test_v0_1_never_puts_a_tier_2_record_in_another_tier(
    v01: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    result = assign(record, v01, as_of)
    if 2 in result.tiers:
        assert result.tiers == frozenset({2})


@property_test
@settings(deadline=None)
@given(record=records(), as_of=aware_datetimes)
def test_v0_1_assigns_or_reports_every_record(
    v01: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    # Invariant I5 at the level of the rule file: a record leaves with a tier
    # or with the reporting rule that says why it has none.
    result = assign(record, v01, as_of)
    assert result.rules_fired
    if not result.tiers:
        reporting = {r.id for r in v01.rules if r.report}
        assert set(result.rules_fired) <= reporting


def test_the_engine_imports_nothing_that_reads_a_clock_or_the_environment() -> None:
    # A static check to go with the property tests: the module that evaluates
    # rules has no import through which it could read a clock, the
    # environment, the file system or a random source, and calls no "now".
    source = Path(engine_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {
        "__future__",
        "collections",
        "dataclasses",
        "datetime",
        "re",
        "typing",
        "ehr_strata",
    }
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not called & {"now", "utcnow", "today", "time", "getenv", "open"}
    assert not any(isinstance(node, (ast.Global, ast.Nonlocal)) for node in ast.walk(tree))


def test_the_engine_contains_no_at_code() -> None:
    # Tier rules are data (CLAUDE.md): what an at-code means is said in the
    # rule file, never in the module that evaluates it.
    source = Path(engine_module.__file__).read_text(encoding="utf-8")
    assert re.findall(r"at\d{4}", source) == []


def test_as_of_far_from_the_record_does_not_overflow() -> None:
    plus_14 = timezone(timedelta(hours=14))
    earliest = datetime.min.replace(tzinfo=plus_14)
    latest = datetime.max.replace(tzinfo=timezone(timedelta(hours=-12)))
    when = {"within_days": {"field": "entry_time", "days": 30}}
    assert not holds(when, make_record(entry_time=earliest), latest)
    assert holds(when, make_record(entry_time=latest), earliest)
    assert holds(when, make_record(entry_time=earliest), datetime.min.replace(tzinfo=UTC))
