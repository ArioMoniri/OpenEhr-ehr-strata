"""The v0.1 rule file, rule by rule (issue 17, SPEC section 6).

Criterion 1: each rule in ``rules/tier_model.yaml`` has at least one test in
which it fires and one in which it does not.
Criterion 2: membership is a set; Acute-on-chronic is in tiers {0, 1}.
Criterion 3: an unknown archetype is Tier 0 if recent, otherwise unassigned,
and never dropped.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from tier_factory import (
    ACTIVE,
    ACUTE,
    ACUTE_ON_CHRONIC,
    ADVERSE_REACTION,
    AS_OF,
    BLOOD_PRESSURE,
    CHRONIC,
    CONTAINS_VARIANT,
    FAMILY_HISTORY,
    INACTIVE,
    LAB_RESULT,
    MEDICATION_ORDER,
    NEW,
    ONGOING,
    PROBLEM,
    UNKNOWN,
    make_record,
)

from ehr_strata.contracts import CanonicalRecord, TierAssignment
from ehr_strata.tiers import RuleSet, assign, load_rules


@pytest.fixture(scope="module")
def rules() -> RuleSet:
    return load_rules()


Case = Callable[[], CanonicalRecord]


def case(**changes: object) -> Case:
    return lambda: make_record(**changes)


# For every rule id: records for which the rule fires, and records for which
# it does not. The default record is a blood pressure reading taken one day
# before AS_OF in an event composition. The file has recent_days 30 and
# episode_window_days 14.
FIRES: dict[str, list[Case]] = {
    "T0-EVENT-IN-EPISODE": [
        case(),
        case(age_days=14),
        # Recorded in a current encounter although the onset is long ago.
        case(archetype=PROBLEM, entry_time=AS_OF.replace(year=2019), age_days=2),
        # Entry time is in the window although the composition started earlier.
        case(composition_start=AS_OF.replace(year=2026, month=10), age_days=3),
        case(entry_time=None),
    ],
    "T0-ACTIVE-PROBLEM": [
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE}),
        # Active is not a matter of age: an old active problem is still current.
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE}, age_days=900),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE}, composition_category="episodic"),
    ],
    "T0-RECENT-OBSERVATION-OR-INSTRUCTION": [
        case(age_days=30),
        case(archetype=MEDICATION_ORDER, composition_category="persistent", age_days=20),
        case(archetype=LAB_RESULT, composition_start=None),
    ],
    "T0-PAST-EVENT": [
        case(age_days=15),
        case(age_days=2000),
        case(entry_time=None, composition_start=None),
        # A resolved problem in a current encounter is past episodic data.
        case(archetype=PROBLEM, qualifiers={"resolution_date": "2026-11-30T09:00:00Z"}),
        case(archetype=PROBLEM, qualifiers={"active": INACTIVE}),
    ],
    "T0-T1-ACUTE-ON-CHRONIC": [
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE_ON_CHRONIC}),
        case(
            archetype=PROBLEM,
            qualifiers={"course_label": ACUTE_ON_CHRONIC, "active": ACTIVE},
            composition_category="persistent",
            age_days=400,
        ),
    ],
    "T1-PERSISTENT": [
        case(archetype=PROBLEM, composition_category="persistent"),
        case(archetype=ADVERSE_REACTION, composition_category="persistent", age_days=3000),
    ],
    "T1-CHRONIC-OR-ONGOING-PROBLEM": [
        case(archetype=PROBLEM, qualifiers={"course_label": CHRONIC}),
        case(archetype=PROBLEM, qualifiers={"episodicity": ONGOING}),
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE_ON_CHRONIC}),
        # The chronic disease stays chronic after the flare has resolved.
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE_ON_CHRONIC, "active": INACTIVE}),
    ],
    "T1-LONG-TERM-MEDICATION": [
        case(archetype=MEDICATION_ORDER, composition_category="persistent"),
        case(archetype=MEDICATION_ORDER, composition_category="persistent", age_days=700),
    ],
    "T2-FAMILY-HISTORY": [
        case(archetype=FAMILY_HISTORY),
        # Any version: a family history entry must not fall through to the
        # unknown-archetype rule, and so into Tier 0, because of its version.
        case(archetype="openEHR-EHR-EVALUATION.family_history.v1"),
        case(archetype="openEHR-EHR-EVALUATION.family_history.v3", age_days=900),
        case(archetype=FAMILY_HISTORY, composition_category="persistent", age_days=5000),
    ],
    "T2-GENOMIC-VARIANT": [
        case(archetype=LAB_RESULT, qualifiers={CONTAINS_VARIANT: "true"}),
        case(archetype=LAB_RESULT, qualifiers={CONTAINS_VARIANT: "true"}, age_days=4000),
    ],
    "T2-RELATIVE-SUBJECT": [
        case(subject_is_relative=True),
        # Protected whatever the archetype is.
        case(archetype=UNKNOWN, subject_is_relative=True, age_days=999),
        case(archetype=FAMILY_HISTORY, subject_is_relative=True),
    ],
    "EPISODIC-COMPOSITION-NO-RULE": [
        case(composition_category="episodic", age_days=400),
        case(archetype=PROBLEM, composition_category="episodic"),
    ],
    "UNKNOWN-ARCHETYPE-RECENT": [
        case(archetype=UNKNOWN),
        case(archetype=UNKNOWN, age_days=30, composition_category="persistent"),
        case(archetype="openEHR-EHR-ADMIN_ENTRY.something_else.v0", age_days=0),
    ],
    "UNKNOWN-ARCHETYPE-OLD": [
        case(archetype=UNKNOWN, age_days=31),
        case(archetype=UNKNOWN, entry_time=None),
        case(archetype=UNKNOWN, age_days=31, composition_category="persistent"),
    ],
}

DOES_NOT_FIRE: dict[str, list[Case]] = {
    "T0-EVENT-IN-EPISODE": [
        case(age_days=15),
        case(subject_is_relative=True),
        case(archetype=FAMILY_HISTORY),
        case(archetype=LAB_RESULT, qualifiers={CONTAINS_VARIANT: "true"}),
        case(composition_category="persistent"),
        case(composition_category="episodic"),
        case(archetype=UNKNOWN),
        case(archetype=PROBLEM, qualifiers={"resolution_date": "2026-11-30T09:00:00Z"}),
        case(archetype=PROBLEM, qualifiers={"active": INACTIVE}),
        case(entry_time=None, composition_start=None),
    ],
    "T0-ACTIVE-PROBLEM": [
        case(archetype=PROBLEM),
        case(archetype=PROBLEM, qualifiers={"active": INACTIVE}),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE}, composition_category="persistent"),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE, "resolution_date": "2026-11-01"}),
        case(archetype=LAB_RESULT, qualifiers={"active": ACTIVE}),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE}, subject_is_relative=True),
    ],
    "T0-RECENT-OBSERVATION-OR-INSTRUCTION": [
        case(age_days=31),
        case(subject_is_relative=True),
        case(archetype=LAB_RESULT, qualifiers={CONTAINS_VARIANT: "true"}),
        case(archetype=PROBLEM),
        case(entry_time=None),
    ],
    "T0-PAST-EVENT": [
        case(),
        case(age_days=2000, subject_is_relative=True),
        case(archetype=FAMILY_HISTORY, age_days=2000),
        case(age_days=14),
        case(age_days=2000, composition_category="persistent"),
        case(archetype=UNKNOWN, age_days=2000),
    ],
    "T0-T1-ACUTE-ON-CHRONIC": [
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE}),
        case(archetype=PROBLEM, qualifiers={"course_label": CHRONIC}),
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE_ON_CHRONIC, "active": INACTIVE}),
        case(
            archetype=PROBLEM,
            qualifiers={"course_label": ACUTE_ON_CHRONIC, "resolution_date": "2026-11-01"},
        ),
        case(archetype=LAB_RESULT, qualifiers={"course_label": ACUTE_ON_CHRONIC}),
    ],
    "T1-PERSISTENT": [
        case(),
        case(archetype=FAMILY_HISTORY, composition_category="persistent"),
        case(archetype=PROBLEM, composition_category="persistent", subject_is_relative=True),
        case(composition_category="episodic"),
        case(archetype=UNKNOWN, composition_category="persistent"),
    ],
    "T1-CHRONIC-OR-ONGOING-PROBLEM": [
        case(archetype=PROBLEM),
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE, "episodicity": NEW}),
        case(archetype=LAB_RESULT, qualifiers={"course_label": CHRONIC}),
        case(archetype=PROBLEM, qualifiers={"course_label": CHRONIC}, subject_is_relative=True),
    ],
    "T1-LONG-TERM-MEDICATION": [
        case(archetype=MEDICATION_ORDER),
        case(archetype=PROBLEM, composition_category="persistent"),
        case(
            archetype=MEDICATION_ORDER, composition_category="persistent", subject_is_relative=True
        ),
    ],
    "T2-FAMILY-HISTORY": [
        case(),
        case(archetype="openEHR-EHR-EVALUATION.family_history_summary.v2"),
        case(archetype="openEHR-EHR-OBSERVATION.family_history.v2"),
    ],
    "T2-GENOMIC-VARIANT": [
        case(archetype=LAB_RESULT),
        case(archetype=LAB_RESULT, qualifiers={CONTAINS_VARIANT: "false"}),
    ],
    "T2-RELATIVE-SUBJECT": [case()],
    "EPISODIC-COMPOSITION-NO-RULE": [
        case(),
        case(composition_category="persistent"),
        case(archetype=UNKNOWN, composition_category="episodic"),
        case(composition_category="episodic", subject_is_relative=True),
    ],
    "UNKNOWN-ARCHETYPE-RECENT": [
        case(),
        case(archetype=UNKNOWN, subject_is_relative=True),
        case(archetype=UNKNOWN, age_days=31),
        case(archetype=UNKNOWN, entry_time=None),
    ],
    "UNKNOWN-ARCHETYPE-OLD": [
        case(age_days=31),
        case(archetype=UNKNOWN, age_days=31, subject_is_relative=True),
        case(archetype=UNKNOWN, age_days=30),
    ],
}


def _cases(table: dict[str, list[Case]]) -> list[object]:
    return [
        pytest.param(rule_id, build, id=f"{rule_id}-{index}")
        for rule_id, builders in table.items()
        for index, build in enumerate(builders)
    ]


@pytest.mark.parametrize(("rule_id", "build"), _cases(FIRES))
def test_rule_fires(rules: RuleSet, rule_id: str, build: Case) -> None:
    assert rule_id in assign(build(), rules, AS_OF).rules_fired


@pytest.mark.parametrize(("rule_id", "build"), _cases(DOES_NOT_FIRE))
def test_rule_does_not_fire(rules: RuleSet, rule_id: str, build: Case) -> None:
    assert rule_id not in assign(build(), rules, AS_OF).rules_fired


def test_every_rule_in_the_file_has_both_kinds_of_case(rules: RuleSet) -> None:
    in_file = {rule.id for rule in rules.rules}
    assert in_file, "the rule file has no rules"
    assert in_file - FIRES.keys() == set(), "rules without a case in which they fire"
    assert in_file - DOES_NOT_FIRE.keys() == set(), "rules without a case in which they do not"
    assert FIRES.keys() - in_file == set(), "cases for rules that are not in the file"
    assert DOES_NOT_FIRE.keys() - in_file == set(), "cases for rules that are not in the file"
    assert all(FIRES[rule_id] and DOES_NOT_FIRE[rule_id] for rule_id in in_file)


def test_rule_file_is_version_0_1_with_both_windows(rules: RuleSet) -> None:
    assert rules.version == "0.1"
    assert rules.settings.recent_days == 30
    assert rules.settings.episode_window_days == 14
    assert all(rule.description for rule in rules.rules)


# --- Whole assignments ------------------------------------------------------


def _assign(rules: RuleSet, **changes: object) -> TierAssignment:
    return assign(make_record(**changes), rules, AS_OF)


def test_acute_on_chronic_is_in_tiers_0_and_1(rules: RuleSet) -> None:
    result = _assign(
        rules, archetype=PROBLEM, qualifiers={"course_label": ACUTE_ON_CHRONIC, "active": ACTIVE}
    )
    assert result.tiers == frozenset({0, 1})
    assert result.band == "current"


def test_acute_on_chronic_on_the_problem_list_is_still_in_both(rules: RuleSet) -> None:
    result = _assign(
        rules,
        archetype=PROBLEM,
        qualifiers={"course_label": ACUTE_ON_CHRONIC},
        composition_category="persistent",
        age_days=200,
    )
    assert result.tiers == frozenset({0, 1})
    assert result.band == "current"


def test_recent_unknown_archetype_is_tier_0(rules: RuleSet) -> None:
    result = _assign(rules, archetype=UNKNOWN, age_days=3)
    assert result.tiers == frozenset({0})
    assert result.band == "current"
    assert "UNKNOWN-ARCHETYPE-RECENT" in result.rules_fired


@pytest.mark.parametrize("category", ["event", "persistent", "episodic"])
def test_old_unknown_archetype_is_unassigned_and_still_returned(
    rules: RuleSet, category: str
) -> None:
    record = make_record(archetype=UNKNOWN, age_days=400, composition_category=category)
    result = assign(record, rules, AS_OF)
    assert result.record_id == record.record_id
    assert result.tiers == frozenset()
    assert result.band is None
    assert result.rules_fired == ("UNKNOWN-ARCHETYPE-OLD",)
    reporting = {rule.id for rule in rules.rules if rule.report}
    assert set(result.rules_fired) <= reporting


def test_old_entry_in_an_episodic_composition_is_unassigned_and_reported(rules: RuleSet) -> None:
    result = _assign(rules, archetype=PROBLEM, composition_category="episodic", age_days=400)
    assert result.tiers == frozenset()
    assert result.rules_fired == ("EPISODIC-COMPOSITION-NO-RULE",)


def test_resolved_problem_in_an_event_composition_is_tier_0_past(rules: RuleSet) -> None:
    result = _assign(
        rules, archetype=PROBLEM, qualifiers={"resolution_date": "2026-11-29T10:00:00Z"}
    )
    assert result.tiers == frozenset({0})
    assert result.band == "past"
    assert result.rules_fired == ("T0-PAST-EVENT",)


def test_old_laboratory_result_is_tier_0_past(rules: RuleSet) -> None:
    result = _assign(rules, archetype=LAB_RESULT, age_days=5 * 365)
    assert result.tiers == frozenset({0})
    assert result.band == "past"


def test_recent_event_entry_is_tier_0_current(rules: RuleSet) -> None:
    result = _assign(rules)
    assert result.tiers == frozenset({0})
    assert result.band == "current"
    assert result.rules_fired == ("T0-EVENT-IN-EPISODE", "T0-RECENT-OBSERVATION-OR-INSTRUCTION")


def test_problem_list_entry_is_tier_1_only(rules: RuleSet) -> None:
    result = _assign(
        rules,
        archetype=PROBLEM,
        composition_category="persistent",
        qualifiers={"course_label": CHRONIC},
        age_days=800,
    )
    assert result.tiers == frozenset({1})
    assert result.band is None


def test_recent_long_term_medication_order_is_in_0_and_1(rules: RuleSet) -> None:
    result = _assign(
        rules, archetype=MEDICATION_ORDER, composition_category="persistent", age_days=5
    )
    assert result.tiers == frozenset({0, 1})
    assert "T1-LONG-TERM-MEDICATION" in result.rules_fired


# Hereditary entries are in Tier 2 and nowhere else: Tier 2 has its own index
# and its own access scope (invariant I4), which a copy in Tier 0 or Tier 1
# would defeat. ADR-0016 records the decision.


@pytest.mark.parametrize(
    "changes",
    [
        {"archetype": FAMILY_HISTORY},
        {"archetype": FAMILY_HISTORY, "composition_category": "persistent", "age_days": 900},
        {"archetype": "openEHR-EHR-EVALUATION.family_history.v1"},
        {"archetype": "openEHR-EHR-EVALUATION.family_history.v3", "age_days": 900},
        {
            "archetype": "openEHR-EHR-EVALUATION.family_history.v0",
            "composition_category": "persistent",
        },
        {"archetype": LAB_RESULT, "qualifiers": {CONTAINS_VARIANT: "true"}},
        {"archetype": LAB_RESULT, "qualifiers": {CONTAINS_VARIANT: "true"}, "age_days": 4000},
        {"subject_is_relative": True},
        {
            "archetype": PROBLEM,
            "subject_is_relative": True,
            "qualifiers": {"course_label": ACUTE_ON_CHRONIC, "active": ACTIVE},
        },
        {"archetype": PROBLEM, "subject_is_relative": True, "composition_category": "persistent"},
        {"archetype": UNKNOWN, "subject_is_relative": True},
        {"archetype": UNKNOWN, "subject_is_relative": True, "age_days": 500},
    ],
)
def test_hereditary_entries_are_in_tier_2_only(rules: RuleSet, changes: dict[str, object]) -> None:
    result = _assign(rules, **changes)
    assert result.tiers == frozenset({2})
    assert result.band is None
    assert all(rule_id.startswith("T2-") for rule_id in result.rules_fired)


def test_every_archetype_the_rules_name_is_listed_in_the_spec_or_adr_0005(
    rules: RuleSet, repo_root: Path
) -> None:
    # Guards against a typo or an invented id: every archetype pattern in the
    # rule file must be an archetype the project documents as verified against
    # the CKM mirror. The documents write ids without the "openEHR-EHR-" prefix.
    documented = (repo_root / "docs" / "SPEC.md").read_text(encoding="utf-8") + (
        repo_root / "docs" / "adr" / "0005-templates.md"
    ).read_text(encoding="utf-8")
    assert rules.known_archetypes, "the rule file names no archetype"
    for pattern in rules.known_archetypes:
        assert pattern.startswith("openEHR-EHR-"), pattern
        rm_type, concept, version = pattern.removeprefix("openEHR-EHR-").split(".")
        assert "*" not in rm_type + concept, f"{pattern}: only the version may be a wildcard"
        # "v*" is any version of a documented archetype.
        version = version.removesuffix("*")
        assert f"{rm_type}.{concept}.{version}" in documented or (
            # ADR-0005 lists the vital signs by concept and version only.
            rm_type == "OBSERVATION" and f"`{concept}.{version}`" in documented
        ), f"{pattern} is not in SPEC section 6 or ADR-0005"
    assert BLOOD_PRESSURE in rules.known_archetypes
