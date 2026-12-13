"""Tier assignment and the rule file contract.

The models are the contract of ``docs/SPEC.md`` section 7 (see also section 6
and ADR-0013). The rule file itself is data (``rules/tier_model.yaml``); this
module only says what a well-formed rule document is. Nothing here evaluates
a rule.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from functools import cache
from importlib import resources
from typing import Any, Literal, Self

# jsonschema ships no type information; the stub package would be a second
# dependency, so its validator is treated as Any here.
import jsonschema  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator

from ehr_strata.contracts.records import ensure_aware

Tier = Literal[0, 1, 2]
Band = Literal["current", "past"]

RULE_SCHEMA_RESOURCE = "tier_model.schema.json"
# The same pattern is in the schema; a contract test keeps the two in step.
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
    def _no_booleans(cls, value: object) -> object:
        # True == 1 in Python, so it would pass as tier 1 and serialise as "true".
        if isinstance(value, (set, frozenset, list, tuple)) and any(
            isinstance(item, bool) for item in value
        ):
            raise ValueError("tiers must be the integers 0, 1 or 2, not booleans")
        return value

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


def _duplicate_ids(document: Any) -> Iterator[str]:
    rules = document.get("rules") if isinstance(document, Mapping) else None
    if not isinstance(rules, list):
        return
    first_seen: dict[str, int] = {}
    for index, rule in enumerate(rules):
        rule_id = rule.get("id") if isinstance(rule, Mapping) else None
        if not isinstance(rule_id, str):
            continue
        if rule_id in first_seen:
            first = _location(("rules", first_seen[rule_id]))
            here = _location(("rules", index, "id"))
            yield f"{here}: duplicate rule id {rule_id!r} (first used at {first})"
        else:
            first_seen[rule_id] = index


def _setting_references(node: Any, path: tuple[str | int, ...]) -> Iterator[tuple[str, str]]:
    """Yield (location, reference) for every ``$setting`` used under ``node``."""
    if isinstance(node, list):
        for index, child in enumerate(node):
            yield from _setting_references(child, (*path, index))
    elif isinstance(node, Mapping):
        for key, child in node.items():
            if key == "within_days" and isinstance(child, Mapping):
                days = child.get("days")
                if isinstance(days, str) and days in _SETTING_REFERENCES:
                    yield _location((*path, key, "days")), days
            else:
                yield from _setting_references(child, (*path, key))


def _missing_settings(document: Any) -> Iterator[str]:
    rules = document.get("rules") if isinstance(document, Mapping) else None
    if not isinstance(rules, list):
        return
    settings = document.get("settings")
    defined = settings.keys() if isinstance(settings, Mapping) else set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, Mapping):
            continue
        for location, reference in _setting_references(rule.get("when"), ("rules", index, "when")):
            name = _SETTING_REFERENCES[reference]
            if name not in defined:
                yield f"{location}: {reference!r} is used but settings.{name} is not defined"


def validate_rule_document(doc: dict[str, Any]) -> None:
    """Check that ``doc`` is a well-formed tier rule document.

    ``doc`` is the parsed content of a rule file. It is checked against the
    schema returned by :func:`load_rule_schema` and against two rules the
    schema cannot express: rule ids are unique, and a setting that a
    condition refers to (``"$recent_days"``) is defined under ``settings``.
    The document is not modified and no rule is evaluated.

    Raises:
        RuleDocumentError: if anything is wrong. ``problems`` lists every
            problem found, not only the first.
    """
    problems = {
        f"{_location(tuple(error.absolute_path))}: {error.message}"
        for error in _validator().iter_errors(doc)
    }
    problems.update(_duplicate_ids(doc))
    problems.update(_missing_settings(doc))
    if problems:
        raise RuleDocumentError(sorted(problems))
