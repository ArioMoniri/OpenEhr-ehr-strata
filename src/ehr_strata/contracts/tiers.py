"""Tier assignment and the rule file contract.

The models are the contract of ``docs/SPEC.md`` section 7 (see also section 6
and ADR-0013). The rule file itself is data (``rules/tier_model.yaml``); this
module only says what a well-formed rule document is. Nothing here evaluates
a rule.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from functools import cache
from importlib import resources
from typing import Any, Literal, Self, get_args

# jsonschema ships no type information; the stub package would be a second
# dependency, so its validator is treated as Any here.
import jsonschema  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator

from ehr_strata.contracts.records import ensure_aware

Tier = Literal[0, 1, 2]
Band = Literal["current", "past"]

RULE_SCHEMA_RESOURCE = "tier_model.schema.json"
# The same pattern is in the schema; a contract test keeps the two in step.
# Python's "$" also matches before a final newline, so in Python the schema
# pattern is advisory: the checks here match the whole string instead.
RULE_ID_PATTERN = r"^[A-Z][A-Z0-9_-]*$"
_RULE_ID = re.compile(RULE_ID_PATTERN.removeprefix("^").removesuffix("$"))
_SETTING_REFERENCES = {
    "$recent_days": "recent_days",
    "$episode_window_days": "episode_window_days",
}


class OverrideRef(BaseModel, frozen=True, extra="forbid"):
    """Reference to the clinician override that changed an assignment."""

    override_id: str = Field(min_length=1)
    author: str = Field(min_length=1)
    time: datetime
    reason: str = Field(min_length=1)

    _aware = field_validator("time")(ensure_aware)


class TierAssignment(BaseModel, frozen=True, extra="forbid"):
    """The tiers one record belongs to at one reference instant."""

    record_id: str = Field(min_length=1)
    tiers: frozenset[Tier]
    """Membership is a set; empty means unassigned."""
    band: Band | None
    """Set if and only if tier 0 is a member (ADR-0013)."""
    rules_fired: tuple[str, ...]
    """Rule IDs from the rule file, in the order they fired.

    May be empty only when the record is unassigned or an override decided
    the assignment. An unassigned record may still name the rule that left
    it unassigned, so that it can be reported.
    """
    rules_version: str = Field(min_length=1)
    as_of: datetime
    override: OverrideRef | None

    _aware = field_validator("as_of")(ensure_aware)

    @field_validator("tiers", mode="before")
    @classmethod
    def _only_tiers(cls, value: object) -> object:
        # Lax validation would take True as tier 1 (True == 1 in Python). The
        # members are checked here for every kind of iterable, including ones
        # that can be read only once.
        if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, Iterable):
            return value
        members = list(value)
        for member in members:
            if isinstance(member, bool) or (isinstance(member, float) and not member.is_integer()):
                raise ValueError(f"tiers must be the integers 0, 1 or 2, not {member!r}")
        return members

    @field_validator("rules_fired")
    @classmethod
    def _rule_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        malformed = [rule_id for rule_id in value if not _RULE_ID.fullmatch(rule_id)]
        if malformed:
            raise ValueError(f"rules_fired has entries that are not rule ids: {malformed!r}")
        if len(set(value)) != len(value):
            raise ValueError("rules_fired names the same rule more than once")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if 0 in self.tiers and self.band is None:
            raise ValueError("band is required when tier 0 is a member")
        if 0 not in self.tiers and self.band is not None:
            raise ValueError("band is only allowed when tier 0 is a member")
        if self.tiers and self.override is None and not self.rules_fired:
            raise ValueError("rules_fired is empty but tiers were assigned without an override")
        return self

    @field_serializer("tiers", when_used="json")
    def _tiers_in_order(self, value: frozenset[Tier]) -> list[Tier]:
        # A set has no order; a fixed one keeps stored JSON and diffs stable.
        return sorted(value)


def combine_bands(bands: Iterable[Band]) -> Band | None:
    """Combine the bands of the tier 0 rules that fired for one record.

    Every rule that assigns tier 0 states a band. When several fire, the
    record is ``current`` if any of them says ``current``, otherwise ``past``.
    With no tier 0 rule there is no band. The result does not depend on the
    order of ``bands`` or on how often a band occurs.

    Raises:
        ValueError: if an element is not a band.
    """
    seen = set(bands)
    unknown = seen - set(get_args(Band))
    if unknown:
        raise ValueError(f"not a band: {sorted(map(repr, unknown))}")
    if "current" in seen:
        return "current"
    return "past" if seen else None


class RuleDocumentError(ValueError):
    """A rule document is not well formed.

    Attributes:
        problems: every problem found, one string each, sorted. Each starts
            with the place in the document it refers to.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        """Build the error from the list of problems."""
        self.problems: tuple[str, ...] = tuple(problems)
        count = len(self.problems)
        noun = "problem" if count == 1 else "problems"
        listing = "\n".join(f"  - {problem}" for problem in self.problems)
        super().__init__(f"rule document has {count} {noun}:\n{listing}")


@cache
def _schema_text() -> str:
    resource = resources.files("ehr_strata.contracts").joinpath(RULE_SCHEMA_RESOURCE)
    return resource.read_text(encoding="utf-8")


@cache
def _validator() -> Any:
    return jsonschema.Draft202012Validator(json.loads(_schema_text()))


