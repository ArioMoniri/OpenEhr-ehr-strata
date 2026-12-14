"""The shipped rule file, rule by rule (issues 17 and 69, SPEC section 6).

Criterion 1: each rule in ``rules/tier_model.yaml`` has at least one test in
which it fires and one in which it does not.
Criterion 2: membership is a set; Acute-on-chronic is in tiers {0, 1}.
Criterion 3: an unknown archetype is Tier 0 if recent, otherwise unassigned,
and never dropped.
Issue 111: no Tier 1 rule reads the composition category, because the CKM
composition archetypes the project uses fix it to event (ADR-0005); Tier 1
comes from entry archetypes and qualifiers.
Issue 69: a hereditary entry is in Tier 2 only, whatever the version or
specialisation of its archetype and wherever the variant result sits in it;
the rule file has one list of known archetypes.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from tier_factory import (
    ACTIVE,
    ACUTE,
    ACUTE_ON_CHRONIC,
    ADVERSE_REACTION,
    ADVERSE_REACTION_V1,
    ANALYTE_CLUSTER,
    AS_OF,
    BLOOD_PRESSURE,
    CHRONIC,
    FAMILY_HISTORY,
    FAMILY_HISTORY_OTHER_VERSIONS,
    FAMILY_HISTORY_SPECIALISED,
    INACTIVE,
    INDEFINITE,
    INDEFINITE_NOT_TO_BE_DISCONTINUED,
    LAB_RESULT,
    MEDICATION_ACTION,
    MEDICATION_ORDER,
    MEDICATION_SUMMARY,
    NEW,
    OLD_CONTAINS_QUALIFIER,
    ONGOING,
    PROBLEM,
    QUALIFIER_CLUSTER,
    SPECIMEN_CLUSTER,
    UNKNOWN,
    VARIANT_CLUSTER,
    VARIANT_CLUSTER_OTHER_VERSION,
    VARIANT_CLUSTER_SPECIALISED,
    make_record,
)

from ehr_strata.contracts import CanonicalRecord, RuleDocumentError, TierAssignment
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
        # Issue 111: the composition category no longer matters.
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE}, composition_category="persistent"),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE, "course_label": ACUTE}),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE, "episodicity": NEW}),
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
    "T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY": [
        case(archetype=ADVERSE_REACTION),
        case(archetype=ADVERSE_REACTION, age_days=3000),
        case(archetype=ADVERSE_REACTION, composition_category="persistent", age_days=3000),
        case(archetype=ADVERSE_REACTION_V1),
        case(archetype=ADVERSE_REACTION_V1, age_days=3000),
        case(archetype=MEDICATION_SUMMARY, age_days=400),
        case(archetype=MEDICATION_SUMMARY, composition_category="episodic"),
    ],
    "T1-CHRONIC-OR-ONGOING-PROBLEM": [
        case(archetype=PROBLEM, qualifiers={"course_label": CHRONIC}),
        case(archetype=PROBLEM, qualifiers={"episodicity": ONGOING}),
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE_ON_CHRONIC}),
        # The chronic disease stays chronic after the flare has resolved.
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE_ON_CHRONIC, "active": INACTIVE}),
    ],
    "T1-LONG-TERM-MEDICATION": [
        case(archetype=MEDICATION_ORDER, qualifiers={"direction_duration": INDEFINITE}),
        case(
            archetype=MEDICATION_ORDER,
            qualifiers={"direction_duration": INDEFINITE_NOT_TO_BE_DISCONTINUED},
            age_days=700,
        ),
        case(
            archetype=MEDICATION_ORDER,
            qualifiers={"direction_duration": INDEFINITE},
            composition_category="persistent",
        ),
    ],
    "T2-FAMILY-HISTORY": [
        case(archetype=FAMILY_HISTORY),
        # Any version: a family history entry must not fall through to the
        # unknown-archetype rule, and so into Tier 0, because of its version.
        case(archetype="openEHR-EHR-EVALUATION.family_history.v1"),
        case(archetype="openEHR-EHR-EVALUATION.family_history.v3", age_days=900),
        case(archetype=FAMILY_HISTORY, composition_category="persistent", age_days=5000),
        # Any specialisation.
        case(archetype=FAMILY_HISTORY_SPECIALISED),
    ],
    "T2-GENOMIC-VARIANT": [
        case(archetype=LAB_RESULT, contained_archetypes=(VARIANT_CLUSTER,)),
        case(archetype=LAB_RESULT, contained_archetypes=(VARIANT_CLUSTER,), age_days=4000),
        # Among other clusters, in another version, or specialised.
        case(
            archetype=LAB_RESULT,
            contained_archetypes=(ANALYTE_CLUSTER, SPECIMEN_CLUSTER, VARIANT_CLUSTER),
        ),
        case(archetype=LAB_RESULT, contained_archetypes=(VARIANT_CLUSTER_OTHER_VERSION,)),
        case(archetype=LAB_RESULT, contained_archetypes=(VARIANT_CLUSTER_SPECIALISED,)),
        # Inside an entry of any archetype.
        case(archetype=UNKNOWN, contained_archetypes=(VARIANT_CLUSTER,), age_days=900),
    ],
    "T2-RELATIVE-SUBJECT": [
        case(subject_is_relative=True),
        # Protected whatever the archetype is.
        case(archetype=UNKNOWN, subject_is_relative=True, age_days=999),
        case(archetype=FAMILY_HISTORY, subject_is_relative=True),
    ],
    "PERSISTENT-COMPOSITION-NO-RULE": [
        case(composition_category="persistent", age_days=400),
        case(archetype=PROBLEM, composition_category="persistent"),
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
        case(archetype=LAB_RESULT, contained_archetypes=(VARIANT_CLUSTER,)),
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
        # Issue 111: a chronic or ongoing active problem is Tier 1, not Tier 0.
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE, "course_label": CHRONIC}),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE, "episodicity": ONGOING}),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE, "resolution_date": "2026-11-01"}),
        case(archetype=LAB_RESULT, qualifiers={"active": ACTIVE}),
        case(archetype=PROBLEM, qualifiers={"active": ACTIVE}, subject_is_relative=True),
    ],
    "T0-RECENT-OBSERVATION-OR-INSTRUCTION": [
        case(age_days=31),
        # An action is neither an observation nor an instruction.
        case(archetype=MEDICATION_ACTION),
        case(subject_is_relative=True),
        case(archetype=LAB_RESULT, contained_archetypes=(VARIANT_CLUSTER,)),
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
    "T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY": [
        case(),
        case(archetype=PROBLEM, composition_category="persistent"),
        case(archetype=MEDICATION_ORDER, composition_category="persistent"),
        case(archetype=ADVERSE_REACTION, subject_is_relative=True),
        case(archetype=MEDICATION_SUMMARY, contained_archetypes=(VARIANT_CLUSTER,)),
    ],
    "T1-CHRONIC-OR-ONGOING-PROBLEM": [
        case(archetype=PROBLEM),
        case(archetype=PROBLEM, qualifiers={"course_label": ACUTE, "episodicity": NEW}),
        case(archetype=LAB_RESULT, qualifiers={"course_label": CHRONIC}),
        case(archetype=PROBLEM, qualifiers={"course_label": CHRONIC}, subject_is_relative=True),
    ],
    "T1-LONG-TERM-MEDICATION": [
        case(archetype=MEDICATION_ORDER),
        # Issue 111: a persistent composition alone no longer makes an order long-term.
        case(archetype=MEDICATION_ORDER, composition_category="persistent", age_days=700),
        case(archetype=MEDICATION_ORDER, qualifiers={"direction_duration": "at0066"}),
        case(archetype=MEDICATION_ACTION, qualifiers={"direction_duration": INDEFINITE}),
        case(
            archetype=MEDICATION_ORDER,
            qualifiers={"direction_duration": INDEFINITE},
            subject_is_relative=True,
        ),
    ],
    "T2-FAMILY-HISTORY": [
        case(),
        case(archetype="openEHR-EHR-EVALUATION.family_history_summary.v2"),
        case(archetype="openEHR-EHR-OBSERVATION.family_history.v2"),
    ],
    "T2-GENOMIC-VARIANT": [
        case(archetype=LAB_RESULT),
        case(archetype=LAB_RESULT, contained_archetypes=(ANALYTE_CLUSTER, SPECIMEN_CLUSTER)),
        # The qualifier convention of rule file 0.1 has no meaning any more.
        case(archetype=LAB_RESULT, qualifiers={OLD_CONTAINS_QUALIFIER: "true"}),
        # The entry's own archetype is not contained in it.
        case(archetype="openEHR-EHR-CLUSTER.genomic_variant_result.v1"),
    ],
    "T2-RELATIVE-SUBJECT": [case()],
    "PERSISTENT-COMPOSITION-NO-RULE": [
        case(),
        case(composition_category="episodic"),
        case(archetype=UNKNOWN, composition_category="persistent"),
        case(composition_category="persistent", subject_is_relative=True),
    ],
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


def test_rule_file_is_version_0_4_with_both_windows(rules: RuleSet) -> None:
    assert rules.version == "0.4"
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
    # In an event composition, as every CKM medication list is (ADR-0005).
    result = _assign(
        rules,
        archetype=MEDICATION_ORDER,
        qualifiers={"direction_duration": INDEFINITE},
        age_days=5,
    )
    assert result.tiers == frozenset({0, 1})
    assert result.band == "current"
    assert "T1-LONG-TERM-MEDICATION" in result.rules_fired


def test_old_long_term_medication_order_in_an_event_composition_is_in_0_past_and_1(
    rules: RuleSet,
) -> None:
    result = _assign(
        rules,
        archetype=MEDICATION_ORDER,
        qualifiers={"direction_duration": INDEFINITE_NOT_TO_BE_DISCONTINUED},
        age_days=700,
    )
    assert result.tiers == frozenset({0, 1})
    assert result.band == "past"


def test_chronic_problem_on_an_event_problem_list_is_in_tier_1(rules: RuleSet) -> None:
    # COMPOSITION.problem_list.v2 fixes the category to event (ADR-0005). An
    # old active chronic problem on it is Tier 1, and Tier 0 only as past data.
    result = _assign(
        rules,
        archetype=PROBLEM,
        qualifiers={"course_label": CHRONIC, "active": ACTIVE},
        age_days=800,
    )
    assert result.tiers == frozenset({0, 1})
    assert result.band == "past"
    assert "T0-ACTIVE-PROBLEM" not in result.rules_fired
    assert "T1-CHRONIC-OR-ONGOING-PROBLEM" in result.rules_fired


def _mentions(node: Any, key: str) -> bool:
    if isinstance(node, list):
        return any(_mentions(item, key) for item in node)
    if isinstance(node, dict):
        return any(k == key or _mentions(v, key) for k, v in node.items())
    return False


def test_no_tier_1_rule_reads_the_composition_category(repo_root: Path) -> None:
    # Issue 111: CKM composition archetypes fix the category to event, so a
    # Tier 1 rule that needs persistent would never fire on conformant data.
    document = yaml.safe_load((repo_root / "rules" / "tier_model.yaml").read_text("utf-8"))
    for rule in document["rules"]:
        if 1 in rule["assign"]:
            assert not _mentions(rule["when"], "composition_category"), rule["id"]


@pytest.mark.parametrize("age_days", [1, 400])
def test_tier_1_membership_does_not_depend_on_the_composition_category(
    rules: RuleSet, age_days: int
) -> None:
    signals: list[dict[str, object]] = [
        {"archetype": archetype} for archetype in KNOWN_ENTRY_ARCHETYPES
    ] + [
        {"archetype": PROBLEM, "qualifiers": {"course_label": CHRONIC}},
        {"archetype": PROBLEM, "qualifiers": {"episodicity": ONGOING, "active": ACTIVE}},
        {"archetype": MEDICATION_ORDER, "qualifiers": {"direction_duration": INDEFINITE}},
    ]
    for changes in signals:
        in_tier_1 = {
            category: 1
            in _assign(rules, composition_category=category, age_days=age_days, **changes).tiers
            for category in ("event", "persistent", "episodic")
        }
        assert len(set(in_tier_1.values())) == 1, (changes, in_tier_1)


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
        *({"archetype": archetype, "age_days": 900} for archetype in FAMILY_HISTORY_OTHER_VERSIONS),
        {"archetype": FAMILY_HISTORY_SPECIALISED},
        {"archetype": FAMILY_HISTORY_SPECIALISED, "composition_category": "persistent"},
        {"archetype": LAB_RESULT, "contained_archetypes": (VARIANT_CLUSTER,)},
        {"archetype": LAB_RESULT, "contained_archetypes": (VARIANT_CLUSTER,), "age_days": 4000},
        {
            "archetype": LAB_RESULT,
            "contained_archetypes": (QUALIFIER_CLUSTER, VARIANT_CLUSTER_OTHER_VERSION),
            "composition_category": "persistent",
        },
        {"archetype": PROBLEM, "contained_archetypes": (VARIANT_CLUSTER_SPECIALISED,)},
        {"archetype": UNKNOWN, "contained_archetypes": (VARIANT_CLUSTER,)},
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


def _named_patterns(node: Any) -> set[str]:
    """Every ``archetype`` and ``contains_archetype`` value under ``node``."""
    if isinstance(node, list):
        return set().union(*map(_named_patterns, node)) if node else set()
    if isinstance(node, dict):
        found: set[str] = set()
        for key, value in node.items():
            if key in ("archetype", "contains_archetype"):
                found.add(value)
            else:
                found |= _named_patterns(value)
        return found
    return set()


def test_every_archetype_the_rules_name_is_listed_in_the_spec_or_adr_0005(
    rules: RuleSet, repo_root: Path
) -> None:
    # Guards against a typo or an invented id: every archetype pattern in the
    # rule file must be an archetype the project documents as verified against
    # the CKM mirror. The documents write ids without the "openEHR-EHR-" prefix.
    documented = (repo_root / "docs" / "SPEC.md").read_text(encoding="utf-8") + (
        repo_root / "docs" / "adr" / "0005-templates.md"
    ).read_text(encoding="utf-8")
    document = yaml.safe_load((repo_root / "rules" / "tier_model.yaml").read_text("utf-8"))
    patterns = set(rules.known_archetypes) | _named_patterns(document["rules"])
    assert set(rules.known_archetypes) == set(document["known_archetypes"])
    assert len(patterns) > len(rules.known_archetypes)
    for pattern in patterns:
        assert pattern.startswith("openEHR-EHR-"), pattern
        rm_type, concept, version = pattern.removeprefix("openEHR-EHR-").split(".")
        # "-*" after the concept is any specialisation, "v*" any version, of
        # a documented archetype; no other wildcard is used.
        concept = concept.removesuffix("-*")
        assert "*" not in rm_type + concept, f"{pattern}: only version and specialisation"
        version = version.removesuffix("*")
        assert f"{rm_type}.{concept}.{version}" in documented or (
            # ADR-0005 lists the vital signs by concept and version only.
            rm_type == "OBSERVATION" and f"`{concept}.{version}`" in documented
        ), f"{pattern} is not in SPEC section 6 or ADR-0005"
    assert BLOOD_PRESSURE in rules.known_archetypes


# --- The band each Tier 0 rule votes for, one rule at a time ------------------
#
# In most records two Tier 0 rules fire together, which would hide a wrong
# band on one of them. Each record here is built so that the rule under test
# is the only Tier 0 rule voting "current".


def _band_voters(rules: RuleSet, result: TierAssignment) -> dict[str, str]:
    by_id = {rule.id: rule for rule in rules.rules}
    return {
        rule_id: band for rule_id in result.rules_fired if (band := by_id[rule_id].band) is not None
    }


def test_event_in_episode_alone_makes_a_record_current(rules: RuleSet) -> None:
    # An evaluation, so the recent observation rule has no say.
    result = _assign(rules, archetype=PROBLEM)
    assert result.rules_fired == ("T0-EVENT-IN-EPISODE",)
    assert result.tiers == frozenset({0})
    assert result.band == "current"


def test_active_problem_alone_makes_an_old_record_current(rules: RuleSet) -> None:
    result = _assign(rules, archetype=PROBLEM, qualifiers={"active": ACTIVE}, age_days=900)
    assert _band_voters(rules, result) == {"T0-ACTIVE-PROBLEM": "current", "T0-PAST-EVENT": "past"}
    assert result.tiers == frozenset({0})
    assert result.band == "current"


def test_recent_observation_alone_makes_a_record_current(rules: RuleSet) -> None:
    # In an episodic composition no composition rule assigns a tier.
    result = _assign(rules, archetype=LAB_RESULT, composition_category="episodic", age_days=20)
    assert _band_voters(rules, result) == {"T0-RECENT-OBSERVATION-OR-INSTRUCTION": "current"}
    assert result.tiers == frozenset({0})
    assert result.band == "current"


def test_acute_on_chronic_alone_makes_an_old_record_current(rules: RuleSet) -> None:
    result = _assign(
        rules,
        archetype=PROBLEM,
        qualifiers={"course_label": ACUTE_ON_CHRONIC},
        composition_category="persistent",
        age_days=900,
    )
    assert _band_voters(rules, result) == {"T0-T1-ACUTE-ON-CHRONIC": "current"}
    assert result.band == "current"


def test_past_event_alone_makes_a_record_past(rules: RuleSet) -> None:
    result = _assign(rules, archetype=PROBLEM, age_days=900)
    assert result.rules_fired == ("T0-PAST-EVENT",)
    assert result.band == "past"


@pytest.mark.parametrize(
    "archetype",
    [
        "openEHR-EHR-EVALUATION.not_in_the_rule_file.v1",
        "openEHR-EHR-ADMIN_ENTRY.not_in_the_rule_file.v1",
    ],
)
def test_unknown_recent_alone_makes_a_record_current(rules: RuleSet, archetype: str) -> None:
    # Not an observation or an instruction, so only the unknown rule fires.
    result = _assign(rules, archetype=archetype, age_days=3)
    assert result.rules_fired == ("UNKNOWN-ARCHETYPE-RECENT",)
    assert result.tiers == frozenset({0})
    assert result.band == "current"


# --- The list of known entry archetypes ---------------------------------------

# Written out here on purpose: the test must fail if an archetype is dropped
# from the rule file, which a list read from the rule file could not show.
# These are the entry archetypes of ADR-0005 that the project's templates use.
KNOWN_ENTRY_ARCHETYPES = [
    "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
    "openEHR-EHR-EVALUATION.adverse_reaction_risk.v2",
    # Issue 120: the allergy entry of the IPS draft template (ADR-0024).
    "openEHR-EHR-EVALUATION.adverse_reaction_risk.v1",
    "openEHR-EHR-EVALUATION.medication_summary.v1",
    "openEHR-EHR-INSTRUCTION.medication_order.v3",
    "openEHR-EHR-INSTRUCTION.service_request.v1",
    "openEHR-EHR-ACTION.medication.v1",
    "openEHR-EHR-OBSERVATION.laboratory_test_result.v1",
    "openEHR-EHR-OBSERVATION.blood_pressure.v2",
    "openEHR-EHR-OBSERVATION.pulse.v2",
    "openEHR-EHR-OBSERVATION.body_temperature.v2",
    "openEHR-EHR-OBSERVATION.pulse_oximetry.v1",
    "openEHR-EHR-OBSERVATION.respiration.v2",
    "openEHR-EHR-OBSERVATION.body_weight.v2",
    "openEHR-EHR-OBSERVATION.height.v2",
]


def test_the_known_list_has_fifteen_distinct_archetypes() -> None:
    assert len(set(KNOWN_ENTRY_ARCHETYPES)) == 15


@pytest.mark.parametrize("archetype", KNOWN_ENTRY_ARCHETYPES)
def test_old_entry_of_a_known_archetype_in_an_event_composition_is_tier_0_past(
    rules: RuleSet, archetype: str
) -> None:
    result = _assign(rules, archetype=archetype, age_days=400)
    # Issue 111: the adverse reaction risk and the medication summary are
    # Tier 1 by their archetype as well.
    expected = (
        {0, 1} if archetype in (ADVERSE_REACTION, ADVERSE_REACTION_V1, MEDICATION_SUMMARY) else {0}
    )
    assert result.tiers == frozenset(expected)
    assert result.band == "past"
    assert "T0-PAST-EVENT" in result.rules_fired


@pytest.mark.parametrize("archetype", KNOWN_ENTRY_ARCHETYPES)
def test_old_entry_of_a_known_archetype_in_a_persistent_composition_has_tier_1_only_by_entry(
    rules: RuleSet, archetype: str
) -> None:
    # Issue 111: a persistent composition no longer makes an entry Tier 1.
    # Only the adverse reaction risk and the medication summary are Tier 1
    # by their archetype; every other entry is unassigned and reported.
    result = _assign(rules, archetype=archetype, composition_category="persistent", age_days=400)
    assert "PERSISTENT-COMPOSITION-NO-RULE" in result.rules_fired
    assert result.band is None
    if archetype in (ADVERSE_REACTION, ADVERSE_REACTION_V1, MEDICATION_SUMMARY):
        assert result.tiers == frozenset({1})
    else:
        assert result.tiers == frozenset()
        assert result.rules_fired == ("PERSISTENT-COMPOSITION-NO-RULE",)


def test_the_rule_file_knows_exactly_the_listed_archetypes(rules: RuleSet) -> None:
    # One list, read by the unknown-archetype rules and the composition rules
    # alike. Family history is not in it: a Tier 2 rule names it, and naming
    # does not make an archetype known.
    assert rules.known_archetypes == tuple(sorted(KNOWN_ENTRY_ARCHETYPES))
    assert not rules.knows(FAMILY_HISTORY)


def test_a_rule_naming_an_archetype_missing_from_the_list_is_refused(
    rules: RuleSet, tmp_path: Path, repo_root: Path
) -> None:
    # The hole found in review of rule file 0.1: a rule named
    # ACTION.procedure.v1 (in the CKM mirror, not in the list), which made it
    # "known", so the unknown-archetype rules passed its entries by, and an
    # old one came out with no tier and no rule fired.
    procedure = "openEHR-EHR-ACTION.procedure.v1"
    text = (repo_root / "rules" / "tier_model.yaml").read_text(encoding="utf-8")
    extra = f"""
  - id: T1-PROCEDURE
    description: A procedure.
    assign: [1]
    when:
      all:
        - archetype: {procedure}
        - *not_hereditary
