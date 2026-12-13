"""The tier rules engine: a rule document compiled once, evaluated purely.

``RuleSet.from_document`` turns a validated rule document (the vocabulary of
ADR-0015) into immutable values. ``assign`` evaluates them for one record at
one reference instant. Nothing in this module reads a clock, the environment
or a file, and nothing is cached between calls: the result is a function of
the arguments alone (invariant I6, ADR-0013).

What each predicate means is recorded in ADR-0016. The tier rules themselves
are data in ``rules/tier_model.yaml``; the only clinical knowledge in this
module is how ``resolved`` is read from a record's qualifiers, which the rule
vocabulary cannot express.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, assert_never, cast

from ehr_strata.contracts.records import CanonicalRecord, ensure_aware
from ehr_strata.contracts.tiers import (
    Band,
    Tier,
    TierAssignment,
    combine_bands,
    validate_rule_document,
)

# Qualifier keys the flattener emits (ADR-0016). ``resolved`` reads two of them.
QUALIFIER_ACTIVE = "active"
QUALIFIER_RESOLUTION_DATE = "resolution_date"
# CLUSTER.problem_qualifier.v2, element at0003 "Active/Inactive?": the value
# at0027 is "Inactive". Read from the ADL at CKM-mirror commit 1801d13.
INACTIVE_CODE = "at0027"

TimeField = Literal["entry_time", "composition_start"]


# --- Conditions --------------------------------------------------------------
#
# One frozen class per key of the condition language. They hold no behaviour;
# ``_holds`` is the single place a condition is evaluated.


@dataclass(frozen=True, slots=True)
class All:
    """True when every condition is true."""

    conditions: tuple[Condition, ...]


@dataclass(frozen=True, slots=True)
class AnyOf:
    """True when at least one condition is true."""

    conditions: tuple[Condition, ...]


@dataclass(frozen=True, slots=True)
class Not:
    """True when the condition is false."""

    condition: Condition


@dataclass(frozen=True, slots=True)
class RmTypeIs:
    """The record's ``rm_type`` equals ``value``."""

    value: str


