"""The archetype-specific part of the flattener, as data (ADR-0021).

The flattener walks compositions generically. Two things depend on an
archetype: which ELEMENTs give the qualifier keys the tier rules read
(ADR-0016), and where an entry's time is when the reference model does not
say. Both are listed in ``extraction.yaml`` next to this module and read by
:func:`load_extraction_map`; nothing in the walker names an archetype.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Literal

# PyYAML ships no type information (see ehr_strata.tiers._yaml).
import yaml  # type: ignore[import-untyped]

from ehr_strata.tiers._yaml import UniqueKeyLoader, structure_problem

QualifierValue = Literal["code", "text"]

_FORMAT = 1
_KEY = re.compile(r"[a-z][a-z0-9_]*")
# openEHR archetype IDs as the CKM mirror writes them, specialisations included:
# openEHR-EHR-CLUSTER.problem_qualifier.v2, ...-OBSERVATION.fluid_output-blood.v0.
_ARCHETYPE_ID = re.compile(
    r"[A-Za-z]+-[A-Za-z]+-[A-Z_]+\.[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*\.v[0-9]+"
)
_NODE_PATH = re.compile(r"(?:/[a-z_]+\[(?:at|id)[0-9]+(?:\.[0-9]+)*\])+")
_TOP_LEVEL = frozenset({"format", "qualifiers", "entry_time"})
_QUALIFIER_FIELDS = frozenset({"key", "archetype", "path", "value"})
_ENTRY_TIME_FIELDS = frozenset({"archetype", "path"})


class ExtractionMapError(ValueError):
    """An extraction map document is not valid. The message lists every problem."""


@dataclass(frozen=True, slots=True)
class QualifierSource:
    """An ELEMENT whose value becomes ``qualifiers[key]``."""

    key: str
    archetype: str
    path: str
    """Node-id path of the ELEMENT relative to the archetype root."""
    value: QualifierValue


@dataclass(frozen=True, slots=True)
class EntryTimeSource:
    """An ELEMENT of an entry archetype whose date/time is the entry's time."""

    archetype: str
    path: str


