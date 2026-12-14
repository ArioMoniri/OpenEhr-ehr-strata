"""Loading rule files (issue 17).

Criterion 5: changing a rule needs no code change; a test loads an
alternative rule file.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

import pytest
from tier_factory import AS_OF, BLOOD_PRESSURE, PROBLEM, make_record

from ehr_strata.contracts import RuleDocumentError
from ehr_strata.tiers import DEFAULT_RULES_RESOURCE, RuleSet, assign, load_rules

ALTERNATIVE = f"""\
version: "alternative-1"
settings:
  recent_days: 2
known_archetypes:
  - {BLOOD_PRESSURE}
rules:
  - id: ALT-EVERYTHING-PERSISTENT
    description: In this rule file event entries are chronic.
    assign: [1]
    when:
      composition_category: event
  - id: ALT-RECENT
    description: A much shorter recent window than the shipped file.
    assign: [0]
    band: current
    when:
      all:
        - archetype: {BLOOD_PRESSURE}
        - within_days: {{field: entry_time, days: $recent_days}}
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "rules.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_default_rule_file_is_the_packaged_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Loaded from the package, not relative to the working directory.
    monkeypatch.chdir(tmp_path)
    rules = load_rules()
    assert isinstance(rules, RuleSet)
    assert rules.version == "0.3"
    assert load_rules(None) == rules


def test_packaged_rule_file_is_identical_to_the_one_in_rules(repo_root: Path) -> None:
    assert DEFAULT_RULES_RESOURCE == "tier_model.yaml"
    packaged = resources.files("ehr_strata.tiers").joinpath(DEFAULT_RULES_RESOURCE).read_bytes()
    assert packaged == (repo_root / "rules" / "tier_model.yaml").read_bytes()


def test_loading_the_repository_file_by_path_gives_the_same_rules(repo_root: Path) -> None:
    path = repo_root / "rules" / "tier_model.yaml"
    assert load_rules(path) == load_rules()
    assert load_rules(str(path)) == load_rules()


def test_an_alternative_rule_file_changes_behaviour_without_a_code_change(
    tmp_path: Path,
) -> None:
    shipped = load_rules()
    alternative = load_rules(write(tmp_path, ALTERNATIVE))
    record = make_record(age_days=5)

    before = assign(record, shipped, AS_OF)
    after = assign(record, alternative, AS_OF)

    assert before.tiers == frozenset({0})
    assert before.rules_version == "0.3"
    assert after.tiers == frozenset({1})
    assert after.band is None
    assert after.rules_fired == ("ALT-EVERYTHING-PERSISTENT",)
    assert after.rules_version == "alternative-1"
    # The setting is read from the file too: five days is not recent there.
    recent = assign(make_record(age_days=2), alternative, AS_OF)
    assert recent.tiers == frozenset({0, 1})
    assert recent.band == "current"


def test_editing_one_value_in_a_copy_of_the_shipped_file_changes_the_outcome(
    tmp_path: Path, repo_root: Path
) -> None:
    text = (repo_root / "rules" / "tier_model.yaml").read_text(encoding="utf-8")
    assert "recent_days: 30" in text
    edited = load_rules(write(tmp_path, text.replace("recent_days: 30", "recent_days: 3")))
    record = make_record(archetype="openEHR-EHR-OBSERVATION.unheard_of.v1", age_days=10)
    assert assign(record, load_rules(), AS_OF).tiers == frozenset({0})
    assert assign(record, edited, AS_OF).tiers == frozenset()


def test_yaml_anchors_are_expanded(tmp_path: Path) -> None:
    text = f"""\
version: "anchors"
known_archetypes: [{PROBLEM}]
rules:
  - id: A
    description: Defines the anchor.
    assign: [1]
    when: &problem
      archetype: {PROBLEM}
  - id: B
    description: Uses it.
    assign: [2]
    when:
      not: *problem
"""
    rules = load_rules(write(tmp_path, text))
    assert assign(make_record(archetype=PROBLEM), rules, AS_OF).rules_fired == ("A",)
    assert assign(make_record(), rules, AS_OF).rules_fired == ("B",)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            ALTERNATIVE.replace("assign: [1]", "assign: [1]\n    priority: 3"),
            "priority",
            id="unknown-key",
        ),
        pytest.param(ALTERNATIVE.replace("  - id: ALT-RECENT\n", "  -\n"), "id", id="missing-id"),
        pytest.param(
            ALTERNATIVE.replace("ALT-RECENT", "ALT-EVERYTHING-PERSISTENT"),
            "duplicate",
            id="duplicate-id",
        ),
        pytest.param(
            ALTERNATIVE.replace('"alternative-1"', "0.1"), "version", id="version-is-a-number"
        ),
        pytest.param(
            ALTERNATIVE.replace("  recent_days: 2\n", "  episode_window_days: 2\n"),
            "recent_days",
            id="undefined-setting",
        ),
        pytest.param("", "document", id="empty-file"),
        pytest.param("- just\n- a list\n", "document", id="not-a-mapping"),
        pytest.param("version: [unclosed\nrules: {", "YAML", id="not-yaml"),
        pytest.param(
            'version: "1"\nrules: !!python/object/apply:os.getcwd []\n', "YAML", id="python-tag"
        ),
    ],
)
def test_an_invalid_rule_file_raises_the_typed_error(
    tmp_path: Path, text: str, expected: str
) -> None:
    path = write(tmp_path, text)
    with pytest.raises(RuleDocumentError) as caught:
        load_rules(path)
    assert expected in str(caught.value)
    assert caught.value.problems


