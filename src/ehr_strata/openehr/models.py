"""Typed results of the openEHR client.

The client is thin: compositions, folders and web templates stay the JSON
documents EHRbase returned, as plain dictionaries. What is typed is everything
around them that callers act on: identifiers, versions, commit times, query
result sets and tags. All models are frozen, like the contracts in
:mod:`ehr_strata.contracts`.

Frozen is shallow. A field cannot be assigned, but a ``body`` or ``data`` is
the mutable dictionary the server's answer was parsed into, and an AQL row can
hold such dictionaries; changing one changes the result. For the same reason a
result that holds a dictionary is not hashable. Copy a body before editing it.

Error texts of this module never repeat the value they complain about: an
identifier or a date in an exception text ends up in a log.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_VERSION_UID = re.compile(
    r"(?P<object_id>[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})"
    r"::(?P<system_id>[^\s:]+(?::[^\s:]+)*)"
    r"::(?P<version>[1-9][0-9]*)"
)


def parse_datetime(text: str) -> datetime:
    """Parse a date-time written by EHRbase into an aware ``datetime``.

    EHRbase writes ISO 8601 with a fraction of varying length (trailing zeros
    are dropped, some values have nanoseconds) and ``Z`` or a numeric offset.
    Digits beyond microseconds are cut off.

    Raises:
        ValueError: if ``text`` is not a date-time or has no UTC offset.
    """
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        # The library's text repeats the value.
        raise ValueError("not an ISO 8601 date-time") from None
    if value.utcoffset() is None:
        raise ValueError("date-time without a UTC offset")
    return value


class CompositionFormat(StrEnum):
    """Representation of a composition; the value is the media type EHRbase uses."""

    CANONICAL = "application/json"
    """openEHR canonical JSON."""
    FLAT = "application/openehr.wt.flat.schema+json"
    """The web-template FLAT format ("simSDT"): one key per leaf value."""


class _Result(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class VersionUid(_Result):
    """An OBJECT_VERSION_ID as EHRbase issues it: ``<uuid>::<system id>::<version>``."""

    object_id: UUID
    system_id: str
    version: int = Field(ge=1)

    @classmethod
    def parse(cls, value: str) -> Self:
        """Split a version UID into its three parts.

        Raises:
            ValueError: if ``value`` is not ``<uuid>::<system id>::<version>``.
        """
        match = _VERSION_UID.fullmatch(value)
        if match is None:
            raise ValueError("not a version UID (<uuid>::<system id>::<version>)")
        return cls(
            object_id=UUID(match["object_id"]),
            system_id=match["system_id"],
            version=int(match["version"]),
        )

    def __str__(self) -> str:
        """Return the UID in its ``::``-separated form."""
        return f"{self.object_id}::{self.system_id}::{self.version}"


class _Versioned(_Result):
    """A result identified by a version UID."""

    uid: str

    @field_validator("uid")
    @classmethod
    def _uid_is_a_version_uid(cls, value: str) -> str:
        VersionUid.parse(value)
        return value

    @property
    def versioned_object_id(self) -> UUID:
        """The ID shared by all versions (the first part of ``uid``)."""
        return VersionUid.parse(self.uid).object_id

    @property
    def system_id(self) -> str:
        """The system that created the version (the second part of ``uid``)."""
        return VersionUid.parse(self.uid).system_id

    @property
    def version(self) -> int:
        """The version number (the third part of ``uid``)."""
        return VersionUid.parse(self.uid).version


class ServerStatus(_Result):
    """What ``GET /rest/status`` reports about the EHRbase instance."""

    ehrbase_version: str
    openehr_sdk_version: str = ""
    archie_version: str = ""
    jvm_version: str = ""
    os_version: str = ""
    postgres_version: str = ""


class Ehr(_Result):
    """An EHR as the EHR resource describes it."""

    ehr_id: UUID
    system_id: str
    ehr_status_uid: str
    """Version UID of the current EHR_STATUS (the resource holds a reference to it)."""
    time_created: datetime


class TemplateSummary(_Result):
    """One entry of the template list."""

    template_id: str
    concept: str
    archetype_id: str
    created_timestamp: datetime


class CompositionVersion(_Versioned):
    """One stored version of a composition.

    ``body`` is the composition in ``format`` when the server sent one, else
    ``None`` (a write without ``return_body``).
    """

    ehr_id: UUID
    format: CompositionFormat
    body: dict[str, Any] | None = None


class Version(_Versioned):
    """An ORIGINAL_VERSION of a composition: the commit audit and the content.

    This is the one place where a deletion can be read as a resource: its
    version has a commit audit with change type ``deleted`` (code 523), names
    the version it deleted in ``preceding_version_uid`` and has no ``data``.
    """

    ehr_id: UUID
    preceding_version_uid: str | None = None
    """The version this one replaced or deleted; ``None`` for the first."""
    contribution_id: UUID
    """The contribution (one commit) the version belongs to."""
    time_committed: datetime
    change_type: str
    """Name of the change type: ``creation``, ``modification``, ``deleted``, ..."""
    change_type_code: str
    """Code in the openEHR terminology: 249 creation, 251 modification, 523 deleted."""
    committer_name: str | None = None
    lifecycle_state: str | None = None
    """Name of the lifecycle state, e.g. ``complete``."""
    data: dict[str, Any] | None = None
    """The composition in canonical JSON; ``None`` for a deletion."""


class Contribution(_Result):
    """A stored contribution: the versions that were committed together."""

    ehr_id: UUID
    uid: UUID
    version_uids: tuple[str, ...]
    """Version UIDs of the committed versions, as the server lists them."""


class RevisionHistoryItem(_Result):
    """One version in the revision history of a versioned composition.

    The fields come from the first audit of the item, which is the commit audit
    of that version. A deletion is a version of its own with change type
    ``deleted`` (code 523).
    """

    version_uid: str
    time_committed: datetime
    change_type: str
    """Name of the change type: ``creation``, ``modification``, ``deleted``, ..."""
    change_type_code: str
    """Code in the openEHR terminology: 249 creation, 251 modification, 523 deleted."""
    system_id: str
    committer_name: str | None = None


class AqlColumn(_Result):
    """A column of an AQL result set."""

    name: str
    """The alias given with ``AS``, or ``#<position>`` when the query gave none."""
    path: str | None = None


