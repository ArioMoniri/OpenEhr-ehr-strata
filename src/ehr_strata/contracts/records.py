"""The canonical record: one openEHR ENTRY, flattened, with its provenance.

These models are the contract of ``docs/SPEC.md`` section 7. Field names and
types change only with an ADR; ``tests/contract/test_records_contract.py``
pins them.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator

# OBJECT_VERSION_ID (openEHR RM, base types): object id, creating system id and
# version tree id joined by "::". The object id is a UUID here. The system id
# is non-empty, has no whitespace and no "::"; single colons are allowed inside
# it ("host:8080"), not at its ends. The version tree id is a trunk version,
# optionally followed by branch number and branch version.
OBJECT_VERSION_ID_PATTERN = (
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
    r"::[^\s:]+(?::[^\s:]+)*"
    r"::[1-9][0-9]*(?:\.[1-9][0-9]*\.[1-9][0-9]*)?$"
)


class _FrozenDict(Mapping[str, str]):
    """A read-only, hashable mapping that pickles and copies like a value.

    ``types.MappingProxyType`` is read-only but can be neither pickled, deep
    copied nor hashed, which would make every model holding one unusable in a
    set, a cache key or a worker process.
    """

    __slots__ = ("_data",)
    _data: dict[str, str]

    def __init__(self, data: Mapping[str, str]) -> None:
        object.__setattr__(self, "_data", dict(data))

    def __getitem__(self, key: str) -> str:
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Mapping):
            return dict(other) == self._data
        return NotImplemented

    def __hash__(self) -> int:
        return hash(frozenset(self._data.items()))

    def __repr__(self) -> str:
        return repr(self._data)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"{type(self).__name__} is read-only")

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (dict(self._data),))


def ensure_aware(value: datetime) -> datetime:
    """Return ``value`` unchanged, or raise if it has no UTC offset.

    Recency is computed against an ``as_of`` instant (ADR-0013), so a naive
    datetime anywhere in a record would make tier assignment ambiguous.

    Raises:
        ValueError: if ``value`` is naive.
    """
    if value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware (it has no UTC offset)")
    return value


class Provenance(BaseModel, frozen=True, extra="forbid"):
    """Where a record came from: enough to resolve it in the CDR (invariant I2)."""

    ehr_id: UUID
    composition_uid: str = Field(pattern=OBJECT_VERSION_ID_PATTERN)
    """OBJECT_VERSION_ID of the composition version: ``<uuid>::<system>::<n>``."""
    entry_path: str = Field(min_length=1)
    """Archetype path of the ENTRY inside the composition."""
    template_id: str = Field(min_length=1)
    archetype_node_id: str = Field(min_length=1)
    """Archetype ID of the ENTRY."""
    time_committed: datetime

    _aware = field_validator("time_committed")(ensure_aware)


class Coded(BaseModel, frozen=True, extra="forbid"):
    """A coded value found in an entry."""

    terminology: str = Field(min_length=1)
    """For example ``SNOMED-CT``, ``LOINC``, ``HGVS`` or ``local``."""
    code: str = Field(min_length=1)
    display: str | None
    path: str = Field(min_length=1)
    """Path of the element inside the entry."""


class Quantity(BaseModel, frozen=True, extra="forbid"):
    """A numeric value with its unit. The magnitude is always a finite number."""

    name: str = Field(min_length=1)
    """Element name, for example ``Systolic``."""
    code: Coded | None
    """Analyte or element code if present."""
    magnitude: float = Field(strict=True, allow_inf_nan=False)
    """Finite. Strings and booleans are rejected rather than converted."""
    units: str
    """UCUM unit; may be empty for a dimensionless quantity."""
    path: str = Field(min_length=1)


class RmLink(BaseModel, frozen=True, extra="forbid"):
    """An openEHR RM ``LINK`` found on an entry or its composition.

    The three fields are the three attributes of ``LINK``: ``meaning`` and
    ``type`` are the text of the DV_TEXT values, ``target`` is the value of
    the DV_EHR_URI.
    """

    meaning: str
    type: str
    target: str = Field(min_length=1)


class CanonicalRecord(BaseModel, frozen=True, extra="forbid"):
    """One ENTRY of a composition in the form every later stage reads."""

    record_id: str = Field(min_length=1)
    """``sha256(versioned_object_id + entry_path)``; stable across versions."""
    provenance: Provenance
    rm_type: Literal["OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"]
    composition_category: Literal["event", "persistent", "episodic"]
    composition_start: datetime | None
    entry_time: datetime | None
    """Clinically meaningful time of the entry."""
    subject_is_relative: bool
    relationship: Coded | None
    """``PARTY_RELATED.relationship`` when the subject is a relative."""
    name: str = Field(min_length=1)
    """Entry name."""
    codes: tuple[Coded, ...]
    quantities: tuple[Quantity, ...]
    text_items: tuple[tuple[str, str], ...]
    """Pairs of (element name, text value)."""
    qualifiers: Mapping[str, str]
    """For example ``{"course_label": "at0094", "active": "at0026"}``. Read-only."""
    contained_archetypes: tuple[str, ...]
    """Archetype IDs of the archetyped nodes inside the entry (clusters in
    slots, at any depth), not the entry's own. Sorted and without repeats:
    the validator puts them in that form (ADR-0015, amendment of 2026-12-13)."""
    links: tuple[RmLink, ...]
    folder_paths: tuple[str, ...]
    """FOLDER paths that reference the composition."""

    @field_validator("composition_start", "entry_time")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else ensure_aware(value)

    @field_validator("qualifiers")
    @classmethod
    def _freeze_qualifiers(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        # A frozen model with a mutable dict inside would not be immutable.
        return _FrozenDict(value)

    @field_validator("contained_archetypes")
    @classmethod
    def _archetype_set(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        # A set written as a tuple: the order in which an entry is walked and
        # how often an archetype occurs in it are not data, so two records
        # that differ only there are equal.
        if any(not archetype_id for archetype_id in value):
            raise ValueError("contained_archetypes has an empty archetype ID")
        return tuple(sorted(set(value)))

    @field_serializer("qualifiers")
    def _plain_qualifiers(self, value: Mapping[str, str]) -> dict[str, str]:
        return dict(value)

    @model_validator(mode="after")
    def _relationship_needs_relative(self) -> Self:
        if self.relationship is not None and not self.subject_is_relative:
            raise ValueError("relationship is set but subject_is_relative is false")
        return self
