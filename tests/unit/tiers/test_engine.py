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
from hypothesis import example, given, settings
from hypothesis import strategies as st
from tier_factory import (
    ACTIVE,
    ANALYTE_CLUSTER,
    AS_OF,
    BLOOD_PRESSURE,
    FAMILY_HISTORY,
    FAMILY_HISTORY_OTHER_VERSIONS,
    FAMILY_HISTORY_SPECIALISED,
    INACTIVE,
    LAB_RESULT,
    MEDICATION_ACTION,
    OLD_CONTAINS_QUALIFIER,
    PROBLEM,
    QUALIFIER_CLUSTER,
    SPECIMEN_CLUSTER,
    VARIANT_CLUSTER,
    VARIANT_CLUSTER_OTHER_VERSION,
    VARIANT_CLUSTER_SPECIALISED,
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


def rule_set(*rules: dict[str, Any], known: list[str] | None = None, **settings_: int) -> RuleSet:
    document: dict[str, Any] = {"version": "test", "rules": list(rules)}
    if known is not None:
        document["known_archetypes"] = known
    if settings_:
        document["settings"] = settings_
    return RuleSet.from_document(document)


def holds(when: dict[str, Any], record: CanonicalRecord, as_of: datetime = AS_OF) -> bool:
    """Whether a single condition holds for ``record``.

    Every archetype is known to the rule set, so that a condition may name any.
    """
    rules = rule_set(rule("R", when, [1]), known=["*"], recent_days=30, episode_window_days=14)
    return assign(record, rules, as_of).rules_fired == ("R",)


def problems_of(document: Any) -> tuple[str, ...]:
    with pytest.raises(RuleDocumentError) as caught:
        RuleSet.from_document(document)
    assert caught.value.problems
    return caught.value.problems


@pytest.fixture(scope="module")
def shipped() -> RuleSet:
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


# The mirror's own example of a specialised archetype and its parent (commit
# 1801d13): "fluid_output-blood.v0" has "specialise ...fluid_output.v1".
FLUID_OUTPUT = "openEHR-EHR-OBSERVATION.fluid_output.v1"
FLUID_OUTPUT_BLOOD = "openEHR-EHR-OBSERVATION.fluid_output-blood.v0"
# Specialised twice; its parent is "imaging_exam-lesion.v0".
ADNEXAL_MASS = "openEHR-EHR-CLUSTER.imaging_exam-lesion-adnexal_mass.v0"


@pytest.mark.parametrize(
    ("pattern", "archetype", "expected"),
    [
        # A specialisation is written "<parent concept>-<child concept>". The
        # pattern for the versions of an archetype does not match it; the
        # pattern with "-*" after the concept does, at any depth, and does not
        # match the parent.
        ("openEHR-EHR-OBSERVATION.fluid_output.v*", FLUID_OUTPUT, True),
        ("openEHR-EHR-OBSERVATION.fluid_output.v*", FLUID_OUTPUT_BLOOD, False),
        ("openEHR-EHR-OBSERVATION.fluid_output-*.v*", FLUID_OUTPUT_BLOOD, True),
        ("openEHR-EHR-OBSERVATION.fluid_output-*.v*", FLUID_OUTPUT, False),
        ("openEHR-EHR-CLUSTER.imaging_exam-*.v*", ADNEXAL_MASS, True),
        ("openEHR-EHR-CLUSTER.imaging_exam-lesion-*.v*", ADNEXAL_MASS, True),
        # A longer concept name is another archetype, not a specialisation.
        (
            "openEHR-EHR-OBSERVATION.fluid_output-*.v*",
            "openEHR-EHR-OBSERVATION.fluid_outputs.v1",
            False,
        ),
        # "v*" is any text after ".v". (A version of three numbers, as ADL 2
        # writes it, is not in the mirror, which holds ADL 1.4 files only.)
        (
            "openEHR-EHR-OBSERVATION.fluid_output.v*",
            "openEHR-EHR-OBSERVATION.fluid_output.v1.0.2",
            True,
        ),
    ],
)
def test_archetype_pattern_and_specialised_archetype_ids(
    pattern: str, archetype: str, expected: bool
) -> None:
    assert holds({"archetype": pattern}, make_record(archetype=archetype)) is expected
    contained = make_record(contained_archetypes=(archetype,))
    assert holds({"contains_archetype": pattern}, contained) is expected


@pytest.mark.parametrize(
    ("pattern", "contained", "expected"),
    [
        (VARIANT_CLUSTER, (VARIANT_CLUSTER,), True),
        (VARIANT_CLUSTER, (ANALYTE_CLUSTER, SPECIMEN_CLUSTER, VARIANT_CLUSTER), True),
        (VARIANT_CLUSTER, (), False),
        (VARIANT_CLUSTER, (ANALYTE_CLUSTER, SPECIMEN_CLUSTER), False),
        # The whole id, as for "archetype".
        (VARIANT_CLUSTER, (VARIANT_CLUSTER + "0",), False),
        (VARIANT_CLUSTER, ("x" + VARIANT_CLUSTER,), False),
        (VARIANT_CLUSTER, (VARIANT_CLUSTER.replace(".", "x"),), False),
        (VARIANT_CLUSTER, (VARIANT_CLUSTER_OTHER_VERSION,), False),
        # The same wildcard as "archetype".
        ("openEHR-EHR-CLUSTER.genomic_variant_result.v*", (VARIANT_CLUSTER_OTHER_VERSION,), True),
        ("openEHR-EHR-CLUSTER.genomic_variant_result.v*", (VARIANT_CLUSTER_SPECIALISED,), False),
        ("openEHR-EHR-CLUSTER.genomic_variant_result-*.v*", (VARIANT_CLUSTER_SPECIALISED,), True),
        ("openEHR-EHR-CLUSTER.*", (QUALIFIER_CLUSTER,), True),
        ("*", (QUALIFIER_CLUSTER,), True),
        # "Contains" needs something contained.
        ("*", (), False),
    ],
)
def test_contains_archetype(pattern: str, contained: tuple[str, ...], expected: bool) -> None:
    record = make_record(archetype=LAB_RESULT, contained_archetypes=contained)
    assert holds({"contains_archetype": pattern}, record) is expected


def test_contains_archetype_does_not_read_the_archetype_of_the_entry() -> None:
    # The two predicates read two fields: the entry's own archetype is not
    # "contained", and a contained archetype is not the entry's.
    record = make_record(archetype=LAB_RESULT, contained_archetypes=(ANALYTE_CLUSTER,))
    assert not holds({"contains_archetype": LAB_RESULT}, record)
    assert not holds({"archetype": ANALYTE_CLUSTER}, record)
    assert holds({"archetype": LAB_RESULT}, record)
    assert holds({"contains_archetype": ANALYTE_CLUSTER}, record)


def test_a_qualifier_named_contains_has_no_special_meaning() -> None:
    # The "contains:<archetype id>" qualifier of rule file 0.1 is gone: only
    # the field counts, and a qualifier of that name is a qualifier like any.
    marked = make_record(archetype=LAB_RESULT, qualifiers={OLD_CONTAINS_QUALIFIER: "true"})
    assert not holds({"contains_archetype": VARIANT_CLUSTER}, marked)
    assert not holds({"contains_archetype": "*"}, marked)
    assert holds({"qualifier": {"name": OLD_CONTAINS_QUALIFIER, "in": ["true"]}}, marked)
    source = Path(engine_module.__file__).read_text(encoding="utf-8")
    assert "contains:" not in source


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


def test_unknown_archetype_means_not_in_the_list_of_known_archetypes() -> None:
    rules = rule_set(
        rule("NAMES-ONE", {"archetype": PROBLEM}, [1]),
        rule("UNKNOWN", {"unknown_archetype": True}, [1]),
        rule("NOT-UNKNOWN", {"unknown_archetype": False}, [1]),
        known=["openEHR-EHR-OBSERVATION.*", PROBLEM],
    )
    # The list of the rule file, sorted; nothing is added from the rules.
    assert rules.known_archetypes == (PROBLEM, "openEHR-EHR-OBSERVATION.*")

    def fired(archetype: str) -> set[str]:
        return set(assign(make_record(archetype=archetype), rules, AS_OF).rules_fired)

    assert "NOT-UNKNOWN" in fired(PROBLEM) and "UNKNOWN" not in fired(PROBLEM)
    assert "NOT-UNKNOWN" in fired(LAB_RESULT) and "UNKNOWN" not in fired(LAB_RESULT)
    other = "openEHR-EHR-ACTION.medication.v1"
    assert "UNKNOWN" in fired(other) and "NOT-UNKNOWN" not in fired(other)


def test_an_archetype_named_only_by_a_rule_is_not_known() -> None:
    # One definition of "known": the top-level list. A Tier 2 rule may name
    # an archetype that is not in it; that does not make the archetype known.
    rules = rule_set(
        rule("T2", {"archetype": FAMILY_HISTORY}, [2]),
        rule("UNKNOWN", {"unknown_archetype": True}, [], report=True),
        rule("NOT-UNKNOWN", {"unknown_archetype": False}, [], report=True),
        known=[PROBLEM],
    )
    assert rules.known_archetypes == (PROBLEM,)
    assert not rules.knows(FAMILY_HISTORY)
    assert assign(make_record(archetype=FAMILY_HISTORY), rules, AS_OF).rules_fired == (
        "T2",
        "UNKNOWN",
    )


def test_known_archetypes_are_sorted_and_do_not_alias_the_document() -> None:
    known = [PROBLEM, BLOOD_PRESSURE, LAB_RESULT]
    rules = rule_set(rule("A", {"unknown_archetype": False}, [1]), known=known)
    assert rules.known_archetypes == tuple(sorted(known))
    known.clear()
    assert rules.knows(PROBLEM)


def test_knows_matches_the_whole_archetype_id() -> None:
    rules = rule_set(
        rule("U", {"unknown_archetype": True}, [1]),
        known=[PROBLEM, "openEHR-EHR-OBSERVATION.pulse.v*"],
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
    assert assign(longer, rules, AS_OF).rules_fired == ("U",)


@pytest.mark.parametrize("known", [None, []], ids=["no-list", "empty-list"])
def test_every_archetype_is_unknown_to_a_rule_set_that_lists_none(known: list[str] | None) -> None:
    rules = rule_set(rule("UNKNOWN", {"unknown_archetype": True}, [1]), known=known)
    assert rules.known_archetypes == ()
    assert assign(make_record(), rules, AS_OF).rules_fired == ("UNKNOWN",)


def test_a_contained_archetype_does_not_make_an_entry_known() -> None:
    rules = rule_set(rule("UNKNOWN", {"unknown_archetype": True}, [1]), known=[ANALYTE_CLUSTER])
    record = make_record(archetype=LAB_RESULT, contained_archetypes=(ANALYTE_CLUSTER,))
    assert assign(record, rules, AS_OF).rules_fired == ("UNKNOWN",)


# --- A rule may only name an archetype the rule file accounts for --------------
#
# The hole this closes: a rule named an entry archetype that was not in the
# list the composition rules read. Being named made it "known", so the unknown
# rules passed its entries by, and an old one came out with no tier and no rule
# to say why.

PROCEDURE = "openEHR-EHR-ACTION.procedure.v1"  # in the CKM mirror, not in the rule file


def test_a_rule_that_names_an_archetype_outside_the_known_list_is_rejected() -> None:
    document = {
        "version": "x",
        "known_archetypes": [PROBLEM],
        "rules": [
            rule("OK", {"archetype": PROBLEM}, [1]),
            rule("PROCEDURE", {"all": [{"rm_type": "ACTION"}, {"archetype": PROCEDURE}]}, [1]),
        ],
    }
    problems = problems_of(document)
    assert len(problems) == 1
    assert problems[0].startswith("rules[1].when: ")
    assert PROCEDURE in problems[0]
    assert "known_archetypes" in problems[0]
    document["known_archetypes"].append(PROCEDURE)
    assert RuleSet.from_document(document).knows(PROCEDURE)


@pytest.mark.parametrize(
    "when",
    [
        {"archetype": PROCEDURE},
        {"not": {"archetype": PROCEDURE}},
        {"any": [{"rm_type": "ACTION"}, {"all": [{"not": {"archetype": PROCEDURE}}]}]},
        # A pattern is covered only if everything it matches is known.
        {"archetype": "openEHR-EHR-ACTION.*"},
        {"archetype": "openEHR-EHR-EVALUATION.problem_diagnosis.v*"},
        {"archetype": "*"},
    ],
    ids=json.dumps,
)
@pytest.mark.parametrize("tiers", [[0], [1], [0, 1], []], ids=str)
def test_an_uncovered_archetype_is_rejected_wherever_it_is_named(
    when: dict[str, Any], tiers: list[int]
) -> None:
    more = {} if tiers else {"report": True}
    problems = problems_of(
        {"version": "x", "known_archetypes": [PROBLEM], "rules": [rule("R", when, tiers, **more)]}
    )
    assert len(problems) == 1
    assert problems[0].startswith("rules[0].when: ")


@pytest.mark.parametrize(
    ("known", "pattern"),
    [
        ([PROBLEM], PROBLEM),
        (["openEHR-EHR-OBSERVATION.pulse.v*"], "openEHR-EHR-OBSERVATION.pulse.v2"),
        (["openEHR-EHR-OBSERVATION.pulse.v*"], "openEHR-EHR-OBSERVATION.pulse.v*"),
        (["openEHR-EHR-OBSERVATION.*"], "openEHR-EHR-OBSERVATION.pulse.v*"),
        (["openEHR-EHR-*.v2", PROBLEM], "openEHR-EHR-OBSERVATION.*.v2"),
        (["*"], "openEHR-EHR-*"),
        (["*"], "*"),
    ],
)
def test_an_archetype_pattern_covered_by_the_known_list_is_accepted(
    known: list[str], pattern: str
) -> None:
    rule_set(rule("R", {"archetype": pattern}, [1]), known=known)


@pytest.mark.parametrize(
    ("known", "pattern"),
    [
        ([], PROBLEM),
        (["openEHR-EHR-OBSERVATION.pulse.v2"], "openEHR-EHR-OBSERVATION.pulse.v*"),
        (["openEHR-EHR-OBSERVATION.pulse.v*"], "openEHR-EHR-OBSERVATION.*"),
        (["openEHR-EHR-OBSERVATION.*.v2"], "openEHR-EHR-OBSERVATION.*"),
        (["*.v2"], "*"),
        ([PROBLEM], PROBLEM + "0"),
    ],
)
def test_an_archetype_pattern_wider_than_the_known_list_is_rejected(
    known: list[str], pattern: str
) -> None:
    problems = problems_of(
        {
            "version": "x",
            "known_archetypes": known,
            "rules": [rule("R", {"archetype": pattern}, [1])],
        }
    )
    assert pattern in problems[0]


def test_without_a_known_list_no_rule_outside_tier_2_can_name_an_archetype() -> None:
    assert problems_of({"version": "x", "rules": [rule("R", {"archetype": PROBLEM}, [1])]})


def test_a_tier_2_rule_may_name_an_archetype_that_is_not_in_the_list() -> None:
    # Family history is not one of the entry archetypes the composition rules
    # apply to; the Tier 2 rule that names it accounts for it, and so the
    # exclusion in another rule may name it too, exactly or more narrowly.
    family = {"archetype": "openEHR-EHR-EVALUATION.family_history.v*"}
    rules = rule_set(
        rule("T2", family, [2]),
        rule("T1", {"all": [{"composition_category": "persistent"}, {"not": family}]}, [1]),
        rule("V2", {"all": [{"archetype": FAMILY_HISTORY}, {"not": family}]}, [], report=True),
    )
    assert rules.known_archetypes == ()
    assert assign(make_record(archetype=FAMILY_HISTORY), rules, AS_OF).tiers == frozenset({2})


def test_contains_archetype_patterns_need_not_be_known() -> None:
    # They name what is inside an entry, not an entry archetype.
    rule_set(rule("R", {"contains_archetype": ANALYTE_CLUSTER}, [1]))


def test_all_problems_of_a_rule_set_are_reported_together() -> None:
    problems = problems_of(
        {
            "version": "x",
            "rules": [
                rule("A", {"archetype": PROBLEM}, [1]),
                rule("B", {"archetype": PROCEDURE}, [0]),
                rule("C", {"subject_is_relative": True}, [1, 2]),
            ],
        }
    )
    assert len(problems) >= 3
    assert list(problems) == sorted(problems)


# --- Tier 2 is exclusive, by the structure of the rule set --------------------
#
# A record that a Tier 2 rule matches must be in Tier 2 only (invariant I4:
# Tier 2 has its own index and scope). ``RuleSet.from_document`` accepts a rule
# set only if that follows from the form of its conditions: a rule that assigns
# Tier 2 assigns nothing else, and every rule that assigns Tier 0 or Tier 1
# carries the negation of every Tier 2 rule's condition.

RELATIVE = {"subject_is_relative": True}
FAMILY = {
    "any": [
        {"archetype": "openEHR-EHR-EVALUATION.family_history.v*"},
        {"archetype": "openEHR-EHR-EVALUATION.family_history-*.v*"},
    ]
}
VARIANT = {"contains_archetype": "openEHR-EHR-CLUSTER.genomic_variant_result.v*"}
NOT_HEREDITARY = {"not": {"any": [RELATIVE, FAMILY, VARIANT]}}
TIER_2_RULES = [rule("T2-R", RELATIVE, [2]), rule("T2-F", FAMILY, [2]), rule("T2-V", VARIANT, [2])]
EVENT = {"composition_category": "event"}


@pytest.mark.parametrize("tiers", [[0, 2], [1, 2], [0, 1, 2]], ids=str)
def test_a_rule_that_assigns_tier_2_must_assign_nothing_else(tiers: list[int]) -> None:
    problems = problems_of({"version": "x", "rules": [rule("MIXED", RELATIVE, tiers)]})
    assert len(problems) == 1
    assert problems[0].startswith("rules[0].assign: ")
    assert "tier 2" in problems[0].lower()


@pytest.mark.parametrize("tiers", [[0], [1], [0, 1]], ids=str)
@pytest.mark.parametrize(
    "when",
    [
        EVENT,
        {"all": [EVENT, {"rm_type": "OBSERVATION"}]},
        # Excludes two of the three Tier 2 conditions.
        {"all": [EVENT, {"not": {"any": [RELATIVE, FAMILY]}}]},
        # Excludes a narrower condition than the Tier 2 rule has.
        {
            "all": [
                EVENT,
                {"not": {"any": [RELATIVE, FAMILY]}},
                {"not": {"contains_archetype": VARIANT_CLUSTER}},
            ]
        },
        # The exclusion is only one branch of an "any".
        {"any": [EVENT, NOT_HEREDITARY]},
        # A double negation is not an exclusion.
        {"all": [EVENT, {"not": {"not": {"any": [RELATIVE, FAMILY, VARIANT]}}}]},
        # Excluding all three at once is not excluding each of them.
        {"all": [EVENT, {"not": {"all": [RELATIVE, FAMILY, VARIANT]}}]},
        # The opposite value is another condition.
        {"all": [EVENT, {"subject_is_relative": False}, {"not": {"any": [FAMILY, VARIANT]}}]},
        # Only one of the two archetype patterns of T2-F is excluded.
        {"all": [EVENT, {"not": {"archetype": "openEHR-EHR-EVALUATION.family_history.v*"}}]},
        {
            "all": [
                EVENT,
                {
                    "not": {
                        "any": [
                            RELATIVE,
                            {"archetype": "openEHR-EHR-EVALUATION.family_history.v*"},
                            VARIANT,
                        ]
                    }
                },
            ]
        },
        # One version is not every version.
        {
            "all": [
                EVENT,
                {
                    "not": {
                        "any": [
                            RELATIVE,
                            {"archetype": "openEHR-EHR-EVALUATION.family_history.v2"},
                            {"archetype": "openEHR-EHR-EVALUATION.family_history-*.v*"},
                            VARIANT,
                        ]
                    }
                },
            ]
        },
    ],
    ids=json.dumps,
)
def test_a_tier_0_or_1_rule_that_does_not_exclude_every_tier_2_rule_is_rejected(
    when: dict[str, Any], tiers: list[int]
) -> None:
    problems = problems_of({"version": "x", "rules": [*TIER_2_RULES, rule("OPEN", when, tiers)]})
    assert problems
    for problem in problems:
        assert problem.startswith("rules[3].when: ")
        assert "Tier 2" in problem
    # Each Tier 2 rule that is not excluded is named.
    assert any("T2-" in problem for problem in problems)


def test_the_problem_names_exactly_the_tier_2_rules_that_are_not_excluded() -> None:
    when = {"all": [EVENT, {"not": {"any": [RELATIVE, FAMILY]}}]}
    problems = problems_of({"version": "x", "rules": [*TIER_2_RULES, rule("OPEN", when, [0])]})
    assert len(problems) == 1
    assert "T2-V" in problems[0] and "T2-R" not in problems[0] and "T2-F" not in problems[0]


OBSERVATION = {"rm_type": "OBSERVATION"}
EVALUATION = {"rm_type": "EVALUATION"}


@pytest.mark.parametrize(
    ("tier_2", "when", "both"),
    [
        # A family history archetype of the second pattern is left open.
        (FAMILY, {"not": FAMILY["any"][0]}, make_record(archetype=FAMILY_HISTORY_SPECIALISED)),
        # Excluding version 2 leaves version 1 open.
        (
            FAMILY,
            {
                "not": {
                    "any": [
                        {"archetype": "openEHR-EHR-EVALUATION.family_history.v2"},
                        FAMILY["any"][1],
                    ]
                }
            },
            make_record(archetype=FAMILY_HISTORY_OTHER_VERSIONS[1]),
        ),
        # "Not an observation" is not excluded by "an observation or an
        # evaluation": an evaluation is both.
        ({"not": OBSERVATION}, {"not": {"not": {"any": [OBSERVATION, EVALUATION]}}}, None),
    ],
    ids=["second pattern", "one version", "double negation of a wider any"],
)
def test_a_rule_that_excludes_only_part_of_a_tier_2_condition_is_rejected(
    tier_2: dict[str, Any], when: dict[str, Any], both: CanonicalRecord | None
) -> None:
    # The refusal is right: a record matches both conditions.
    record = both if both is not None else make_record(archetype=PROBLEM)
    assert holds(tier_2, record) and holds(when, record)
    for tiers in ([0], [1]):
        document = {
            "version": "x",
            "known_archetypes": ["*"],
            "rules": [rule("T2", tier_2, [2]), rule("OPEN", when, tiers)],
        }
        problems = problems_of(document)
        assert len(problems) == 1
        assert problems[0].startswith(
            "rules[1].when: does not exclude the condition of Tier 2 rule T2;"
        )


def test_excluding_one_condition_of_a_tier_2_all_is_enough() -> None:
    # No record is a relative's evaluation and not a relative's.
    rules = rule_set(
        rule("T2", {"all": [RELATIVE, EVALUATION]}, [2]),
        rule("T0", {"all": [EVENT, {"not": RELATIVE}]}, [0]),
        rule("T1", {"not": EVALUATION}, [1]),
    )
    relative_problem = make_record(archetype=PROBLEM, subject_is_relative=True)
    assert assign(relative_problem, rules, AS_OF).tiers == frozenset({2})
    relative_reading = make_record(subject_is_relative=True)
    assert assign(relative_reading, rules, AS_OF).tiers == frozenset({1})
    assert assign(make_record(), rules, AS_OF).tiers == frozenset({0, 1})


def test_excluding_a_negated_condition_of_a_tier_2_all_is_enough() -> None:
    # The excluded condition is itself a "not": "an evaluation" excludes "not
    # an evaluation", so it excludes every conjunction that contains it.
    rules = rule_set(
        rule("T2", {"all": [RELATIVE, {"not": EVALUATION}]}, [2]),
        rule("T0", {"all": [EVENT, {"not": RELATIVE}]}, [0]),
        rule("T1", EVALUATION, [1]),
    )
    assert assign(make_record(subject_is_relative=True), rules, AS_OF).tiers == frozenset({2})
    relative_problem = make_record(archetype=PROBLEM, subject_is_relative=True)
    assert assign(relative_problem, rules, AS_OF).tiers == frozenset({1})
    assert assign(make_record(), rules, AS_OF).tiers == frozenset({0})
    assert assign(make_record(archetype=PROBLEM), rules, AS_OF).tiers == frozenset({0, 1})


@pytest.mark.parametrize("tiers", [[0], [1], [0, 1]], ids=str)
@pytest.mark.parametrize(
    "when",
    [
        {"all": [EVENT, NOT_HEREDITARY]},
        {"all": [NOT_HEREDITARY]},
        NOT_HEREDITARY,
        # One "not" for each Tier 2 condition.
        {"all": [EVENT, {"not": RELATIVE}, {"not": FAMILY}, {"not": VARIANT}]},
        # The two family history patterns written out in the exclusion.
        {"all": [EVENT, {"not": {"any": [RELATIVE, *FAMILY["any"], VARIANT]}}]},
        # More is excluded than the Tier 2 rules match.
        {"all": [EVENT, {"not": {"any": [RELATIVE, FAMILY, VARIANT, {"rm_type": "ACTION"}]}}]},
        # Nested inside further conjunctions.
        {"all": [EVENT, {"all": [{"rm_type": "OBSERVATION"}, {"all": [NOT_HEREDITARY]}]}]},
        # Every branch of an "any" excludes.
        {
            "any": [
                {"all": [EVENT, NOT_HEREDITARY]},
                {"all": [{"rm_type": "ACTION"}, NOT_HEREDITARY]},
            ]
        },
    ],
    ids=json.dumps,
)
def test_a_tier_0_or_1_rule_that_excludes_every_tier_2_rule_is_accepted(
    when: dict[str, Any], tiers: list[int]
) -> None:
    rules = rule_set(*TIER_2_RULES, rule("CLOSED", when, tiers))
    for hereditary in (
        make_record(subject_is_relative=True),
        make_record(archetype=FAMILY_HISTORY),
        make_record(archetype=FAMILY_HISTORY_SPECIALISED),
        make_record(archetype=LAB_RESULT, contained_archetypes=(VARIANT_CLUSTER,)),
    ):
        result = assign(hereditary, rules, AS_OF)
        assert result.tiers == frozenset({2})
        assert "CLOSED" not in result.rules_fired


def test_a_reporting_rule_need_not_exclude_tier_2() -> None:
    # It assigns no tier, so it cannot put a hereditary record anywhere.
    rules = rule_set(*TIER_2_RULES, rule("REPORT", EVENT, [], report=True))
    result = assign(make_record(subject_is_relative=True), rules, AS_OF)
    assert result.tiers == frozenset({2})
    assert result.rules_fired == ("T2-R", "REPORT")


def test_without_a_tier_2_rule_nothing_has_to_be_excluded() -> None:
    rule_set(rule("A", EVENT, [0]), rule("B", EVENT, [1]))


def test_the_exclusion_holds_for_a_tier_2_rule_that_reads_as_of() -> None:
    recent = {"within_days": {"field": "entry_time", "days": "$recent_days"}}
    same_in_days = {"within_days": {"field": "entry_time", "days": 7}}
    rules = rule_set(
        rule("T2", recent, [2]),
        # The setting and the number it stands for are the same condition.
        rule("T0", {"all": [EVENT, {"not": same_in_days}]}, [0]),
        recent_days=7,
    )
    assert assign(make_record(age_days=1), rules, AS_OF).tiers == frozenset({2})
    assert assign(make_record(age_days=8), rules, AS_OF).tiers == frozenset({0})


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
    # Tier 2 is never part of a union with another tier (see the tests of
    # Tier 2 exclusivity below), so the union is shown for tiers 0 and 1.
    rules = rule_set(
        rule("A", TRUE, [0], band="past"),
        rule("B", TRUE, [1]),
        rule("C", FALSE, [0]),
        rule("D", TRUE, [0, 1], band="past"),
    )
    result = assign(make_record(), rules, AS_OF)
    assert result.tiers == frozenset({0, 1})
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
        rule("M-THIRD", TRUE, [0, 1]),
    ]
    forwards = assign(make_record(), rule_set(*documents), AS_OF)
    backwards = assign(make_record(), rule_set(*reversed(documents)), AS_OF)
    assert forwards.rules_fired == ("Z-FIRST", "A-SECOND", "M-THIRD")
    assert backwards.rules_fired == ("M-THIRD", "A-SECOND", "Z-FIRST")
    assert forwards.tiers == backwards.tiers == frozenset({0, 1})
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
        rule(
            "A",
            {"all": [{"within_days": {"field": "entry_time", "days": "$recent_days"}}, TRUE]},
            [0],
        ),
        rule(
            "B", {"not": {"any": [TRUE, {"within_days": {"field": "entry_time", "days": 3}}]}}, [2]
        ),
        # Excludes B: it implies what B negates.
        rule("C", TRUE, [1]),
        recent_days=7,
    )
    assert rules.version == "test"
    assert rules.settings.recent_days == 7
    assert rules.settings.episode_window_days is None
    assert [r.id for r in rules.rules] == ["A", "B", "C"]
    assert all(isinstance(r, Rule) for r in rules.rules)
    first, second, third = rules.rules
    assert (first.tiers, first.band, first.report) == (frozenset({0}), "current", False)
    assert third.tiers == frozenset({1}) and third.band is None
    assert first.description == "Test rule A."
    # Which rules read as_of is known without evaluating anything.
    assert (first.reads_as_of, second.reads_as_of, third.reads_as_of) == (True, True, False)