class AqlResult(_Result):
    """An AQL result set: rows of values in column order.

    Values are what EHRbase returned: strings and numbers for leaf paths, JSON
    objects for paths that select an RM object.
    """

    columns: tuple[AqlColumn, ...]
    rows: tuple[tuple[Any, ...], ...]
    executed_aql: str | None = None
    offset: int | None = None
    fetch: int | None = None

    @model_validator(mode="after")
    def _rows_match_columns(self) -> Self:
        width = len(self.columns)
        if any(len(row) != width for row in self.rows):
            raise ValueError(f"every row must have one value for each of the {width} columns")
        return self

    @property
    def column_names(self) -> tuple[str, ...]:
        """The column names in order."""
        return tuple(column.name for column in self.columns)

    def records(self) -> list[dict[str, Any]]:
        """Return each row as a dictionary keyed by column name."""
        names = self.column_names
        return [dict(zip(names, row, strict=True)) for row in self.rows]


class Directory(_Result):
    """A FOLDER read from or written to the directory of an EHR.

    ``uid`` is the version UID of the directory, or the plain folder UID when a
    sub-folder was read by ``path``.
    """

    ehr_id: UUID
    uid: str
    body: dict[str, Any] | None = None


class ItemTag(_Result):
    """An ITEM_TAG on a composition (experimental in EHRbase).

    To create a tag give ``key`` and optionally ``value`` and ``target_path``.
    A tag sent with the ``id`` the server gave it is changed in place; without
    an ID a new tag is created even if the key exists already.
    """

    id: UUID | None = None
    key: str = Field(min_length=1)
    value: str | None = None
    target: UUID | None = None
    """Versioned object ID of the tagged composition (set by the server)."""
    target_path: str | None = None
    """Path inside the composition that the tag refers to, if any."""
    owner_id: UUID | None = None
    """The EHR the tagged composition belongs to (set by the server)."""
    target_type: str | None = None

    def to_request(self) -> dict[str, str]:
        """Return the tag as the server expects it in a write.

        Owner, target and target type are taken from the URL by the server and
        are left out.
        """
        body: dict[str, str] = {}
        if self.id is not None:
            body["id"] = str(self.id)
        body["key"] = self.key
        if self.value is not None:
            body["value"] = self.value
        if self.target_path is not None:
            body["target_path"] = self.target_path
        return body
