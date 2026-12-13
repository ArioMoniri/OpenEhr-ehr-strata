"""Contract tests for the rule file schema (issue 7, SPEC section 6).

Criterion 3: a rule file with an unknown key or a rule without an ``id`` fails
schema validation. The rule documents are validated as plain dictionaries; the
YAML loader arrives with the rules engine (issue 17).
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterator
from importlib import resources
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from ehr_strata.contracts import RuleDocumentError, load_rule_schema, validate_rule_document

pytestmark = pytest.mark.contract

DATA = Path(__file__).parent / "data"

PREDICATES = {
    "rm_type",
    "archetype",
    "contains_archetype",
    "composition_category",
    "subject_is_relative",
    "qualifier",
    "has_code",
    "within_days",
    "resolved",
    "unknown_archetype",
}
COMBINATORS = {"all", "any", "not"}


def load(name: str) -> dict[str, Any]:
    document = json.loads((DATA / name).read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def minimal(**rule_changes: Any) -> dict[str, Any]:
    rule: dict[str, Any] = {
        "id": "T1-PERSISTENT",
        "description": "Entry in a persistent composition.",
        "assign": [1],
        "when": {"composition_category": "persistent"},
    }
    rule.update(rule_changes)
    return {"version": "0.1", "rules": [rule]}


def with_condition(condition: Any) -> dict[str, Any]:
    return minimal(when=condition)


def problems_of(document: Any) -> tuple[str, ...]:
    with pytest.raises(RuleDocumentError) as excinfo:
        validate_rule_document(document)
    assert excinfo.value.problems
    return excinfo.value.problems


def condition_keys(condition: dict[str, Any]) -> Iterator[str]:
    for key, value in condition.items():
        yield key
        if key in {"all", "any"}:
            for child in value:
                yield from condition_keys(child)
        elif key == "not":
            yield from condition_keys(value)


# --- The schema itself -----------------------------------------------------


def test_schema_is_valid_draft_2020_12() -> None:
    schema = load_rule_schema()
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    jsonschema.Draft202012Validator.check_schema(schema)


def test_schema_ships_inside_the_package() -> None:
    # Loadable when installed: the file is package data, not a repo path.
    resource = resources.files("ehr_strata.contracts").joinpath("tier_model.schema.json")
    assert resource.is_file()
    assert json.loads(resource.read_text(encoding="utf-8")) == load_rule_schema()


def test_repository_copy_is_identical_to_the_packaged_schema(repo_root: Path) -> None:
    published = repo_root / "rules" / "tier_model.schema.json"
    packaged = resources.files("ehr_strata.contracts").joinpath("tier_model.schema.json")
    assert published.read_bytes() == packaged.read_bytes()


def test_load_rule_schema_returns_an_independent_copy() -> None:
    first = load_rule_schema()
    first["properties"].clear()
    assert load_rule_schema()["properties"]


def test_every_object_in_the_schema_is_closed() -> None:
    def walk(node: Any, path: str) -> Iterator[str]:
        if isinstance(node, dict):
            if node.get("type") == "object" and node.get("additionalProperties") is not False:
                yield path
            for key, value in node.items():
                yield from walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from walk(value, f"{path}/{index}")

    assert list(walk(load_rule_schema(), "#")) == []


def test_condition_language_is_exactly_the_agreed_vocabulary() -> None:
    condition = load_rule_schema()["$defs"]["condition"]
    assert set(condition["properties"]) == PREDICATES | COMBINATORS


def test_rule_id_pattern_is_the_one_tier_assignments_enforce() -> None:
    from ehr_strata.contracts.tiers import RULE_ID_PATTERN

    assert load_rule_schema()["$defs"]["rule"]["properties"]["id"]["pattern"] == RULE_ID_PATTERN


def test_schema_tiers_and_bands_match_the_type_aliases() -> None:
    from typing import get_args

    from ehr_strata.contracts import Band, Tier

    rule = load_rule_schema()["$defs"]["rule"]["properties"]
    assert tuple(rule["assign"]["items"]["enum"]) == get_args(Tier)
    assert tuple(rule["band"]["enum"]) == get_args(Band)


# --- A valid document ------------------------------------------------------


def test_valid_example_passes() -> None:
    assert validate_rule_document(load("valid_all_predicates.json")) is None


def test_valid_example_covers_every_predicate_and_combinator() -> None:
    used: set[str] = set()
    for rule in load("valid_all_predicates.json")["rules"]:
        used.update(condition_keys(rule["when"]))
    assert used == PREDICATES | COMBINATORS


def test_minimal_document_passes() -> None:
    validate_rule_document(minimal())


def test_validation_does_not_modify_the_document() -> None:
    document = load("valid_all_predicates.json")
    before = copy.deepcopy(document)
    validate_rule_document(document)
    assert document == before


@pytest.mark.parametrize(
    "condition",
    [
        {"rm_type": "ADMIN_ENTRY"},
        {"archetype": "openEHR-EHR-EVALUATION.family_history.v2"},
        {"archetype": "openEHR-EHR-EVALUATION.*"},
        {"contains_archetype": "openEHR-EHR-CLUSTER.genomic_variant_result.v1"},
        {"contains_archetype": "openEHR-EHR-CLUSTER.genomic_variant_result-*.v*"},
        {"contains_archetype": "*"},
        {"composition_category": "episodic"},
        {"subject_is_relative": False},
        {"qualifier": {"name": "active", "in": ["at0026", "at0027"]}},
        {"has_code": {"terminology": "LOINC"}},
        {"within_days": {"field": "entry_time", "days": 1}},
        {"within_days": {"field": "composition_start", "days": "$episode_window_days"}},
        {"resolved": True},
        {"unknown_archetype": False},
        {"not": {"not": {"resolved": True}}},
        {"any": [{"all": [{"resolved": True}]}]},
    ],
)
def test_condition_forms_that_pass(condition: dict[str, Any]) -> None:
    document = with_condition(condition)
    document["settings"] = {"recent_days": 30, "episode_window_days": 14}
    validate_rule_document(document)


# --- Criterion 3: unknown keys ---------------------------------------------


def test_example_with_unknown_rule_key_fails() -> None:
    problems = problems_of(load("invalid_unknown_key.json"))
    assert len(problems) == 1
    assert "rules[0]" in problems[0]
    assert "severity" in problems[0]


def add_key(path: tuple[str | int, ...]) -> Callable[[dict[str, Any]], None]:
    def mutate(document: dict[str, Any]) -> None:
        node: Any = document
        for step in path:
            node = node[step]
        node["surprise"] = 1

    return mutate


@pytest.mark.parametrize(
    "path",
    [
        (),
        ("settings",),
        ("rules", 0),
        ("rules", 0, "when"),
        ("rules", 0, "when", "all", 0),
        ("rules", 0, "when", "all", 0, "qualifier"),
        ("rules", 0, "when", "all", 1, "has_code"),
        ("rules", 0, "when", "all", 2, "within_days"),
        ("rules", 0, "when", "all", 3, "not"),
        ("rules", 0, "when", "all", 4, "any", 0),
    ],
    ids=lambda p: "/".join(map(str, p)) or "root",
)
def test_unknown_key_fails_at_every_level(path: tuple[str | int, ...]) -> None:
    document = with_condition(
        {
            "all": [
                {"qualifier": {"name": "active", "in": ["at0026"]}},
                {"has_code": {"terminology": "HGVS"}},
                {"within_days": {"field": "entry_time", "days": 7}},
                {"not": {"resolved": True}},
                {"any": [{"rm_type": "ACTION"}]},
            ]
        }
    )
    document["settings"] = {"recent_days": 30}
    validate_rule_document(document)
    add_key(path)(document)
    problems = problems_of(document)
    assert any("surprise" in problem for problem in problems)


def test_unknown_predicate_fails() -> None:
    problems = problems_of(with_condition({"age_over": 65}))
    assert any("age_over" in problem for problem in problems)


# --- Criterion 3: a rule without an id -------------------------------------


def test_example_without_rule_id_fails() -> None:
    problems = problems_of(load("invalid_missing_id.json"))
    assert len(problems) == 1
    assert "rules[0]" in problems[0]
    assert "'id'" in problems[0]


@pytest.mark.parametrize("missing", ["id", "description", "assign", "when"])
def test_rule_without_a_required_key_fails(missing: str) -> None:
    document = minimal()
    del document["rules"][0][missing]
    problems = problems_of(document)
    assert any(f"'{missing}'" in problem for problem in problems)


@pytest.mark.parametrize("missing", ["version", "rules"])
def test_document_without_a_required_key_fails(missing: str) -> None:
    document = minimal()
    del document[missing]
    problems = problems_of(document)
    assert any(f"'{missing}'" in problem for problem in problems)


@pytest.mark.parametrize(
    "rule_id",
    ["", "t1-persistent", "1-PERSISTENT", "T1 PERSISTENT", "T1.PERSISTENT", "-T1", 7, None],
)
def test_rule_id_must_match_the_pattern(rule_id: object) -> None:
    problems = problems_of(minimal(id=rule_id))
    assert any("rules[0].id" in problem for problem in problems)


@pytest.mark.parametrize("rule_id", ["T", "T1", "T1-PERSISTENT", "UNKNOWN_ARCHETYPE-2"])
def test_rule_id_forms_that_pass(rule_id: str) -> None:
    validate_rule_document(minimal(id=rule_id))


# --- The top-level list of known archetypes ---------------------------------


def test_document_vocabulary_is_exactly_the_agreed_keys() -> None:
    schema = load_rule_schema()
    assert set(schema["properties"]) == {"version", "settings", "known_archetypes", "rules"}
    assert set(schema["required"]) == {"version", "rules"}


def test_known_archetypes_and_archetype_patterns_have_the_same_syntax() -> None:
    schema = load_rule_schema()
    condition = schema["$defs"]["condition"]["properties"]
    item = schema["properties"]["known_archetypes"]["items"]
    assert item["pattern"] == condition["archetype"]["pattern"]
    assert condition["contains_archetype"]["pattern"] == condition["archetype"]["pattern"]
    assert item["type"] == condition["contains_archetype"]["type"] == "string"


@pytest.mark.parametrize(
    "known",
    [
        [],
        ["openEHR-EHR-EVALUATION.problem_diagnosis.v1"],
        ["openEHR-EHR-EVALUATION.problem_diagnosis.v1", "openEHR-EHR-OBSERVATION.pulse.v*"],
        ["*"],
    ],
    ids=json.dumps,
)
def test_known_archetypes_forms_that_pass(known: list[str]) -> None:
    validate_rule_document(minimal() | {"known_archetypes": known})


@pytest.mark.parametrize(
    "known",
    [
        None,
        "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
        {"openEHR-EHR-EVALUATION.problem_diagnosis.v1": True},
        [""],
        ["has space"],
        ["openEHR-EHR-OBSERVATION.pulse.v[12]"],
        [7],
        [["openEHR-EHR-OBSERVATION.pulse.v2"]],
        ["openEHR-EHR-OBSERVATION.pulse.v2", "openEHR-EHR-OBSERVATION.pulse.v2"],
    ],
    ids=json.dumps,
)
def test_known_archetypes_forms_that_fail(known: object) -> None:
    problems = problems_of(minimal() | {"known_archetypes": known})
    assert all(problem.startswith("known_archetypes") for problem in problems)


def test_valid_example_lists_its_known_archetypes() -> None:
    assert load("valid_all_predicates.json")["known_archetypes"]


# --- Duplicate ids (not expressible in JSON Schema) ------------------------


def test_example_with_duplicate_ids_fails() -> None:
    document = load("invalid_duplicate_ids.json")
    # The schema alone accepts it: uniqueness is checked by the helper.
    jsonschema.Draft202012Validator(load_rule_schema()).validate(document)
    problems = problems_of(document)
    assert len(problems) == 1
    assert "T1-PERSISTENT" in problems[0]
    assert "rules[0]" in problems[0]
    assert "rules[2]" in problems[0]


def test_all_problems_are_listed_together() -> None:
    document = load("invalid_duplicate_ids.json")
    document["rules"][1]["severity"] = "high"
    del document["rules"][1]["description"]
    document["colour"] = "blue"
    problems = problems_of(document)
    assert len(problems) == 4
    text = "\n".join(problems)
    for expected in ("severity", "'description'", "colour", "duplicate"):
        assert expected in text


def test_error_message_lists_every_problem() -> None:
    document = load("invalid_duplicate_ids.json")
    document["colour"] = "blue"
    with pytest.raises(RuleDocumentError) as excinfo:
        validate_rule_document(document)
    error = excinfo.value
    assert isinstance(error, ValueError)
    assert isinstance(error.problems, tuple)
    for problem in error.problems:
        assert problem in str(error)
    assert "2 problems" in str(error)


def test_problems_are_reported_in_a_stable_order() -> None:
    document = load("invalid_duplicate_ids.json")
    document["rules"][2]["severity"] = "high"
    document["rules"][0]["severity"] = "high"
    assert problems_of(document) == problems_of(copy.deepcopy(document))
    assert problems_of(document) == tuple(sorted(problems_of(document)))


# --- Malformed documents never raise anything but RuleDocumentError --------


@pytest.mark.parametrize(
    "document",
    [
        None,
        [],
        "rules",
        {},
        {"version": "0.1", "rules": []},
        {"version": "0.1", "rules": {}},
        {"version": "0.1", "rules": [None, 3, "x"]},
        {"version": "0.1", "rules": [{"id": ["A"]}, {"id": ["A"]}]},
        {"version": "0.1", "rules": [{"id": {"a": 1}}, {"id": {"a": 1}}]},
        {"version": 1, "rules": [minimal()["rules"][0]]},
        {"version": "", "rules": [minimal()["rules"][0]]},
    ],
)
def test_malformed_document_fails_cleanly(document: Any) -> None:
    assert problems_of(document)


# --- Settings --------------------------------------------------------------


@pytest.mark.parametrize("name", ["recent_days", "episode_window_days"])
@pytest.mark.parametrize("value", [0, -1, 1.5, "30", True, None])
def test_settings_must_be_positive_integers(name: str, value: object) -> None:
    document = minimal()
    document["settings"] = {name: value}
    problems = problems_of(document)
    assert any(f"settings.{name}" in problem for problem in problems)


def test_settings_are_optional() -> None:
    document = minimal()
    assert "settings" not in document
    validate_rule_document(document)
    document["settings"] = {}
    validate_rule_document(document)


@pytest.mark.parametrize("name", ["recent_days", "episode_window_days"])
def test_setting_reference_needs_the_setting(name: str) -> None:
    document = with_condition(
        {"not": {"any": [{"within_days": {"field": "entry_time", "days": f"${name}"}}]}}
    )
    problems = problems_of(document)
    assert len(problems) == 1
    assert f"${name}" in problems[0]
    assert "rules[0].when.not.any[0].within_days.days" in problems[0]
    document["settings"] = {name: 30}
    validate_rule_document(document)


# --- assign, band, report ----------------------------------------


@pytest.mark.parametrize("assign", [[3], [-1], ["0"], [0, 0], [1.5], [None], 0, None, [True]])
def test_assign_must_be_a_set_of_tiers(assign: object) -> None:
    problems = problems_of(minimal(assign=assign))
    assert any("rules[0].assign" in problem for problem in problems)


@pytest.mark.parametrize("assign", [[0], [1], [2], [0, 1], [1, 2], [2, 1, 0]])
def test_assign_forms_that_pass(assign: list[int]) -> None:
    if 0 in assign:
        validate_rule_document(minimal(assign=assign, band="past"))
    else:
        validate_rule_document(minimal(assign=assign))


def test_empty_assign_needs_report() -> None:
    assert problems_of(minimal(assign=[]))
    assert problems_of(minimal(assign=[], report=False))
    validate_rule_document(minimal(assign=[], report=True))


def test_report_is_allowed_on_an_assigning_rule() -> None:
    validate_rule_document(minimal(assign=[1], report=True))
    validate_rule_document(minimal(assign=[1], report=False))
    assert problems_of(minimal(report="yes"))


@pytest.mark.parametrize("assign", [[0], [0, 1], [2, 0], [0, 1, 2]])
@pytest.mark.parametrize("band", ["current", "past"])
def test_rule_that_assigns_tier_zero_states_its_band(assign: list[int], band: str) -> None:
    validate_rule_document(minimal(assign=assign, band=band))


@pytest.mark.parametrize("assign", [[0], [0, 1], [2, 0], [0, 1, 2]])
def test_rule_that_assigns_tier_zero_without_band_fails(assign: list[int]) -> None:
    problems = problems_of(minimal(assign=assign))
    assert len(problems) == 1
    assert "rules[0]" in problems[0]
    assert "'band'" in problems[0]


@pytest.mark.parametrize("assign", [[1], [2], [1, 2]])
@pytest.mark.parametrize("band", ["current", "past"])
def test_band_is_forbidden_without_tier_zero(assign: list[int], band: str) -> None:
    problems = problems_of(minimal(assign=assign, band=band))
    assert len(problems) == 1
    assert "rules[0].band" in problems[0]


def test_band_is_forbidden_on_a_report_only_rule() -> None:
    problems = problems_of(minimal(assign=[], report=True, band="past"))
    assert any("rules[0].band" in problem for problem in problems)


@pytest.mark.parametrize("band", ["recent", "", None, 0, ["current"]])
def test_band_must_be_current_or_past(band: object) -> None:
    problems = problems_of(minimal(assign=[0], band=band))
    assert any("rules[0].band" in problem for problem in problems)


def test_every_tier_zero_rule_in_the_valid_example_has_a_band() -> None:
    for rule in load("valid_all_predicates.json")["rules"]:
        assert ("band" in rule) == (0 in rule["assign"]), rule["id"]


@pytest.mark.parametrize("priority", [0, 5, "high"])
def test_priority_is_not_part_of_the_rule_vocabulary(priority: object) -> None:
    # Removed: it had no defined meaning. A rule set must not rely on order.
    assert "priority" not in load_rule_schema()["$defs"]["rule"]["properties"]
    problems = problems_of(minimal(priority=priority))
    assert len(problems) == 1
    assert "priority" in problems[0]


def test_rule_vocabulary_is_exactly_the_agreed_keys() -> None:
    rule = load_rule_schema()["$defs"]["rule"]
    assert set(rule["properties"]) == {"id", "description", "assign", "band", "report", "when"}
    assert set(rule["required"]) == {"id", "description", "assign", "when"}


# --- Integers must be integers, not floats with an integral value ----------


@pytest.mark.parametrize(
    ("document", "place"),
    [
        (minimal(assign=[1.0]), "rules[0].assign[0]"),
        (minimal(assign=[2, 1.0]), "rules[0].assign[1]"),
        (minimal(assign=[0.0], band="past"), "rules[0].assign[0]"),
        (
            minimal(when={"within_days": {"field": "entry_time", "days": 30.0}}),
            "rules[0].when.within_days.days",
        ),
        (
            minimal(when={"all": [{"not": {"within_days": {"field": "entry_time", "days": 7.0}}}]}),
            "rules[0].when.all[0].not.within_days.days",
        ),
        (minimal() | {"settings": {"recent_days": 30.0}}, "settings.recent_days"),
        (minimal() | {"settings": {"episode_window_days": 14.0}}, "settings.episode_window_days"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_float_with_integral_value_is_not_an_integer(document: dict[str, Any], place: str) -> None:
    # JSON Schema counts 1.0 as an integer; a rule file must not.
    jsonschema.Draft202012Validator(load_rule_schema()).validate(document)
    problems = problems_of(document)
    assert len(problems) == 1
    assert problems[0].startswith(f"{place}: ")
    assert "integer" in problems[0]


def test_non_integral_number_is_reported_once() -> None:
    problems = problems_of(minimal(assign=[1.5]))
    assert len([problem for problem in problems if "rules[0].assign[0]" in problem]) == 1


@pytest.mark.parametrize("rule_id", ["T1-PERSISTENT\n", "T1\n", "T\n"])
def test_rule_id_with_trailing_newline_fails(rule_id: str) -> None:
    # Python's "$" also matches before a final newline, so the schema pattern
    # alone lets these through; the helper checks the whole string.
    jsonschema.Draft202012Validator(load_rule_schema()).validate(minimal(id=rule_id))
    problems = problems_of(minimal(id=rule_id))
    assert len(problems) == 1
    assert problems[0].startswith("rules[0].id: ")


def test_id_that_differs_only_by_a_trailing_newline_is_malformed_not_duplicate() -> None:
    document = minimal()
    document["rules"].append(dict(document["rules"][0], id="T1-PERSISTENT\n"))
    problems = problems_of(document)
    assert len(problems) == 1
    assert problems[0].startswith("rules[1].id: ")


def test_description_cannot_be_empty() -> None:
    assert problems_of(minimal(description=""))


# --- Conditions that must fail ---------------------------------------------


@pytest.mark.parametrize(
    "condition",
    [
        {},
        None,
        "persistent",
        [{"resolved": True}],
        {"resolved": True, "subject_is_relative": True},  # one key per condition
        {"all": []},
        {"any": []},
        {"all": {"resolved": True}},
        {"not": [{"resolved": True}]},
        {"not": {}},
        {"rm_type": "CLUSTER"},
        {"rm_type": ["OBSERVATION"]},
        {"archetype": ""},
        {"archetype": "openEHR-EHR-EVALUATION.family_history.v[12]"},
        {"archetype": "has space"},
        {"contains_archetype": ""},
        {"contains_archetype": "openEHR-EHR-CLUSTER.genomic_variant_result.v[12]"},
        {"contains_archetype": "has space"},
        {"contains_archetype": ["openEHR-EHR-CLUSTER.genomic_variant_result.v1"]},
        {"contains_archetype": True},
        {"contains_archetype": {"pattern": "openEHR-EHR-CLUSTER.genomic_variant_result.v1"}},
        {"composition_category": "report"},
        {"subject_is_relative": "yes"},
        {"resolved": 1},
        {"unknown_archetype": "true"},
        {"qualifier": {"name": "active"}},
        {"qualifier": {"in": ["at0026"]}},
        {"qualifier": {"name": "active", "in": []}},
        {"qualifier": {"name": "", "in": ["at0026"]}},
        {"qualifier": {"name": "active", "in": ["at0026", "at0026"]}},
        {"qualifier": {"name": "active", "in": "at0026"}},
        {"has_code": {}},
        {"has_code": {"code": "44054006"}},
        {"has_code": {"terminology": ""}},
        {"has_code": {"terminology": "SNOMED-CT", "code": ""}},
        {"has_code": {"terminology": "SNOMED-CT", "code": 44054006}},
        {"within_days": {"field": "entry_time"}},
        {"within_days": {"days": 7}},
        {"within_days": {"field": "time_committed", "days": 7}},
        {"within_days": {"field": "entry_time", "days": 0}},
        {"within_days": {"field": "entry_time", "days": -7}},
        {"within_days": {"field": "entry_time", "days": 1.5}},
        {"within_days": {"field": "entry_time", "days": "7"}},
        {"within_days": {"field": "entry_time", "days": "$other_setting"}},
        {"within_days": {"field": "entry_time", "days": True}},
        {"within_days": {"field": "entry_time", "days": 30.0}},
    ],
    ids=lambda c: json.dumps(c),
)
def test_condition_forms_that_fail(condition: Any) -> None:
    document = with_condition(condition)
    document["settings"] = {"recent_days": 30, "episode_window_days": 14}
    problems = problems_of(document)
    assert all("rules[0].when" in problem for problem in problems)