@dataclass(frozen=True)
class ExtractionMap:
    """Qualifier and entry-time sources, indexed by (archetype ID, node-id path)."""

    qualifiers: tuple[QualifierSource, ...]
    entry_times: tuple[EntryTimeSource, ...]
    _by_place: Mapping[tuple[str, str], QualifierSource] = field(
        init=False, repr=False, compare=False
    )
    _times: frozenset[tuple[str, str]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Build the indexes from the two tuples."""
        object.__setattr__(self, "_by_place", {(q.archetype, q.path): q for q in self.qualifiers})
        object.__setattr__(
            self, "_times", frozenset((t.archetype, t.path) for t in self.entry_times)
        )

    def qualifier_at(self, archetype: str, path: str) -> QualifierSource | None:
        """Return the qualifier read from ``path`` under an ``archetype`` root, if any."""
        return self._by_place.get((archetype, path))

    def is_entry_time(self, archetype: str, path: str) -> bool:
        """Return whether ``path`` in an entry of ``archetype`` holds the entry time."""
        return (archetype, path) in self._times


EMPTY = ExtractionMap(qualifiers=(), entry_times=())
"""A map that reads no qualifier and no entry time from any archetype."""


def _problems_of_place(where: str, item: Mapping[object, object]) -> list[str]:
    problems = []
    archetype, path = item.get("archetype"), item.get("path")
    if not isinstance(archetype, str) or not _ARCHETYPE_ID.fullmatch(archetype):
        problems.append(f"{where}.archetype: not an archetype ID")
    if not isinstance(path, str) or not _NODE_PATH.fullmatch(path):
        problems.append(f"{where}.path: not a path of node ids such as /items[at0001]")
    return problems


def extraction_map_from_document(document: object) -> ExtractionMap:
    """Validate a parsed extraction map document and return the map.

    Raises:
        ExtractionMapError: listing every problem, if the document is not valid.
    """
    problems: list[str] = []
    if not isinstance(document, Mapping):
        raise ExtractionMapError("the document is not a mapping")
    problems.extend(f"unknown key {key!r}" for key in document if key not in _TOP_LEVEL)
    fmt = document.get("format")
    if isinstance(fmt, bool) or fmt != _FORMAT:
        problems.append(f"format: must be {_FORMAT}")
    raw_qualifiers = document.get("qualifiers", [])
    raw_times = document.get("entry_time", [])
    if not isinstance(raw_qualifiers, list):
        problems.append("qualifiers: not a list")
        raw_qualifiers = []
    if not isinstance(raw_times, list):
        problems.append("entry_time: not a list")
        raw_times = []

    qualifiers: list[QualifierSource] = []
    seen: dict[tuple[str, str], str] = {}
    for index, item in enumerate(raw_qualifiers):
        where = f"qualifiers[{index}]"
        if not isinstance(item, Mapping):
            problems.append(f"{where}: not a mapping")
            continue
        found = sorted(str(k) for k in item if k not in _QUALIFIER_FIELDS)
        problems.extend(f"{where}: unknown key {k!r}" for k in found)
        missing = sorted(_QUALIFIER_FIELDS - set(item))
        problems.extend(f"{where}: missing {k!r}" for k in missing)
        if missing:
            continue
        own = _problems_of_place(where, item)
        key, value = item["key"], item["value"]
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            own.append(f"{where}.key: not a lower-case identifier")
        if value not in ("code", "text"):
            own.append(f"{where}.value: must be 'code' or 'text'")
        problems.extend(own)
        if own:
            continue
        place = (item["archetype"], item["path"])
        if place in seen:
            problems.append(f"{where}: the same element as {seen[place]}")
            continue
        seen[place] = where
        qualifiers.append(QualifierSource(key=key, archetype=place[0], path=place[1], value=value))

    entry_times: list[EntryTimeSource] = []
    times_seen: set[tuple[str, str]] = set()
    for index, item in enumerate(raw_times):
        where = f"entry_time[{index}]"
        if not isinstance(item, Mapping):
            problems.append(f"{where}: not a mapping")
            continue
        found = sorted(str(k) for k in item if k not in _ENTRY_TIME_FIELDS)
        problems.extend(f"{where}: unknown key {k!r}" for k in found)
        own = _problems_of_place(where, item)
        problems.extend(own)
        if own:
            continue
        place = (item["archetype"], item["path"])
        if place in times_seen:
            problems.append(f"{where}: listed twice")
            continue
        times_seen.add(place)
        entry_times.append(EntryTimeSource(archetype=place[0], path=place[1]))

    if problems:
        raise ExtractionMapError("; ".join(problems))
    return ExtractionMap(qualifiers=tuple(qualifiers), entry_times=tuple(entry_times))


def load_extraction_map(path: Path | None = None) -> ExtractionMap:
    """Read and validate an extraction map; by default the one shipped with the package.

    The file is read with the safe YAML loader of the rule file (ADR-0016): a
    key written twice is refused, and so is a recursive or oversized alias.

    Raises:
        ExtractionMapError: if the file is not valid.
    """
    if path is None:
        text = resources.files(__package__).joinpath("extraction.yaml").read_text("utf-8")
    else:
        text = path.read_text("utf-8")
    try:
        document = yaml.load(text, Loader=UniqueKeyLoader)
    except yaml.YAMLError as error:
        raise ExtractionMapError(f"not valid YAML: {error}") from None
    problem = structure_problem(document)
    if problem is not None:
        raise ExtractionMapError(problem)
    return extraction_map_from_document(document)


@cache
def default_extraction_map() -> ExtractionMap:
    """Return the shipped extraction map, read once."""
    return load_extraction_map()
