"""Clinician overrides: a filing decision that replaces the rule result.

A clinician can pin one entry to a set of tiers. The override names the
entry by the versioned object ID of its composition (the UUID, without
``::system::version``) and the entry's archetype path, so it applies to every
version of the composition and to every record derived again in a rebuild.
It records who made it, when and why, and the assignment it produces still
names the rules that fired, so what the rules would have said stays visible.

Overrides live in a YAML file kept under version control, outside the index
and outside the CDR (ADR-0019). The index can therefore be dropped and
rebuilt without losing one (invariant I1).

An override is a decision about where a record is filed for retrieval. It is
not clinical advice and nothing in this module gives any.

Tier 2 is kept apart here as in the rules (invariant I4, ADR-0019): an
override that pins tier 2 pins tier 2 alone, and no override takes a record
out of Tier 2 when a rule put it there; ``apply_override`` refuses that with
``OverrideConflictError``.

The model, the set and ``apply_override`` are pure. Only ``load_overrides``
reads a file.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Self
from uuid import UUID

# PyYAML ships no type information; the stub package would be a second
# dependency, so the module is treated as Any here (as in the rule loader).
import yaml  # type: ignore[import-untyped]
from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from ehr_strata.contracts.records import CanonicalRecord, ensure_aware
from ehr_strata.contracts.tiers import Band, OverrideRef, Tier, TierAssignment
from ehr_strata.tiers._yaml import UniqueKeyLoader, structure_problem

OVERRIDE_FORMAT = 1
"""The value of ``format`` in an override file this module reads."""

_CANONICAL_UUID = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)

OverrideKey = tuple[UUID, str]
"""(versioned object ID, entry path): what an override is keyed on."""


class OverrideDocumentError(ValueError):
    """An override document or file is not well formed.

    Attributes:
        problems: every problem found, one string each, sorted. A problem
            about one entry starts with ``overrides[<index>] (<override_id>)``.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        """Build the error from the list of problems."""
        self.problems: tuple[str, ...] = tuple(sorted(problems))
        count = len(self.problems)
        noun = "problem" if count == 1 else "problems"
        listing = "\n".join(f"  - {problem}" for problem in self.problems)
        super().__init__(f"override document has {count} {noun}:\n{listing}")


class OverrideConflictError(ValueError):
    """An override would take a record out of Tier 2, where a rule put it.

    Tier 2 is readable only with the Tier 2 scope (rule 6, invariant I4).
    Moving a hereditary record out of it by an override would show it to
    callers without that scope, so the override is refused, never applied and
    never dropped silently (ADR-0019).
    """


class OverrideMismatchError(ValueError):
    """The entry at an override's path is not the entry the override was made for.

    An entry path is positional (``/items[0]``): in a new version of the
    composition another entry can stand where the overridden one stood. An
    override that records ``archetype_id`` is refused, not applied, when the
    record at its key has another archetype (ADR-0019).
    """


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be empty or only white space")
    return value