def test_rule_set_is_immutable_hashable_and_picklable() -> None:
    rules = rule_set(
        rule("A", {"archetype": "openEHR-EHR-*.v2"}, [1]), known=["openEHR-EHR-*.v2"], recent_days=7
    )
    with pytest.raises(FrozenInstanceError):
        rules.version = "other"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        rules.rules[0].tiers = frozenset({2})  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        rules.settings.recent_days = 1  # type: ignore[misc]
    assert isinstance(rules.rules, tuple)
    same = rule_set(
        rule("A", {"archetype": "openEHR-EHR-*.v2"}, [1]), known=["openEHR-EHR-*.v2"], recent_days=7
    )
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
    shipped: RuleSet, all_predicates: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    for rules in (shipped, all_predicates):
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
    shipped: RuleSet, all_predicates: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    for rules in (shipped, all_predicates):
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
    shipped: RuleSet,
    all_predicates: RuleSet,
    record: CanonicalRecord,
    first: datetime,
    second: datetime,
) -> None:
    for rules in (shipped, all_predicates):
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
def test_shipped_rules_never_put_a_tier_2_record_in_another_tier(
    shipped: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    result = assign(record, shipped, as_of)
    if 2 in result.tiers:
        assert result.tiers == frozenset({2})


def _hereditary(record: CanonicalRecord, how: int, archetype: str) -> CanonicalRecord:
    """``record`` made hereditary in one of three ways, everything else kept."""
    data = record.model_dump()
    if how == 0:
        data["provenance"]["archetype_node_id"] = archetype
    elif how == 1:
        data["contained_archetypes"] = (*data["contained_archetypes"], archetype)
    else:
        data["subject_is_relative"] = True
    return CanonicalRecord.model_validate(data)


_VERSIONS = st.from_regex(r"[0-9]{1,2}", fullmatch=True)
_SPECIALISATIONS = st.one_of(
    st.just(""), st.from_regex(r"(-[a-z][a-z0-9_]{0,8}){1,3}", fullmatch=True)
)


@st.composite
def hereditary_records(draw: st.DrawFn) -> CanonicalRecord:
    """Records that a Tier 2 rule of the shipped file must match."""
    how = draw(st.integers(0, 2))
    concept = "EVALUATION.family_history" if how == 0 else "CLUSTER.genomic_variant_result"
    archetype = f"openEHR-EHR-{concept}{draw(_SPECIALISATIONS)}.v{draw(_VERSIONS)}"
    return _hereditary(draw(records()), how, archetype)


@property_test
@settings(deadline=None)
@given(record=hereditary_records(), as_of=aware_datetimes)
def test_a_hereditary_record_is_in_tier_2_only_under_the_shipped_rules(
    shipped: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    # Any version and any specialisation of the family history archetype and
    # of the variant result cluster, or a relative as subject, whatever else
    # the record says.
    result = assign(record, shipped, as_of)
    assert result.tiers == frozenset({2})
    assert result.band is None
    assert all(rule_id.startswith("T2-") for rule_id in result.rules_fired)


@property_test
@settings(deadline=None)
@given(record=records(), as_of=aware_datetimes)
def test_a_record_that_a_tier_2_rule_matches_gets_exactly_tier_2(
    shipped: RuleSet, all_predicates: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    for rules in (shipped, all_predicates):
        result = assign(record, rules, as_of)
        tier_2 = {r.id for r in rules.rules if 2 in r.tiers}
        if tier_2 & set(result.rules_fired):
            assert result.tiers == frozenset({2})


# A rule set built from random conditions. The structural check either
# refuses it or it must keep every record a Tier 2 rule matches out of Tier 0
# and Tier 1; for the conditions built to exclude, it must not refuse.
_LEAVES = st.sampled_from(
    [
        {"subject_is_relative": True},
        {"subject_is_relative": False},
        {"rm_type": "OBSERVATION"},
        {"rm_type": "EVALUATION"},
        {"composition_category": "event"},
        {"archetype": FAMILY_HISTORY},
        {"archetype": "openEHR-EHR-EVALUATION.family_history.v*"},
        {"archetype": "openEHR-EHR-EVALUATION.*"},
        {"contains_archetype": VARIANT_CLUSTER},
        {"contains_archetype": "openEHR-EHR-CLUSTER.genomic_variant_result*"},
        {"has_code": {"terminology": "HGVS"}},
        {"within_days": {"field": "entry_time", "days": 7}},
        {"unknown_archetype": True},
        {"resolved": False},
    ]
)
_CONDITIONS = st.recursive(
    _LEAVES,
    lambda children: st.one_of(
        st.lists(children, min_size=1, max_size=3).map(lambda c: {"all": c}),
        st.lists(children, min_size=1, max_size=3).map(lambda c: {"any": c}),
        children.map(lambda c: {"not": c}),
    ),
    max_leaves=6,
)


@st.composite
def _excluding(draw: st.DrawFn, tier_2: list[dict[str, Any]]) -> dict[str, Any]:
    """A condition that excludes every one of ``tier_2`` in a written form."""
    extra = draw(st.lists(_CONDITIONS, max_size=2))
    exclusion = {"not": {"any": [*draw(st.permutations(tier_2)), *extra]}}
    own = draw(_CONDITIONS)
    shape = draw(st.integers(0, 2))
    if shape == 0:
        return {"all": [own, exclusion]}
    if shape == 1:
        return {"all": [own, {"all": [draw(_CONDITIONS), exclusion]}]}
    return {"any": [{"all": [own, exclusion]}, {"all": [exclusion, draw(_CONDITIONS)]}]}


@property_test
@settings(deadline=None, max_examples=300)
@given(data=st.data(), as_of=aware_datetimes)
def test_a_rule_set_the_structural_check_accepts_keeps_tier_2_apart(
    data: st.DataObject, as_of: datetime
) -> None:
    tier_2 = data.draw(st.lists(_CONDITIONS, min_size=1, max_size=3), label="tier 2")
    built = data.draw(st.booleans(), label="built to exclude")
    when = data.draw(_excluding(tier_2) if built else _CONDITIONS, label="tier 0 or 1")
    document = {
        "version": "generated",
        "known_archetypes": ["*"],
        "rules": [
            *(rule(f"T2-{index}", condition, [2]) for index, condition in enumerate(tier_2)),
            rule("OTHER", when, data.draw(st.sampled_from([[0], [1], [0, 1]]), label="tiers")),
        ],
    }
    try:
        rules = RuleSet.from_document(document)
    except RuleDocumentError:
        assert not built, "a condition written to exclude every Tier 2 rule was refused"
        return
    for record in data.draw(st.lists(records(), min_size=1, max_size=5), label="records"):
        result = assign(record, rules, as_of)
        if any(rule_id.startswith("T2-") for rule_id in result.rules_fired):
            assert result.tiers == frozenset({2})


# What the structural check rests on, tested against the meaning of the
# conditions: whenever ``_implies(a, b)`` says yes, every record of an
# enumerated domain that a matches is matched by b; whenever ``_excludes(a, b)``
# says yes, no record of the domain matches both. The archetype IDs are made up
# on purpose (see tier_factory) to sit on the edges of the patterns: another
# version, two digits, a specialisation, one level deeper, a concept that only
# begins the same way, and IDs with a literal "*".
_FH = "openEHR-EHR-EVALUATION.family_history"
_GV = "openEHR-EHR-CLUSTER.genomic_variant_result"
_DOMAIN_ARCHETYPES = (
    f"{_FH}.v1",
    f"{_FH}.v2",
    f"{_FH}.v12",
    f"{_FH}-x.v1",
    f"{_FH}-x-y.v0",
    f"{_FH}x.v1",
    f"{_FH}.v*",
    f"{_FH}-*.v*",
    "*",
    BLOOD_PRESSURE,
    PROBLEM,
    MEDICATION_ACTION,
)
_DOMAIN_CONTAINED = ((), (f"{_GV}.v1",), (f"{_GV}-x.v1", SPECIMEN_CLUSTER), (f"{_GV}x.v1",))
_PATTERNS = (
    f"{_FH}.v*",
    f"{_FH}-*.v*",
    f"{_FH}.v1",
    f"{_FH}.v2",
    f"{_FH}*",
    f"{_FH}-*",
    f"{_FH}.v*1",
    "*",
    "*.v1",
    "openEHR-EHR-EVALUATION.*",
    BLOOD_PRESSURE,
)
_CONTAINED_PATTERNS = (f"{_GV}.v*", f"{_GV}-*.v*", f"{_GV}.v1", f"{_GV}*", "*")
_SEMANTIC_LEAVES = st.one_of(
    st.sampled_from(_PATTERNS).map(lambda pattern: {"archetype": pattern}),
    st.sampled_from(_CONTAINED_PATTERNS).map(lambda pattern: {"contains_archetype": pattern}),
    st.sampled_from(["OBSERVATION", "EVALUATION", "ACTION"]).map(lambda t: {"rm_type": t}),
    st.sampled_from(["event", "persistent"]).map(lambda c: {"composition_category": c}),
    st.booleans().map(lambda value: {"subject_is_relative": value}),
    st.booleans().map(lambda value: {"unknown_archetype": value}),
    st.booleans().map(lambda value: {"resolved": value}),
    st.sampled_from([7, 30, "$recent_days"]).map(
        lambda days: {"within_days": {"field": "entry_time", "days": days}}
    ),
)


def _combined(leaves: st.SearchStrategy[dict[str, Any]]) -> st.SearchStrategy[dict[str, Any]]:
    return st.recursive(
        leaves,
        lambda children: st.one_of(
            st.lists(children, min_size=1, max_size=3).map(lambda c: {"all": c}),
            st.lists(children, min_size=1, max_size=3).map(lambda c: {"any": c}),
            children.map(lambda c: {"not": c}),
        ),
        max_leaves=6,
    )


@st.composite
def _condition_pairs(draw: st.DrawFn) -> tuple[dict[str, Any], dict[str, Any]]:
    """Two conditions built from shared parts, so that one often implies or excludes the other."""
    parts = draw(st.lists(_combined(_SEMANTIC_LEAVES), min_size=1, max_size=3))
    pool = st.one_of(st.sampled_from(parts), _SEMANTIC_LEAVES)
    return draw(_combined(pool)), draw(_combined(pool))


_SEMANTIC_RULES = rule_set(
    rule("R", {"resolved": True}, [1]),
    known=[BLOOD_PRESSURE, PROBLEM, f"{_FH}.v*"],
    recent_days=7,
)
_SEMANTIC_DOMAIN = tuple(
    make_record(
        archetype=archetype,
        contained_archetypes=contained,
        subject_is_relative=relative,
        composition_category=category,
        qualifiers={"resolution_date": "2026-01-01"} if resolved else {},
        **({"entry_time": None} if age is None else {"age_days": age}),
    )
    for archetype in _DOMAIN_ARCHETYPES
    for contained in _DOMAIN_CONTAINED
    for relative in (False, True)
    for category in ("event", "persistent")
    for resolved in (False, True)
    for age in (1, 10, None)
)


def _compiled(condition: dict[str, Any]) -> engine_module.Condition:
    return engine_module._compile(condition, _SEMANTIC_RULES.settings)


def _matches(condition: engine_module.Condition, record: CanonicalRecord) -> bool:
    return engine_module._holds(condition, record, _SEMANTIC_RULES, AS_OF)


_FH_ANY = {"any": [{"archetype": f"{_FH}.v*"}, {"archetype": f"{_FH}-*.v*"}]}


@property_test
@settings(deadline=None, max_examples=400)
@given(pair=_condition_pairs())
# Each example is a pair the check must not get wrong.
@example(pair=({"archetype": f"{_FH}.v*"}, {"archetype": f"{_FH}.v2"}))
@example(pair=({"not": OBSERVATION}, {"not": {"any": [OBSERVATION, EVALUATION]}}))
@example(pair=({"not": {"archetype": f"{_FH}.v*"}}, _FH_ANY))
@example(pair=({"not": {"not": {"any": [EVALUATION, OBSERVATION]}}}, {"not": OBSERVATION}))
def test_implies_and_excludes_are_true_of_every_record_in_the_domain(
    pair: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    a, b = (_compiled(condition) for condition in pair)
    implies, excludes = engine_module._implies(a, b), engine_module._excludes(a, b)
    for record in _SEMANTIC_DOMAIN:
        if implies and _matches(a, record):
            assert _matches(b, record), f"{pair[0]} does not imply {pair[1]} for {record}"
        if excludes:
            assert not (_matches(a, record) and _matches(b, record)), (
                f"{pair[0]} does not exclude {pair[1]} for {record}"
            )


@property_test
@settings(deadline=None)
@given(record=records(), as_of=aware_datetimes)
def test_shipped_rules_assign_or_report_every_record(
    shipped: RuleSet, record: CanonicalRecord, as_of: datetime
) -> None:
    # Invariant I5 at the level of the rule file: a record leaves with a tier
    # or with the reporting rule that says why it has none.
    result = assign(record, shipped, as_of)
    assert result.rules_fired
    if not result.tiers:
        reporting = {r.id for r in shipped.rules if r.report}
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
