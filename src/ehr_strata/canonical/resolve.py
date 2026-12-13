"""Reading an entry back by its entry path (issue 95, ADR-0021).

An entry path, as the flattener writes it, is defined against the
composition's canonical JSON: its steps name the attribute and node id of
each node from the composition down to the ENTRY, with the node's name where
siblings share a node id, and ``#<n>`` is the entry's 1-based position, in
canonical JSON document order, among the entries that share the rest of the
path. AQL row order is not document order: EHRbase 2.40.0 returns the rows of
repeated siblings in PostgreSQL heap order (``docs/openehr-client.md``), so
the n-th row of an AQL query by the path can be another entry.

:func:`resolve_entry` is the one supported way to read an entry back. It
uses the flattener's own enumeration of entries and their paths, so the two
cannot drift apart, and it fails closed: a path that is malformed, selects
nothing or selects more than one entry raises an :class:`EntryPathError`,
never "the nearest" entry. It accepts exactly the paths the flattener
assigns in the composition: those of its records and those of the entries it
reports in diagnostics (``entry_skipped``) without a record. An AQL path in
another form that AQL would also match (a name predicate where none is
needed, say) selects nothing here. :func:`fetch_entry` fetches the
composition version a record's provenance names and resolves the path in it.

**No tier filtering.** These functions return the raw ENTRY node from the
CDR. They do not look at tiers, and they also return entries the flattener
made no record of, including those it refused so that Tier 2 fails closed
(an unreadable subject or entry archetype). Only components allowed to read
that EHR's CDR content may call them; a retrieval surface must check the
record's tier and the caller's scope before it reads an entry back.

Error texts are fixed phrases. The path, which can hold node names from the
CDR, is kept in the ``entry_path`` attribute only, for the caller to act on.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol
from uuid import UUID

from ehr_strata.canonical.flatten import _enumerate
from ehr_strata.canonical.paths import is_safe_node_id, step

if TYPE_CHECKING:
    from ehr_strata.contracts import Provenance

__all__ = [
    "AmbiguousEntryPathError",
    "CompositionReader",
    "EntryNotFoundError",
    "EntryPath",
    "EntryPathError",
    "EntryPathStep",
    "MalformedEntryPathError",
    "NotACompositionError",
    "entry_nodes",
    "fetch_entry",
    "parse_entry_path",
    "resolve_entry",
]

# One step: "/" attribute "[" node id ["," quoted name] "]". In a name only
# "\\" and "\'" are escapes, as paths.quote_name writes them.
_STEP: Final = re.compile(
    r"/(?P<attribute>[a-z_]+)\[(?P<node_id>[^,\]\[]+)(?:,'(?P<name>(?:[^'\\]|\\\\|\\')*)')?\]"
)
# At most 18 digits, so every ordinal fits in 64 bits and int() never meets
# Python's limit on the length of integer strings.
MAX_ORDINAL_DIGITS: Final = 18
_ORDINAL: Final = re.compile(rf"#([1-9][0-9]{{0,{MAX_ORDINAL_DIGITS - 1}}})")
_UNESCAPE: Final = re.compile(r"\\(.)")


class EntryPathError(ValueError):
    """An entry path that cannot be resolved in a composition.

    ``str()`` is a fixed phrase; ``entry_path`` holds the path, which can
    contain node names from the CDR and must be logged only where the log may
    hold what the CDR holds.
    """

    phrase = "entry path cannot be resolved"

    def __init__(self, entry_path: object) -> None:
        """Keep ``entry_path`` as an attribute; the message is the class's phrase."""
        super().__init__(self.phrase)
        self.entry_path = entry_path

    def __repr__(self) -> str:
        """Return the class name and the phrase, without the path."""
        return f"{type(self).__name__}({self.phrase!r})"


class MalformedEntryPathError(EntryPathError):
    """The path is not in the form the flattener writes (ADR-0021)."""

    phrase = "entry path is not in the form the flattener writes"


class EntryNotFoundError(EntryPathError):
    """The path selects no entry of the composition."""

    phrase = "entry path selects no entry of the composition"


class AmbiguousEntryPathError(EntryPathError):
    """The path, without an ordinal, selects more than one entry."""

    phrase = "entry path selects more than one entry; it needs its #<n> ordinal"


class NotACompositionError(EntryPathError):
    """The document a path was to be resolved in is not a COMPOSITION."""

    phrase = "document is not a composition in canonical JSON"


@dataclass(frozen=True, slots=True)
class EntryPathStep:
    """One step of an entry path: the attribute, the node id and the name, if any."""

    attribute: str
    """``content`` for the first step, ``items`` (of a SECTION) for the others."""
    node_id: str
    name: str | None = None

    def __str__(self) -> str:
        """Return the step as the flattener writes it."""
        return step(self.attribute, self.node_id, self.name)


@dataclass(frozen=True, slots=True)
class EntryPath:
    """A parsed entry path: its steps and its ordinal, if it has one."""

    steps: tuple[EntryPathStep, ...]
    ordinal: int | None = None
    """The 1-based position in canonical JSON document order among the
    entries that share :attr:`aql_path`; ``None`` if only one entry has it."""

    @property
    def aql_path(self) -> str:
        """The path without its ordinal: what an AQL query by the path selects."""
        return "".join(str(s) for s in self.steps)

    def __str__(self) -> str:
        """Return the path as the flattener writes it."""
        suffix = "" if self.ordinal is None else f"#{self.ordinal}"
        return self.aql_path + suffix


