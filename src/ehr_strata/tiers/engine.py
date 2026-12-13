"""The tier rules engine: a rule document compiled once, evaluated purely.

``RuleSet.from_document`` turns a validated rule document (the vocabulary of
ADR-0015) into immutable values. ``assign`` evaluates them for one record at
one reference instant. Nothing in this module reads a clock, the environment
or a file, and nothing is cached between calls: the result is a function of
the arguments alone (invariant I6, ADR-0013).

What each predicate means is recorded in ADR-0016. The tier rules themselves
are data in ``rules/tier_model.yaml``, and so is every archetype ID and
at-code: this module contains none. ``resolved`` reads one qualifier key,
``resolution_date``, because the rule vocabulary has no way to say "the
qualifier is present".

Clinician overrides are applied last, by ``apply_override`` of
``ehr_strata.tiers.overrides`` (ADR-0019).

Building a rule set makes two checks beyond the form of the document
(ADR-0016, amendment of 2026-12-13): every archetype pattern a rule names is
covered by ``known_archetypes`` or named by a Tier 2 rule, and no rule outside
Tier 2 can match a record that a Tier 2 rule matches.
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
    RuleDocumentError,
    Tier,
    TierAssignment,
    combine_bands,
    validate_rule_document,
)
from ehr_strata.tiers.overrides import EMPTY, OverrideSet, apply_override

# Qualifier key the flattener emits for the resolution date (ADR-0016).
QUALIFIER_RESOLUTION_DATE = "resolution_date"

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
class ContainsArchetype:
    """Some ID in the record's ``contained_archetypes`` matches ``pattern``."""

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
    """Whether the entry's archetype matches no pattern of ``known_archetypes`` equals ``value``."""

    value: bool


