"""Entry paths, element paths and record IDs (ADR-0021).

An entry path is an AQL path from the composition to the ENTRY, of the form
``/content[<section archetype ID>]/items[<entry archetype ID>]``.
Each step names the attribute and the node's ``archetype_node_id``. Where
siblings in the same attribute share that node id, the step also carries the
node's name, ``[node_id,'name']``, the short form of ``name/value='name'``
that EHRbase 2.40.0 accepts. Where the whole path still matches more than one
entry of the composition (siblings with the same node id and the same name),
the 1-based position of the entry among those matches, in document order, is
appended as ``#<n>``: ``.../items[<entry archetype ID>,'<name>']#2``. The part before
``#`` is what an AQL query selects; :func:`split_entry_path` separates the two.
"""

from __future__ import annotations

import hashlib
import re

from ehr_strata.contracts.records import OBJECT_VERSION_ID_PATTERN

# Node ids of ordinary nodes: at-codes (ADL 1.4) and id-codes (ADL 2).
_NODE_CODE = re.compile(r"(?:at|id)[0-9]+(?:\.[0-9]+)*")
# Characters a node id may have and still be written into a path unquoted.
# Archetype IDs and at-codes fit.
_SAFE_NODE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")
_ORDINAL_SUFFIX = re.compile(r"(?s)(.*\])#([1-9][0-9]*)")
_OBJECT_VERSION_ID = re.compile(OBJECT_VERSION_ID_PATTERN)


def is_node_code(node_id: str) -> bool:
    """Return whether ``node_id`` is an at-code or id-code rather than an archetype ID."""
    return _NODE_CODE.fullmatch(node_id) is not None


def is_safe_node_id(node_id: object) -> bool:
    """Return whether ``node_id`` is a string that can be written into a path as it is."""
    return isinstance(node_id, str) and _SAFE_NODE_ID.fullmatch(node_id) is not None


def quote_name(name: str) -> str:
    """Return ``name`` as an AQL string literal in single quotes.

    A backslash is written as two backslashes and a single quote as a
    backslash and the quote; EHRbase 2.40.0 reads both back (checked by
    ``tests/integration/test_flatten_roundtrip.py``).
    """
    return "'" + name.replace("\\", "\\\\").replace("'", "\\'") + "'"


def step(attribute: str, node_id: str, name: str | None = None) -> str:
    """Return one path step: ``/attribute[node_id]`` or ``/attribute[node_id,'name']``."""
    if name is None:
        return f"/{attribute}[{node_id}]"
    return f"/{attribute}[{node_id},{quote_name(name)}]"


def split_entry_path(entry_path: str) -> tuple[str, int | None]:
    """Split an entry path into its AQL path and its ordinal, if it has one.

    ``"/content[X,'a']#2"`` gives ``("/content[X,'a']", 2)``; a path without
    ``#<n>`` gives ``(entry_path, None)``. The AQL path selects every entry
    that matches it; the ordinal is the position of this entry among them in
    document order, counted from 1.
    """
    match = _ORDINAL_SUFFIX.fullmatch(entry_path)
    if match is None:
        return entry_path, None
    return match.group(1), int(match.group(2))


def versioned_object_id(composition_uid: str) -> str:
    """Return the versioned object ID of an OBJECT_VERSION_ID, in lower case.

    Raises:
        ValueError: if ``composition_uid`` is not an OBJECT_VERSION_ID.
    """
    if _OBJECT_VERSION_ID.fullmatch(composition_uid) is None:
        raise ValueError("not an OBJECT_VERSION_ID")
    return composition_uid.split("::", 1)[0].lower()


def record_id_for(composition_uid: str, entry_path: str) -> str:
    """Return ``sha256(versioned_object_id + entry_path)`` as 64 lower-case hex digits.

    The versioned object ID is the UUID part of ``composition_uid``, without
    ``::system::version`` and in lower case, so every version of a composition
    gives the same ID for the same entry path (SPEC section 7, ADR-0021). The
    two strings are concatenated without a separator and encoded as UTF-8.

    Raises:
        ValueError: if ``composition_uid`` is not an OBJECT_VERSION_ID.
    """
    text = versioned_object_id(composition_uid) + entry_path
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