def parse_entry_path(entry_path: str) -> EntryPath:
    r"""Parse an entry path in the form the flattener writes.

    The first step's attribute is ``content``, every later one ``items``;
    node ids match the flattener's safe node id pattern; a name is quoted in
    single quotes with ``\\`` and ``\'`` as its only escapes; an ordinal is
    ``#`` and a positive integer of at most 18 digits without leading zeros.
    Nothing is trimmed.
    ``str()`` of the result is ``entry_path`` again.

    Raises:
        MalformedEntryPathError: for anything else.
    """
    if not isinstance(entry_path, str):
        raise MalformedEntryPathError(entry_path)
    steps: list[EntryPathStep] = []
    position = 0
    while position < len(entry_path) and entry_path[position] == "/":
        match = _STEP.match(entry_path, position)
        if match is None:
            raise MalformedEntryPathError(entry_path)
        attribute, node_id, quoted = match.group("attribute", "node_id", "name")
        if attribute != ("items" if steps else "content") or not is_safe_node_id(node_id):
            raise MalformedEntryPathError(entry_path)
        name = None if quoted is None else _UNESCAPE.sub(r"\1", quoted)
        steps.append(EntryPathStep(attribute=attribute, node_id=node_id, name=name))
        position = match.end()
    ordinal = None
    if position < len(entry_path):
        match = _ORDINAL.fullmatch(entry_path, position)
        if match is None:
            raise MalformedEntryPathError(entry_path)
        ordinal = int(match.group(1))
    parsed = EntryPath(steps=tuple(steps), ordinal=ordinal)
    # The path must be written back exactly as given: the grammar above is
    # meant to be exact, and this check keeps it so if it ever is not.
    if not steps or str(parsed) != entry_path:
        raise MalformedEntryPathError(entry_path)
    return parsed


def entry_nodes(composition: object) -> list[tuple[str, Mapping[str, Any]]]:
    """Return every ENTRY the flattener finds, with its entry path, in document order.

    This is the flattener's own enumeration (the same function builds the
    paths of its records), so it holds a path for every record ``flatten``
    emits and for entries it found but could not make a record of, with no
    tier filtering (see the module docstring). Entries it
    does not reach (an unnamed repeated sibling, a malformed part of the
    content) are not listed.

    Raises:
        NotACompositionError: if ``composition`` is not a COMPOSITION.
    """
    if not isinstance(composition, Mapping) or composition.get("_type") != "COMPOSITION":
        raise NotACompositionError(None)
    return [(path, entry.node) for entry, path in _enumerate(composition, [])]


def resolve_entry(composition: object, entry_path: str) -> Mapping[str, Any]:
    """Return the ENTRY node at ``entry_path`` in ``composition`` (canonical JSON).

    ``#<n>`` is read as the n-th entry, in canonical JSON document order,
    among those that share the rest of the path, never as an AQL row. The
    path must be one the flattener assigns in this composition, to a record
    or to an entry it reports as ``entry_skipped``.

    The raw entry is returned with no tier filtering, also for an entry that
    has no record (such as a Tier 2 fail-closed one). Only components allowed
    to read this EHR's CDR content may call it; a retrieval surface checks
    the record's tier and the caller's scope first.

    Raises:
        MalformedEntryPathError: if the path is not in the flattener's form.
        NotACompositionError: if ``composition`` is not a COMPOSITION.
        AmbiguousEntryPathError: if the path has no ordinal and more than one
            entry shares it.
        EntryNotFoundError: if the path selects no entry: no entry has it, its
            ordinal is beyond the entries that share it, or it carries an
            ordinal where only one entry has the path.
    """
    parsed = parse_entry_path(entry_path)
    if not isinstance(composition, Mapping) or composition.get("_type") != "COMPOSITION":
        raise NotACompositionError(entry_path)
    candidates = [
        entry.node for entry, _ in _enumerate(composition, []) if entry.aql_path == parsed.aql_path
    ]
    if parsed.ordinal is None:
        if len(candidates) > 1:
            raise AmbiguousEntryPathError(entry_path)
        if not candidates:
            raise EntryNotFoundError(entry_path)
        return candidates[0]
    if len(candidates) < 2 or parsed.ordinal > len(candidates):
        raise EntryNotFoundError(entry_path)
    return candidates[parsed.ordinal - 1]


class _CompositionBody(Protocol):
    @property
    def body(self) -> dict[str, Any] | None: ...


class CompositionReader(Protocol):
    """What :func:`fetch_entry` needs of a client: ``OpenEhrClient`` has it."""

    async def get_composition(self, ehr_id: UUID, uid: str, /) -> _CompositionBody:
        """Return the composition version ``uid`` of EHR ``ehr_id`` in canonical JSON."""
        ...


async def fetch_entry(client: CompositionReader, provenance: Provenance) -> Mapping[str, Any]:
    """Fetch the composition version ``provenance`` names and resolve its entry path.

    The composition is read by its version UID (``composition_uid``) through
    the REST API, in canonical JSON, and the entry path is resolved in it by
    :func:`resolve_entry`.

    The raw entry is returned with no tier filtering, also for an entry that
    has no record (such as a Tier 2 fail-closed one). Only components allowed
    to read this EHR's CDR content may call it; a retrieval surface must check
    the record's tier and the caller's scope before reading an entry back.

    Raises:
        EntryPathError: as :func:`resolve_entry`; ``NotACompositionError`` if
            the server sent no composition.
        ehr_strata.openehr.OpenEhrError: as the client raises it, for example
            ``CompositionDeletedError`` for a version that is a deletion.
    """
    version = await client.get_composition(provenance.ehr_id, provenance.composition_uid)
    return resolve_entry(version.body, provenance.entry_path)