Condition = (
    All
    | AnyOf
    | Not
    | RmTypeIs
    | ArchetypeMatches
    | ContainsArchetype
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


def _covers(general: str, specific: str) -> bool:
    """Say whether every archetype ID ``specific`` matches is matched by ``general``.

    Both are archetype patterns. ``specific`` is read as text, its ``*`` a
    character that only a ``*`` of ``general`` can match, since only that
    stands for every run of characters. The answer is never wrong when it is
    yes; it can be no for a pattern that a cleverer comparison would accept,
    and the author then writes the pattern more plainly.
    """
    return _archetype_regex(general).fullmatch(specific) is not None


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
    """The ``known_archetypes`` of the rule file, sorted; empty without one.
    An entry whose archetype matches none of them is an unknown archetype.
    Naming an archetype in a rule does not make it known."""
    _known: tuple[re.Pattern[str], ...] = field(compare=False, repr=False)

    @classmethod
    def from_document(cls, document: dict[str, Any]) -> RuleSet:
        """Validate and compile a parsed rule document.

        The document is not modified and not kept: changing it afterwards
        does not change the rule set.

        Two checks are made on the compiled rules as well (ADR-0016):

        - every ``archetype`` pattern in a rule is covered by a pattern of
          ``known_archetypes`` or by an ``archetype`` pattern of a rule that
          assigns tier 2;
        - a rule that assigns tier 2 assigns no other tier, and the condition
          of every rule that assigns tier 0 or 1 excludes the condition of
          every rule that assigns tier 2, by its form (see ``_excludes``). A
          record a Tier 2 rule matches is therefore in Tier 2 only, whatever
          the rule file.

        Raises:
            RuleDocumentError: if ``validate_rule_document`` rejects it, or if
                a check above fails. ``problems`` lists every failure.
        """
        validate_rule_document(document)
        raw = document.get("settings", {})
        settings = Settings(
            recent_days=raw.get("recent_days"),
            episode_window_days=raw.get("episode_window_days"),
        )
        rules = tuple(_compile_rule(rule, settings) for rule in document["rules"])
        patterns = sorted(set(document.get("known_archetypes", ())))
        problems = sorted({*_coverage_problems(rules, patterns), *_tier_2_problems(rules)})
        if problems:
            raise RuleDocumentError(problems)
        return cls(
            version=document["version"],
            settings=settings,
            rules=rules,
            known_archetypes=tuple(patterns),
            _known=tuple(_archetype_regex(pattern) for pattern in patterns),
        )

    def knows(self, archetype_id: str) -> bool:
        """Say whether ``archetype_id`` matches a pattern of ``known_archetypes``."""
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
        case "contains_archetype":
            return ContainsArchetype(value, _archetype_regex(value))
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


def _archetype_patterns(condition: Condition) -> Iterator[str]:
    for leaf in _leaves(condition):
        if isinstance(leaf, ArchetypeMatches):
            yield leaf.pattern


# --- Checks on a compiled rule set -------------------------------------------


def _coverage_problems(rules: tuple[Rule, ...], known: list[str]) -> Iterator[str]:
    """Report archetype patterns that neither the known list nor a Tier 2 rule covers.

    A rule that names an entry archetype the known list does not cover would
    test entries that the composition and unknown-archetype rules treat as
    unknown. Patterns of Tier 2 rules count as covering: their records are in
    Tier 2 only, and every other rule may name them in its exclusion.
    """
    covering = [
        *known,
        *(
            pattern
            for rule in rules
            if 2 in rule.tiers
            for pattern in _archetype_patterns(rule.when)
        ),
    ]
    for index, rule in enumerate(rules):
        for pattern in sorted(set(_archetype_patterns(rule.when))):
            if not any(_covers(general, pattern) for general in covering):
                yield (
                    f"rules[{index}].when: archetype pattern {pattern!r} is not covered by "
                    "known_archetypes and is named by no rule that assigns tier 2; add it "
                    "to known_archetypes"
                )


def _tier_2_problems(rules: tuple[Rule, ...]) -> Iterator[str]:
    """Report every way a record matched by a Tier 2 rule could reach another tier."""
    tier_2 = [rule for rule in rules if 2 in rule.tiers]
    for index, rule in enumerate(rules):
        if 2 in rule.tiers:
            if len(rule.tiers) > 1:
                yield (
                    f"rules[{index}].assign: a rule that assigns tier 2 must assign no other "
                    "tier (Tier 2 is kept apart, invariant I4)"
                )
        elif rule.tiers:
            open_to = [other.id for other in tier_2 if not _excludes(rule.when, other.when)]
            if open_to:
                yield (
                    f"rules[{index}].when: does not exclude the condition of Tier 2 rule "
                    f"{', '.join(open_to)}; a rule that assigns tier 0 or 1 must contain "
                    "the negation of the condition of every Tier 2 rule"
                )


def _implies(a: Condition, b: Condition) -> bool:
    """Say whether ``a`` implies ``b`` for every record, as far as their form shows.

    Sound, not complete: True only when it holds for every record, rule set
    and ``as_of``; False also for some implications that hold. Equal
    conditions imply each other; an archetype pattern implies a pattern that
    covers it; the combinators are taken apart in every way that keeps the
    answer sound.
    """
    if a == b:
        return True
    match a, b:
        case ArchetypeMatches(pattern=p), ArchetypeMatches(pattern=q):
            if _covers(q, p):
                return True
        case ContainsArchetype(pattern=p), ContainsArchetype(pattern=q):
            if _covers(q, p):
                return True
        case Not(x), Not(y):
            if _implies(y, x):
                return True
    if isinstance(b, AnyOf) and any(_implies(a, child) for child in b.conditions):
        return True
    if isinstance(b, All) and all(_implies(a, child) for child in b.conditions):
        return True
    if isinstance(a, AnyOf) and all(_implies(child, b) for child in a.conditions):
        return True
    if isinstance(a, All) and any(_implies(child, b) for child in a.conditions):
        return True
    return isinstance(b, Not) and _excludes(a, b.condition)


def _excludes(a: Condition, b: Condition) -> bool:
    """Say whether ``a`` implies that ``b`` is false, as far as their form shows.

    Sound, not complete, like ``_implies``. The exclusion must be written: a
    ``not`` whose condition the excluded one implies, reached through ``all``
    on the way down and through every branch of an ``any``. Two leaves that
    cannot both hold, such as ``subject_is_relative: false`` against
    ``subject_is_relative: true``, are not recognised as exclusive.
    """
    if isinstance(a, All) and any(_excludes(child, b) for child in a.conditions):
        return True
    if isinstance(a, AnyOf) and all(_excludes(child, b) for child in a.conditions):
        return True
    if isinstance(b, AnyOf) and all(_excludes(a, child) for child in b.conditions):
        return True
    if isinstance(b, All) and any(_excludes(a, child) for child in b.conditions):
        return True
    if isinstance(a, Not) and _implies(b, a.condition):
        return True
    return isinstance(b, Not) and _implies(a, b.condition)


# --- Evaluation --------------------------------------------------------------


def is_resolved(record: CanonicalRecord) -> bool:
    """Say whether ``record`` carries a resolution date (ADR-0016).

    True when ``qualifiers["resolution_date"]`` is present and is more than
    white space. The value is not parsed and not compared with any instant: a
    recorded resolution marks the problem as resolved whenever it is dated.
    Other signs that a problem is over, such as an Inactive qualifier, are
    coded values and are tested in the rule file with ``qualifier``.
    """
    return bool(record.qualifiers.get(QUALIFIER_RESOLUTION_DATE, "").strip())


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
        case ContainsArchetype(regex=regex):
            return any(regex.fullmatch(contained) for contained in record.contained_archetypes)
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

    Overrides are applied last (ADR-0019). When ``overrides`` has one for the
    record's entry, its tiers and band replace those of the rules and
    ``override`` names who made it, when and why; ``rules_fired`` still lists
    the rules that fired, so what the rules would have said stays visible.

    Args:
        record: the canonical record of one ENTRY.
        rules: a rule set from :func:`ehr_strata.tiers.load_rules`.
        as_of: the reference instant recency is measured against (ADR-0013).
            Must be timezone-aware.
        overrides: clinician overrides, from
            :func:`ehr_strata.tiers.load_overrides`; none by default.

    Raises:
        ValueError: if ``as_of`` has no UTC offset.
        OverrideConflictError: if the rules put the record in Tier 2 and its
            override would take it out (a ``ValueError``).
        OverrideMismatchError: if the override records an archetype ID and
            the entry at its path has another one (a ``ValueError``).
    """
    ensure_aware(as_of)
    fired = [rule for rule in rules.rules if _holds(rule.when, record, rules, as_of)]
    result = TierAssignment(
        record_id=record.record_id,
        tiers=frozenset(tier for rule in fired for tier in rule.tiers),
        band=combine_bands(rule.band for rule in fired if rule.band is not None),
        rules_fired=tuple(rule.id for rule in fired),
        rules_version=rules.version,
        as_of=as_of,
        override=None,
    )
    override = overrides.get(record)
    return result if override is None else apply_override(record, result, override)
