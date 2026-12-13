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
    assert rules.version == "0.1"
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
    assert before.rules_version == "0.1"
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