"""
    path = tmp_path / "rules.yaml"
    path.write_text(text + extra, encoding="utf-8")
    with pytest.raises(RuleDocumentError) as caught:
        load_rules(path)
    (problem,) = caught.value.problems
    assert procedure in problem and "known_archetypes" in problem
    # Listed, it is known, and its old entries are tiered by the composition
    # rules and by the new rule.
    listed = text.replace("known_archetypes:\n", f"known_archetypes:\n  - {procedure}\n")
    path.write_text(listed + extra, encoding="utf-8")
    widened = load_rules(path)
    result = assign(make_record(archetype=procedure, age_days=400), widened, AS_OF)
    assert result.tiers == frozenset({0, 1})
    assert result.rules_fired == ("T0-PAST-EVENT", "T1-PROCEDURE")
    # Not listed and named by no rule, it is unknown, and reported when old.
    unknown = assign(make_record(archetype=procedure, age_days=400), rules, AS_OF)
    assert unknown.tiers == frozenset()
    assert unknown.rules_fired == ("UNKNOWN-ARCHETYPE-OLD",)


@pytest.mark.parametrize("category", ["event", "persistent", "episodic"])
@pytest.mark.parametrize("age_days", [1, 400])
def test_every_known_archetype_fires_a_rule_in_every_category_at_every_age(
    rules: RuleSet, category: str, age_days: int
) -> None:
    # Invariant I5 for the archetypes the rule file names: an archetype that
    # is known (so the unknown rules pass it by) but missing from the list the
    # composition rules use would be unassigned with no rule to say why.
    exact = [pattern for pattern in rules.known_archetypes if "*" not in pattern]
    assert len(exact) >= 14
    for archetype in exact:
        record = make_record(archetype=archetype, composition_category=category, age_days=age_days)
        result = assign(record, rules, AS_OF)
        assert result.rules_fired, f"{archetype} in a {category} composition fires no rule"
        if not result.tiers:
            assert result.rules_fired in (
                ("EPISODIC-COMPOSITION-NO-RULE",),
                ("PERSISTENT-COMPOSITION-NO-RULE",),
            )


# --- Records dated after as_of ------------------------------------------------


def test_an_entry_dated_after_as_of_is_current(rules: RuleSet) -> None:
    # ADR-0016: a time after as_of is inside every window. An order that
    # starts next week is current, and when the tiers are recomputed for an
    # earlier as_of ("strata retier --as-of"), an entry recorded since then is
    # current rather than past or missing.
    for archetype in (MEDICATION_ORDER, PROBLEM, LAB_RESULT):
        result = _assign(rules, archetype=archetype, age_days=-7)
        assert result.tiers == frozenset({0})
        assert result.band == "current"
    a_year_earlier = AS_OF.replace(year=AS_OF.year - 1)
    result = assign(make_record(archetype=LAB_RESULT, age_days=1), rules, a_year_earlier)
    assert result.band == "current"
    assert "T0-PAST-EVENT" not in result.rules_fired
    unknown = assign(make_record(archetype=UNKNOWN, age_days=1), rules, a_year_earlier)
    assert unknown.rules_fired == (
        "T0-RECENT-OBSERVATION-OR-INSTRUCTION",
        "UNKNOWN-ARCHETYPE-RECENT",
    )


def test_a_recent_v1_adverse_reaction_risk_is_tier_1_not_unknown(rules: RuleSet) -> None:
    # Issue 120: the IPS draft's allergy no longer lands in Tier 0 through
    # UNKNOWN-ARCHETYPE-RECENT, and outside an event composition it is in
    # Tier 1 alone.
    result = _assign(
        rules, archetype=ADVERSE_REACTION_V1, composition_category="persistent", age_days=3
    )
    assert result.tiers == frozenset({1})
    assert "T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY" in result.rules_fired
    assert not any(rule.startswith("UNKNOWN-ARCHETYPE") for rule in result.rules_fired)