@dataclass(frozen=True, slots=True)
class ArchetypeMatches:
    """The entry's archetype ID matches ``pattern``; ``*`` is the only wildcard."""

    pattern: str
    regex: re.Pattern[str] = field(compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class CompositionCategoryIs:
    """The record's ``composition_category`` equals ``value``."""

    value: str


@dataclass(frozen=True, slots=True)
class SubjectIsRelative:
    """The record's ``subject_is_relative`` equals ``value``."""

    value: bool


@dataclass(frozen=True, slots=True)
class QualifierIn:
    """The record has the qualifier ``name`` with one of ``values``."""

    name: str
    values: frozenset[str]


@dataclass(frozen=True, slots=True)
class HasCode:
    """The record carries a code of ``terminology``; with ``code``, that code."""

    terminology: str
    code: str | None


@dataclass(frozen=True, slots=True)
class WithinDays:
    """The named time is present and at most ``days`` days before ``as_of``."""

    time_field: TimeField
    days: int


@dataclass(frozen=True, slots=True)
class Resolved:
    """Whether the record is marked as resolved equals ``value``."""

    value: bool


@dataclass(frozen=True, slots=True)
class UnknownArchetype:
    """Whether no rule of the rule set names the entry's archetype equals ``value``."""

    value: bool


Condition = (
    All
    | AnyOf
    | Not
    | RmTypeIs
    | ArchetypeMatches
    | CompositionCategoryIs
    | SubjectIsRelative
    | QualifierIn
    | HasCode
    | WithinDays
    | Resolved
    | UnknownArchetype
)


def _archetype_regex(pattern: str) -> re.Pattern[str]:
    """Compile an archetype pattern: literal text, with ``*`` for any run of characters."""
    # DOTALL so that "*" really is any run of characters; the pattern is used
    # with fullmatch, so it always covers the whole archetype ID.
    return re.compile(".*".join(re.escape(part) for part in pattern.split("*")), re.DOTALL)


# --- Rule set ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Settings:
    """The named day counts of a rule file; ``None`` where the file sets none."""

    recent_days: int | None = None
    episode_window_days: int | None = None


@dataclass(frozen=True, slots=True)
class Rule:
    """One compiled rule."""

    id: str
    description: str
    tiers: frozenset[Tier]
    """The tiers the rule adds (``assign`` in the rule file)."""
    band: Band | None
    """The Tier 0 band the rule votes for; set exactly when 0 is in ``tiers``."""
    report: bool
    """Whether the records it matches belong in the unassigned report."""
    when: Condition
    reads_as_of: bool
    """Whether the condition contains ``within_days``. Only such a rule can
    fire for one ``as_of`` and not for another."""


@dataclass(frozen=True, slots=True)
class RuleSet:
    """An immutable, validated and compiled rule file.

    Build one with :meth:`from_document` or :func:`ehr_strata.tiers.load_rules`,
    not by hand: the constructor checks nothing.
    """

    version: str
    settings: Settings
    rules: tuple[Rule, ...]
    """In the order of the rule file."""
    known_archetypes: tuple[str, ...]
    """Every archetype pattern named anywhere in the rule set, sorted. An
    entry whose archetype matches none of them is an unknown archetype."""
    _known: tuple[re.Pattern[str], ...] = field(compare=False, repr=False)

    @classmethod
    def from_document(cls, document: dict[str, Any]) -> RuleSet:
        """Validate and compile a parsed rule document.

        The document is not modified and not kept: changing it afterwards
        does not change the rule set.

        Raises:
            RuleDocumentError: if ``validate_rule_document`` rejects it.
        """
        validate_rule_document(document)
        raw = document.get("settings", {})
        settings = Settings(
            recent_days=raw.get("recent_days"),
            episode_window_days=raw.get("episode_window_days"),
        )
        rules = tuple(_compile_rule(rule, settings) for rule in document["rules"])
        patterns = sorted({leaf.pattern for rule in rules for leaf in _archetype_leaves(rule.when)})
        return cls(
            version=document["version"],
            settings=settings,
            rules=rules,
            known_archetypes=tuple(patterns),
            _known=tuple(_archetype_regex(pattern) for pattern in patterns),
        )

    def knows(self, archetype_id: str) -> bool:
        """Say whether some rule of the set names ``archetype_id``."""
        return any(regex.fullmatch(archetype_id) for regex in self._known)


def _compile_rule(rule: Mapping[str, Any], settings: Settings) -> Rule:
    when = _compile(rule["when"], settings)
    return Rule(
        id=rule["id"],
        description=rule["description"],
        tiers=frozenset(rule["assign"]),
        band=rule.get("band"),
        report=rule.get("report", False),
        when=when,
        reads_as_of=any(isinstance(leaf, WithinDays) for leaf in _leaves(when)),
    )


def _days(value: int | str, settings: Settings) -> int:
    if isinstance(value, int):
        return value
    # A "$name" reference. Validation has checked that the setting is defined.
    return cast(int, getattr(settings, value.removeprefix("$")))


def _compile(condition: Mapping[str, Any], settings: Settings) -> Condition:
    """Compile one condition of a validated document; it has exactly one key."""
    ((key, value),) = condition.items()
    match key:
        case "all":
            return All(tuple(_compile(child, settings) for child in value))
        case "any":
            return AnyOf(tuple(_compile(child, settings) for child in value))
        case "not":
            return Not(_compile(value, settings))
        case "rm_type":
            return RmTypeIs(value)
        case "archetype":
            return ArchetypeMatches(value, _archetype_regex(value))
        case "composition_category":
            return CompositionCategoryIs(value)
        case "subject_is_relative":
            return SubjectIsRelative(value)
        case "qualifier":
            return QualifierIn(value["name"], frozenset(value["in"]))
        case "has_code":
            return HasCode(value["terminology"], value.get("code"))
        case "within_days":
            return WithinDays(value["field"], _days(value["days"], settings))
        case "resolved":
            return Resolved(value)
        case _:
            # The schema is closed, so this is the one key left.
            return UnknownArchetype(value)


def _leaves(condition: Condition) -> Iterator[Condition]:
    """Yield every leaf predicate under ``condition``."""
    match condition:
        case All(conditions) | AnyOf(conditions):
            for child in conditions:
                yield from _leaves(child)
        case Not(child):
            yield from _leaves(child)
        case _:
            yield condition


def _archetype_leaves(condition: Condition) -> Iterator[ArchetypeMatches]:
    for leaf in _leaves(condition):
        if isinstance(leaf, ArchetypeMatches):
            yield leaf


# --- Evaluation --------------------------------------------------------------


def is_resolved(record: CanonicalRecord) -> bool:
    """Say whether ``record`` is marked as resolved (ADR-0016).

    True when the qualifiers carry a non-empty ``resolution_date``
    (``EVALUATION.problem_diagnosis.v1`` at0030) or ``active`` is Inactive
    (``CLUSTER.problem_qualifier.v2`` at0027). The date is not parsed and not
    compared with any instant: a recorded resolution marks the problem as
    resolved whenever it is dated.
    """
    qualifiers = record.qualifiers
    return bool(qualifiers.get(QUALIFIER_RESOLUTION_DATE)) or (
        qualifiers.get(QUALIFIER_ACTIVE) == INACTIVE_CODE
    )


def _within(moment: datetime | None, days: int, as_of: datetime) -> bool:
    # Both are timezone-aware, so this compares instants. A time after as_of
    # is not "before as_of" at all and therefore inside every window. The
    # comparison is written without subtracting a timedelta from as_of, which
    # would overflow near the lower end of the datetime range.
    return moment is not None and as_of - moment <= timedelta(days=days)


def _holds(condition: Condition, record: CanonicalRecord, rules: RuleSet, as_of: datetime) -> bool:
    match condition:
        case All(conditions):
            return all(_holds(child, record, rules, as_of) for child in conditions)
        case AnyOf(conditions):
            return any(_holds(child, record, rules, as_of) for child in conditions)
        case Not(child):
            return not _holds(child, record, rules, as_of)
        case RmTypeIs(value):
            return record.rm_type == value
        case ArchetypeMatches(regex=regex):
            return regex.fullmatch(record.provenance.archetype_node_id) is not None
        case CompositionCategoryIs(value):
            return record.composition_category == value
        case SubjectIsRelative(value):
            return record.subject_is_relative == value
        case QualifierIn(name, values):
            return record.qualifiers.get(name) in values
        case HasCode(terminology, code):
            return any(
                coded.terminology == terminology and (code is None or coded.code == code)
                for coded in record.codes
            )
        case WithinDays(time_field, days):
            return _within(getattr(record, time_field), days, as_of)
        case Resolved(value):
            return is_resolved(record) == value
        case UnknownArchetype(value):
            return (not rules.knows(record.provenance.archetype_node_id)) == value
        case _:  # pragma: no cover
            assert_never(condition)


# --- Overrides (placeholder) --------------------------------------------------


@dataclass(frozen=True, slots=True)
class OverrideSet:
    """Clinician overrides to apply after the rules. Not implemented yet.

    Issue 18 gives this type its content and makes ``assign`` apply it. Until
    then it is empty, and ``assign`` accepts it only so that its signature is
    already the one of SPEC section 7.
    """


EMPTY = OverrideSet()
"""The override set with no overrides."""


def assign(
    record: CanonicalRecord,
    rules: RuleSet,
    as_of: datetime,
    overrides: OverrideSet = EMPTY,
) -> TierAssignment:
    """Return the tiers ``record`` belongs to at the instant ``as_of``.

    Pure and total: the result depends only on the arguments, and every valid
    record gets an assignment. Every rule is evaluated. The tiers are the
    union of what the rules that fired assign; the band is
    ``combine_bands`` over the bands of those rules; ``rules_fired`` lists
    their ids in the order of the rule file. A record for which no rule
    assigns a tier is returned with an empty tier set, never dropped; it still
    names any reporting rule that matched it.

    The outcome does not depend on the order of the rules, only the order of
    ``rules_fired`` does.

    Args:
        record: the canonical record of one ENTRY.
        rules: a rule set from :func:`ehr_strata.tiers.load_rules`.
        as_of: the reference instant recency is measured against (ADR-0013).
            Must be timezone-aware.
        overrides: ignored until issue 18; ``override`` in the result is
            always ``None``.

    Raises:
        ValueError: if ``as_of`` has no UTC offset.
    """
    ensure_aware(as_of)
    fired = [rule for rule in rules.rules if _holds(rule.when, record, rules, as_of)]
    return TierAssignment(
        record_id=record.record_id,
        tiers=frozenset(tier for rule in fired for tier in rule.tiers),
        band=combine_bands(rule.band for rule in fired if rule.band is not None),
        rules_fired=tuple(rule.id for rule in fired),
        rules_version=rules.version,
        as_of=as_of,
        override=None,
    )