def load_rule_schema() -> dict[str, Any]:
    """Return the JSON Schema (draft 2020-12) of the tier rule file.

    The schema ships inside the package, so this works from an installed
    wheel. ``rules/tier_model.schema.json`` in the repository is an identical
    copy for editors and reviewers. Each call returns a new dictionary.
    """
    schema: dict[str, Any] = json.loads(_schema_text())
    return schema


def _location(path: Sequence[str | int]) -> str:
    text = ""
    for step in path:
        if isinstance(step, int):
            text += f"[{step}]"
        else:
            text += f".{step}" if text else step
    return text or "(document)"


def _rules(document: Any) -> Iterator[tuple[int, Mapping[str, Any]]]:
    """Yield (index, rule) for every rule that is at least a mapping."""
    rules = document.get("rules") if isinstance(document, Mapping) else None
    if isinstance(rules, list):
        for index, rule in enumerate(rules):
            if isinstance(rule, Mapping):
                yield index, rule


def _rule_id_problems(document: Any) -> Iterator[str]:
    """Report ids the Python pattern match lets through wrongly, and duplicates."""
    first_seen: dict[str, int] = {}
    for index, rule in _rules(document):
        rule_id = rule.get("id")
        if not isinstance(rule_id, str):
            continue
        here = _location(("rules", index, "id"))
        if not _RULE_ID.fullmatch(rule_id):
            if re.search(RULE_ID_PATTERN, rule_id):
                # Otherwise the schema has reported it already.
                yield f"{here}: {rule_id!r} does not match {RULE_ID_PATTERN!r}"
        elif rule_id in first_seen:
            first = _location(("rules", first_seen[rule_id]))
            yield f"{here}: duplicate rule id {rule_id!r} (first used at {first})"
        else:
            first_seen[rule_id] = index


def _integral_float(value: object, path: tuple[str | int, ...]) -> Iterator[str]:
    # JSON Schema counts 1.0 as an integer. A float that is not integral is
    # reported by the schema, so only the integral ones are reported here.
    if isinstance(value, float) and value.is_integer():
        yield f"{_location(path)}: {value!r} is a float; an integer is required"


def _within_days(
    node: Any, path: tuple[str | int, ...]
) -> Iterator[tuple[tuple[str | int, ...], Any]]:
    """Yield (path, value) of every ``within_days.days`` under ``node``."""
    if isinstance(node, list):
        for index, child in enumerate(node):
            yield from _within_days(child, (*path, index))
    elif isinstance(node, Mapping):
        for key, child in node.items():
            if key == "within_days" and isinstance(child, Mapping):
                yield (*path, key, "days"), child.get("days")
            else:
                yield from _within_days(child, (*path, key))


def _float_integers(document: Any) -> Iterator[str]:
    settings = document.get("settings") if isinstance(document, Mapping) else None
    if isinstance(settings, Mapping):
        for name in _SETTING_REFERENCES.values():
            yield from _integral_float(settings.get(name), ("settings", name))
    for index, rule in _rules(document):
        assign = rule.get("assign")
        if isinstance(assign, list):
            for position, tier in enumerate(assign):
                yield from _integral_float(tier, ("rules", index, "assign", position))
        for path, days in _within_days(rule.get("when"), ("rules", index, "when")):
            yield from _integral_float(days, path)


def _missing_settings(document: Any) -> Iterator[str]:
    settings = document.get("settings") if isinstance(document, Mapping) else None
    defined = settings.keys() if isinstance(settings, Mapping) else set()
    for index, rule in _rules(document):
        for path, days in _within_days(rule.get("when"), ("rules", index, "when")):
            name = _SETTING_REFERENCES.get(days) if isinstance(days, str) else None
            if name is not None and name not in defined:
                yield f"{_location(path)}: {days!r} is used but settings.{name} is not defined"


def _message(error: Any) -> str:
    # The schema forbids `band` with a subschema nothing can satisfy, whose
    # own message ("should not be valid under {}") says nothing to an author.
    schema_path = list(error.absolute_schema_path)
    if schema_path[-4:] == ["else", "properties", "band", "not"]:
        return "band is only allowed on a rule that assigns tier 0"
    message: str = error.message
    return message


def validate_rule_document(doc: dict[str, Any]) -> None:
    """Check that ``doc`` is a well-formed tier rule document.

    ``doc`` is the parsed content of a rule file. It is checked against the
    schema returned by :func:`load_rule_schema` and against four rules the
    schema cannot express, or cannot express reliably in Python:

    - rule ids are unique;
    - a rule id matches the id pattern as a whole string (the schema pattern
      alone would accept an id that ends in a newline);
    - where an integer is meant (``assign``, ``days``, the settings), a float
      such as ``1.0`` is rejected;
    - a setting that a condition refers to (``"$recent_days"``) is defined
      under ``settings``.

    The document is not modified and no rule is evaluated.

    Raises:
        RuleDocumentError: if anything is wrong. ``problems`` lists every
            problem found, not only the first.
    """
    problems = {
        f"{_location(tuple(error.absolute_path))}: {_message(error)}"
        for error in _validator().iter_errors(doc)
    }
    problems.update(_rule_id_problems(doc))
    problems.update(_float_integers(doc))
    problems.update(_missing_settings(doc))
    if problems:
        raise RuleDocumentError(sorted(problems))