class Override(BaseModel, frozen=True, extra="forbid"):
    """One clinician override, as written in the override file.

    ``tiers`` replaces the tiers the rules give, ``band`` their band. The
    band is required when tier 0 is pinned and forbidden otherwise, as in
    ``TierAssignment``. Pinning tier 2 means tier 2 alone.
    """

    override_id: str = Field(min_length=1)
    versioned_object_id: UUID
    """The composition's versioned object ID, without ``::system::version``."""
    entry_path: str = Field(min_length=1)
    """The entry's archetype path in the composition; matched exactly."""
    archetype_id: str | None = None
    """Optional guard: the archetype ID of the entry the override was made for.
    When set, the override is refused for a record at its key whose
    ``provenance.archetype_node_id`` differs (``OverrideMismatchError``)."""
    tiers: frozenset[Tier]
    band: Band | None = None
    author: str = Field(min_length=1)
    """An identifier of the clinician, not a name (ADR-0019)."""
    time: datetime
    """When the override was made. Timezone-aware."""
    reason: str = Field(min_length=1)

    _aware = field_validator("time")(ensure_aware)
    _filled = field_validator("override_id", "author", "reason")(_not_blank)

    @field_validator("time", mode="before")
    @classmethod
    def _iso_time(cls, value: object) -> object:
        # Lax pydantic reads a number, or a string of digits, as a Unix
        # timestamp; YAML reads 20261130 as an integer. Neither is accepted.
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                pass
        raise ValueError(
            f"must be an ISO 8601 date and time with a UTC offset, such as "
            f"2026-11-30T14:00:00Z, not {value!r}"
        )

    @field_validator("versioned_object_id", mode="before")
    @classmethod
    def _canonical_uuid(cls, value: object) -> object:
        if isinstance(value, UUID):
            return value
        if isinstance(value, str) and "::" in value:
            raise ValueError(
                "give the versioned object ID alone, without '::system::version': "
                "an override applies to every version of the composition"
            )
        if isinstance(value, str) and _CANONICAL_UUID.fullmatch(value):
            return UUID(value.lower())
        raise ValueError(
            "must be a UUID in its canonical form, 8-4-4-4-12 hexadecimal digits with "
            f"hyphens and nothing else, not {value!r}"
        )

    @field_validator("archetype_id")
    @classmethod
    def _archetype_guard(cls, value: str | None) -> str | None:
        if value is not None and (not value or value != value.strip()):
            raise ValueError("must be an archetype ID without surrounding white space")
        return value

    @field_validator("entry_path")
    @classmethod
    def _exact_path(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("must not start or end with white space; it is matched exactly")
        return value

    @field_validator("tiers", mode="before")
    @classmethod
    def _only_tiers(cls, value: object) -> object:
        # Stricter than the lax default, which would take True for tier 1
        # and "1" for a set of one character.
        if not isinstance(value, (list, tuple, set, frozenset)):
            raise ValueError("must be a list of the integers 0, 1 or 2")
        for member in value:
            if type(member) is not int or member not in (0, 1, 2):
                raise ValueError(f"must be the integers 0, 1 or 2, not {member!r}")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if 2 in self.tiers and len(self.tiers) > 1:
            raise ValueError(
                "an override that pins tier 2 must pin tier 2 alone (Tier 2 is kept apart)"
            )
        if 0 in self.tiers and self.band is None:
            raise ValueError("band is required when tier 0 is pinned")
        if 0 not in self.tiers and self.band is not None:
            raise ValueError("band is only allowed when tier 0 is pinned")
        return self

    @property
    def key(self) -> OverrideKey:
        """The (versioned object ID, entry path) the override applies to."""
        return (self.versioned_object_id, self.entry_path)

    @property
    def ref(self) -> OverrideRef:
        """The reference the assignment carries: who, when and why."""
        return OverrideRef(
            override_id=self.override_id, author=self.author, time=self.time, reason=self.reason
        )


def _label(index: int, entry: object) -> str:
    override_id = entry.get("override_id") if isinstance(entry, Mapping) else None
    name = override_id if isinstance(override_id, str) and override_id.strip() else "?"
    return f"overrides[{index}] ({name})"


def _duplicate_problems(overrides: Sequence[Override]) -> Iterator[str]:
    by_key: dict[OverrideKey, int] = {}
    by_id: dict[str, int] = {}
    for index, item in enumerate(overrides):
        here = f"overrides[{index}] ({item.override_id})"
        if item.key in by_key:
            first = by_key[item.key]
            yield (
                f"{here}: overrides the same entry as overrides[{first}] "
                f"({overrides[first].override_id}); keep one override per entry"
            )
        else:
            by_key[item.key] = index
        if item.override_id in by_id:
            first_use = by_id[item.override_id]
            yield f"{here}: duplicate override_id (first used at overrides[{first_use}])"
        else:
            by_id[item.override_id] = index


def _record_key(record: CanonicalRecord) -> OverrideKey:
    # composition_uid is an OBJECT_VERSION_ID whose object id is a UUID
    # (checked by Provenance), so the part before the first "::" parses.
    object_id = record.provenance.composition_uid.split("::", 1)[0]
    return (UUID(object_id), record.provenance.entry_path)


@dataclass(frozen=True, slots=True)
class OverrideSet:
    """An immutable set of overrides, at most one per entry.

    Build one from a file with :func:`load_overrides`, from a parsed document
    with :meth:`from_document`, or directly from overrides. Two overrides for
    the same entry, or with the same ``override_id``, are refused: to change
    an override, edit it; the file's history keeps the earlier one.

    Raises:
        OverrideDocumentError: on a duplicate.
    """

    overrides: tuple[Override, ...] = ()
    """In the order of the file."""
    _by_key: Mapping[OverrideKey, Override] = field(
        init=False, compare=False, hash=False, repr=False
    )

    def __post_init__(self) -> None:
        """Check for duplicates and index the overrides by key."""
        problems = list(_duplicate_problems(self.overrides))
        if problems:
            raise OverrideDocumentError(problems)
        object.__setattr__(self, "_by_key", {item.key: item for item in self.overrides})

    @classmethod
    def from_document(cls, document: Any) -> OverrideSet:
        """Validate a parsed override document and build the set.

        The document is a mapping with ``format`` (``OVERRIDE_FORMAT``) and
        ``overrides``, a list of entries with the fields of
        :class:`Override`. It is not modified and not kept.

        Raises:
            OverrideDocumentError: listing every problem found. A problem with
                one entry names its index and its ``override_id``.
        """
        if not isinstance(document, Mapping):
            raise OverrideDocumentError(["(document): must be a mapping"])
        problems: list[str] = []
        unknown = sorted(str(key) for key in document if key not in ("format", "overrides"))
        if unknown:
            problems.append(f"(document): unknown keys {unknown}")
        fmt = document.get("format")
        if type(fmt) is not int or fmt != OVERRIDE_FORMAT:
            problems.append(f"format: must be the integer {OVERRIDE_FORMAT}, not {fmt!r}")
        entries = document.get("overrides")
        if not isinstance(entries, list):
            problems.append("overrides: must be a list")
            raise OverrideDocumentError(problems)
        parsed: list[Override] = []
        for index, entry in enumerate(entries):
            label = _label(index, entry)
            if not isinstance(entry, Mapping):
                problems.append(f"{label}: must be a mapping")
                continue
            try:
                parsed.append(Override.model_validate(dict(entry)))
            except ValidationError as error:
                for detail in error.errors(include_url=False):
                    where = ".".join(str(step) for step in detail["loc"]) or "(entry)"
                    problems.append(f"{label}: {where}: {detail['msg']}")
        if not problems:
            problems.extend(_duplicate_problems(parsed))
        if problems:
            raise OverrideDocumentError(problems)
        return cls(tuple(parsed))

    def __len__(self) -> int:
        """Return the number of overrides."""
        return len(self.overrides)

    def __iter__(self) -> Iterator[Override]:
        """Iterate over the overrides in the order of the file."""
        return iter(self.overrides)

    def get(self, record: CanonicalRecord) -> Override | None:
        """Return the override for ``record``'s entry, or ``None``.

        The record matches when the object ID of its ``composition_uid`` and
        its ``entry_path`` equal the override's key. The system ID and the
        version of the composition are not compared.
        """
        if not self._by_key:
            return None
        return self._by_key.get(_record_key(record))


EMPTY = OverrideSet()
"""The override set with no overrides."""


def apply_override(
    record: CanonicalRecord, result: TierAssignment, override: Override
) -> TierAssignment:
    """Replace the tiers and band of ``record``'s rule result with those of ``override``.

    ``rules_fired``, ``rules_version``, ``as_of`` and ``record_id`` are kept,
    so the assignment still says which rules fired; ``override`` names who
    made the override, when and why.

    Raises:
        OverrideMismatchError: if the override records an ``archetype_id``
            and the record's entry has another one. Checked first.
        OverrideConflictError: if the rules put the record in Tier 2 and the
            override pins anything other than tier 2 alone.
    """
    found = record.provenance.archetype_node_id
    if override.archetype_id is not None and override.archetype_id != found:
        raise OverrideMismatchError(
            f"override {override.override_id} was made for an entry of {override.archetype_id}, "
            f"but the entry at its path ({override.entry_path}) in composition "
            f"{record.provenance.composition_uid} is {found}; an entry path is positional, so "
            "another entry now stands there. The override is not applied: check it and "
            "change its entry_path or remove it (ADR-0019)"
        )
    if 2 in result.tiers and override.tiers != frozenset({2}):
        pinned = sorted(override.tiers)
        raise OverrideConflictError(
            f"override {override.override_id} would take record {result.record_id} out of "
            f"Tier 2 (it pins {pinned}); the rules put it in Tier 2 "
            f"(rules fired: {', '.join(result.rules_fired)}, rules version "
            f"{result.rules_version}). An override may not move a record out of Tier 2; "
            "remove the override or change the rule file (ADR-0019)"
        )
    return TierAssignment(
        record_id=result.record_id,
        tiers=override.tiers,
        band=override.band,
        rules_fired=result.rules_fired,
        rules_version=result.rules_version,
        as_of=result.as_of,
        override=override.ref,
    )


def load_overrides(path: str | os.PathLike[str]) -> OverrideSet:
    """Read and validate an override file.

    The file is YAML, read with the safe loader of the rule file
    (:func:`ehr_strata.tiers.load_rules`): plain data only, a key written
    twice in one mapping is refused, and so are an alias that refers to itself
    and aliases that expand to more than ``MAX_EXPANDED_VALUES`` values.
    A ``time`` must be an ISO 8601 date and time with a UTC offset
    (``2026-11-30T14:00:00Z``); a date alone, a time without an offset and a
    number are refused.

    Returns:
        The immutable override set. Each call reads the file again; nothing
        is cached.

    Raises:
        OverrideDocumentError: if the file is not UTF-8, is not YAML, has a
            duplicate key or a recursive alias, or is not a well-formed
            override document. ``problems`` lists what is wrong.
        OSError: if the file cannot be read (for example
            ``FileNotFoundError``).
    """
    source = os.fspath(path)
    data = Path(path).read_bytes()
    try:
        # The loader is a SafeLoader subclass: this is safe loading.
        document = yaml.load(data.decode("utf-8"), Loader=UniqueKeyLoader)
    except UnicodeDecodeError as error:
        raise OverrideDocumentError([f"{source}: not UTF-8 text: {error}"]) from error
    except yaml.YAMLError as error:
        detail = " ".join(str(error).split())
        raise OverrideDocumentError([f"{source}: not valid YAML: {detail}"]) from error
    problem = structure_problem(document)
    if problem is not None:
        raise OverrideDocumentError([f"{source}: not an override document: {problem}"])
    try:
        return OverrideSet.from_document(document)
    except OverrideDocumentError as error:
        raise OverrideDocumentError(
            [f"{source}: {problem}" for problem in error.problems]
        ) from None