def test_a_file_that_is_not_utf_8_raises_the_typed_error(tmp_path: Path) -> None:
    path = tmp_path / "rules.yaml"
    path.write_bytes(b'version: "\xff\xfe"\nrules: []\n')
    with pytest.raises(RuleDocumentError, match="UTF-8"):
        load_rules(path)


def test_a_missing_rule_file_is_a_file_error_not_a_rule_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_rules(tmp_path / "nowhere.yaml")


# --- Duplicate keys and recursive aliases -----------------------------------
#
# Plain YAML loading keeps the last of two equal keys without a word, so a
# rule written with two "when" keys would load with the second one.

DUPLICATES = {
    "two-when": """\
version: "d"
rules:
  - id: A
    description: Two conditions.
    assign: [1]
    when: {composition_category: event}
    when: {composition_category: persistent}
""",
    "two-assign": """\
version: "d"
rules:
  - id: A
    description: Two tier lists.
    assign: [1]
    assign: [2]
    when: {composition_category: event}
""",
    "two-rules": """\
version: "d"
rules:
  - {id: A, description: First list., assign: [1], when: {rm_type: ACTION}}
rules:
  - {id: B, description: Second list., assign: [2], when: {rm_type: ACTION}}
""",
    "two-settings-values": """\
version: "d"
settings:
  recent_days: 30
  recent_days: 3
rules:
  - {id: A, description: One rule., assign: [1], when: {rm_type: ACTION}}
""",
    "two-archetypes-in-one-condition": f"""\
version: "d"
rules:
  - id: A
    description: A condition has one key.
    assign: [1]
    when:
      archetype: {PROBLEM}
      archetype: {BLOOD_PRESSURE}
""",
    "flow-mapping": """\
version: "d"
rules:
  - {id: A, id: B, description: Two ids., assign: [1], when: {rm_type: ACTION}}
""",
}


@pytest.mark.parametrize("name", sorted(DUPLICATES))
def test_a_duplicate_key_raises_the_typed_error(tmp_path: Path, name: str) -> None:
    with pytest.raises(RuleDocumentError, match="duplicate key") as caught:
        load_rules(write(tmp_path, DUPLICATES[name]))
    # The message says where: file, and the line of the second key.
    assert "rules.yaml" in str(caught.value)
    assert "line" in str(caught.value)


def test_the_duplicate_key_message_names_the_key_and_its_line(tmp_path: Path) -> None:
    with pytest.raises(RuleDocumentError) as caught:
        load_rules(write(tmp_path, DUPLICATES["two-when"]))
    assert "duplicate key 'when'" in str(caught.value)
    assert "line 7" in str(caught.value)


def test_equal_keys_in_different_mappings_are_not_duplicates(tmp_path: Path) -> None:
    text = f"""\
version: "d"
known_archetypes: [{PROBLEM}, {BLOOD_PRESSURE}]
rules:
  - id: A
    description: Same keys as the next rule, and twice the same leaf.
    assign: [1]
    when:
      any:
        - archetype: {PROBLEM}
        - archetype: {BLOOD_PRESSURE}
  - id: B
    description: Another rule.
    assign: [1]
    when: {{rm_type: ACTION}}
"""
    assert [rule.id for rule in load_rules(write(tmp_path, text)).rules] == ["A", "B"]


def test_a_merge_key_may_be_overridden_by_an_explicit_key(tmp_path: Path) -> None:
    # "<<" merges another mapping in; a key written out next to it replaces
    # the merged one. That is YAML's merge, not a duplicate.
    text = """\
version: "m"
rules:
  - &base
    id: A
    description: The base rule.
    assign: [1]
    when: {composition_category: event}
  - <<: *base
    id: B
    assign: [0]
    band: past
"""
    rules = load_rules(write(tmp_path, text))
    assert [(rule.id, rule.tiers) for rule in rules.rules] == [
        ("A", frozenset({1})),
        ("B", frozenset({0})),
    ]
    assert rules.rules[1].description == "The base rule."


def test_a_key_that_cannot_be_a_key_is_still_the_typed_error(tmp_path: Path) -> None:
    text = 'version: "k"\nrules:\n  - ? [a, list]\n    : 1\n'
    with pytest.raises(RuleDocumentError, match="YAML"):
        load_rules(write(tmp_path, text))


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            'version: "r"\nrules:\n  - id: A\n    description: Refers to itself.\n'
            "    assign: [1]\n    when: &w {all: [*w]}\n",
            id="condition",
        ),
        pytest.param('version: "r"\nrules: &r\n  - *r\n', id="list"),
        pytest.param('&doc\nversion: "r"\nrules: [*doc]\n', id="document"),
    ],
)
def test_a_recursive_alias_raises_the_typed_error(tmp_path: Path, text: str) -> None:
    with pytest.raises(RuleDocumentError, match="refers to itself"):
        load_rules(write(tmp_path, text))


def test_an_alias_used_twice_is_not_recursive(tmp_path: Path) -> None:
    text = f"""\
version: "s"
known_archetypes: [{PROBLEM}]
rules:
  - id: A
    description: The same condition twice in one rule and again in the next.
    assign: [1]
    when:
      all:
        - &p {{archetype: {PROBLEM}}}
        - any: [*p, *p]
  - id: B
    description: Uses it again.
    assign: [1]
    when: *p
"""
    rules = load_rules(write(tmp_path, text))
    assert assign(make_record(archetype=PROBLEM), rules, AS_OF).rules_fired == ("A", "B")
