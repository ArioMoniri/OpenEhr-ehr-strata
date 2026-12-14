#!/usr/bin/env python3
"""Generate the project composition template (OPT 1.4) from the CKM mirror (issue 134).

ADR-0024 option (c), ADR-0026: the template is built in code from the ADL 1.4
archetypes of the openEHR CKM mirror (github.com/openEHR/CKM-mirror) at the
pinned commit ``1801d13``, not in a template editor. The script

- reads each archetype of ``TEMPLATE`` from the commit with ``git cat-file``
  (not from the working tree), checks its git blob against
  ``third_party/ckm/mirror_manifest.json`` and parses its definition (cADL)
  and its English term definitions;
- places the entry archetypes in the root's ``content`` and fills the slots
  that ``TEMPLATE`` names, after checking each archetype ID against the
  slot's include pattern;
- writes the operational template, byte for byte the same on every run (no
  time stamp; the UID is derived from the template ID).

It constrains nothing beyond the archetypes: no element is removed, renamed
or narrowed. The only template constraints are the slot fillings and the
entries of ``content``, each with occurrences ``0..*``. What it does not do
is listed in ADR-0026 (no term bindings, no annotations, no languages other
than English, a fixed set of RM attribute existences).

Usage::

    uv run python scripts/build_project_template.py --mirror DIR            # write
    uv run python scripts/build_project_template.py --mirror DIR --verify   # compare

``DIR`` is a clone of the mirror that has the pinned commit. Standard library only.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

REPO_ROOT = Path(__file__).resolve().parent.parent
MIRROR_COMMIT = "1801d1317c2bdedfae19e039417d82dba1f86d2d"
DEFAULT_MANIFEST = REPO_ROOT / "third_party" / "ckm" / "mirror_manifest.json"
DEFAULT_OUTPUT = REPO_ROOT / "third_party" / "ckm" / "templates" / "ehr_strata_project_summary.opt"

TEMPLATE_ID = "ehr_strata.project_summary.v0"
CONCEPT = "ehr-strata project summary"
TEMPLATE_UID = str(uuid.uuid5(uuid.NAMESPACE_URL, f"urn:ehr-strata:template:{TEMPLATE_ID}"))
LANGUAGE = "en"


@dataclass(frozen=True)
class Placement:
    """An archetype placed in the template, with the slots it fills."""

    archetype_id: str
    slots: Mapping[str, Placement] = field(default_factory=dict)


# The template: the root archetype, its content entries, and for each the
# slot paths (relative to the archetype root, node ids only) and their
# fillers. Every ID, path and at-code was read from the ADL at 1801d13.
ROOT = "openEHR-EHR-COMPOSITION.health_summary.v1"
CONTENT: tuple[Placement, ...] = (
    Placement(
        "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
        # "Status" slot, include problem_qualifier(-...)*.v2
        {"/data[at0001]/items[at0046]": Placement("openEHR-EHR-CLUSTER.problem_qualifier.v2")},
    ),
    Placement("openEHR-EHR-EVALUATION.adverse_reaction_risk.v2"),
    Placement("openEHR-EHR-EVALUATION.medication_summary.v1"),
    Placement(
        "openEHR-EHR-INSTRUCTION.medication_order.v3",
        # "Structured dose and timing directions" slot, include therapeutic_direction(-...)*.v1
        {
            "/activities[at0001]/description[at0002]/items[at0177]": Placement(
                "openEHR-EHR-CLUSTER.therapeutic_direction.v1"
            )
        },
    ),
    Placement("openEHR-EHR-OBSERVATION.body_weight.v2"),
    Placement("openEHR-EHR-EVALUATION.family_history.v2"),
    Placement(
        "openEHR-EHR-OBSERVATION.laboratory_test_result.v1",
        # "Test result" slot, include laboratory_test_analyte(-...)*.v1 among others.
        # genomic_variant_result.v1 says it is for this slot, which no longer
        # admits it; it goes in the analyte's open "Analyte result detail"
        # slot (include .*), as docs/templates/TEMPLATE_SPEC.md decides.
        {
            "/data[at0001]/events[at0002]/data[at0003]/items[at0097]": Placement(
                "openEHR-EHR-CLUSTER.laboratory_test_analyte.v1",
                {"/items[at0014]": Placement("openEHR-EHR-CLUSTER.genomic_variant_result.v1")},
            )
        },
    ),
)

# Existence of the RM attributes the archetypes constrain (RM 1.0.4), as the
# Ocean OPT generator writes them in the CKM IPS template. An attribute that is
# not listed stops the build rather than being guessed.
_EXISTENCE: Mapping[tuple[str, str], tuple[int, int]] = {
    ("COMPOSITION", "category"): (1, 1),
    ("COMPOSITION", "context"): (0, 1),
    ("COMPOSITION", "content"): (0, 1),
    ("EVENT_CONTEXT", "other_context"): (0, 1),
    ("SECTION", "items"): (0, 1),
    ("OBSERVATION", "data"): (1, 1),
    ("OBSERVATION", "state"): (0, 1),
    ("OBSERVATION", "protocol"): (0, 1),
    ("EVALUATION", "data"): (1, 1),
    ("EVALUATION", "protocol"): (0, 1),
    ("INSTRUCTION", "activities"): (0, 1),
    ("INSTRUCTION", "protocol"): (0, 1),
    ("ACTIVITY", "description"): (1, 1),
    ("HISTORY", "events"): (0, 1),
    ("EVENT", "data"): (1, 1),
    ("EVENT", "state"): (0, 1),
    ("POINT_EVENT", "data"): (1, 1),
    ("POINT_EVENT", "state"): (0, 1),
    ("INTERVAL_EVENT", "data"): (1, 1),
    ("INTERVAL_EVENT", "state"): (0, 1),
    ("ITEM_TREE", "items"): (0, 1),
    ("CLUSTER", "items"): (1, 1),
    ("ELEMENT", "value"): (0, 1),
    ("DV_TEXT", "value"): (1, 1),
    ("DV_CODED_TEXT", "value"): (1, 1),
    ("DV_CODED_TEXT", "defining_code"): (1, 1),
    ("DV_BOOLEAN", "value"): (1, 1),
    ("DV_COUNT", "magnitude"): (1, 1),
    ("DV_QUANTITY", "magnitude"): (1, 1),
    ("DV_DURATION", "value"): (1, 1),
    ("DV_PARSABLE", "formalism"): (1, 1),
    ("DV_PARSABLE", "value"): (1, 1),
    ("DV_PROPORTION", "numerator"): (1, 1),
    ("DV_PROPORTION", "denominator"): (1, 1),
    ("DV_PROPORTION", "type"): (1, 1),
    ("DV_INTERVAL", "lower"): (0, 1),
    ("DV_INTERVAL", "upper"): (0, 1),
}
_MULTIPLE = frozenset({"content", "items", "events", "activities"})
_REAL_OWNERS = frozenset({"DV_QUANTITY", "DV_PROPORTION"})


class TemplateBuildError(ValueError):
    """The archetypes are not as the template expects; nothing is written."""


# --- intervals and constraint objects -----------------------------------------


@dataclass(frozen=True)
class Interval:
    """An interval of integers, reals or durations, kept as written in the ADL."""

    lower: str | None
    upper: str | None
    lower_included: bool = True
    upper_included: bool = True


ONE = Interval("1", "1")


@dataclass
class Attribute:
    """A C_ATTRIBUTE."""

    name: str
    children: list[Node]
    existence: Interval | None = None
    cardinality: tuple[Interval, bool, bool] | None = None  # interval, ordered, unique
    multiple: bool = False


@dataclass
class Node:
    """A C_OBJECT: complex, primitive, slot, code phrase, quantity or archetype root."""

    kind: str  # complex | primitive | slot | code_phrase | quantity | root | use_node
    rm_type: str
    node_id: str = ""
    occurrences: Interval = ONE
    attributes: list[Attribute] = field(default_factory=list)
    # primitive: (xsi type, payload); slot: include patterns; code_phrase:
    # (terminology, codes); quantity: (property, items); root: archetype ID;
    # use_node: target path.
    item: Any = None
    terms: Mapping[str, Mapping[str, str]] = field(default_factory=dict)


# --- reading ADL --------------------------------------------------------------

_HEADER_ID = re.compile(r"^archetype\b[^\n]*\n\s*(\S+)", re.MULTILINE)
_TYPE = re.compile(r"[A-Z][A-Z0-9_]*(?:<[A-Z0-9_,]+>)?")
_NODE_ID = re.compile(r"\[(at[0-9.]+)\]")
_OCCURRENCES = re.compile(r"occurrences\s+matches\s*\{([^}]*)\}")


def _normalise(text: str) -> str:
    return text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")


def archetype_id_of(adl: str) -> str:
    """The archetype ID in the header of an ADL 1.4 file."""
    match = _HEADER_ID.search(_normalise(adl))
    if match is None:
        raise TemplateBuildError("no archetype ID in the ADL header")
    return match.group(1)


def _section(adl: str, name: str, following: Sequence[str]) -> str:
    match = re.search(rf"^{name}\s*$", adl, re.MULTILINE)
    if match is None:
        raise TemplateBuildError(f"no {name} section")
    end = len(adl)
    for other in following:
        nxt = re.compile(rf"^{other}\s*$", re.MULTILINE).search(adl, match.end())
        if nxt is not None:
            end = min(end, nxt.start())
    return adl[match.end() : end]


def _strip_comments(text: str) -> str:
    """Remove ``--`` comments outside strings and regular expressions."""
    out: list[str] = []
    for line in text.split("\n"):
        quoted = False
        regex = False
        cut = len(line)
        index = 0
        while index < len(line):
            char = line[index]
            if char == "\\" and (quoted or regex):
                index += 2
                continue
            if char == '"' and not regex:
                quoted = not quoted
            elif char == "/" and not quoted and _regex_may_start(line, index, regex):
                regex = not regex
            elif char == "-" and not quoted and not regex and line.startswith("--", index):
                cut = index
                break
            index += 1
        out.append(line[:cut])
    return "\n".join(out)


def _regex_may_start(line: str, index: int, inside: bool) -> bool:
    if inside:
        return True
    before = line[:index].rstrip()
    return before.endswith("{") or before.endswith("matches")


class _Cadl:
    """A recursive-descent reader of the cADL constructs the template's archetypes use."""

    def __init__(self, text: str, archetype_id: str) -> None:
        self.text = text
        self.pos = 0
        self.archetype_id = archetype_id

    def fail(self, message: str) -> TemplateBuildError:
        line = self.text.count("\n", 0, self.pos) + 1
        return TemplateBuildError(f"{self.archetype_id}, definition line {line}: {message}")

    def skip(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def peek(self, literal: str) -> bool:
        self.skip()
        return self.text.startswith(literal, self.pos)

    def expect(self, literal: str) -> None:
        if not self.peek(literal):
            found = self.text[self.pos : self.pos + 30]
            raise self.fail(f"expected {literal!r}, found {found!r}")
        self.pos += len(literal)

    def word(self) -> str:
        self.skip()
        match = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:<[A-Z0-9_,]+>)?").match(self.text, self.pos)
        if match is None:
            raise self.fail(f"expected a name, found {self.text[self.pos : self.pos + 30]!r}")
        self.pos = match.end()
        return match.group(0)

    def braced(self) -> str:
        """The raw text between ``{`` and the matching ``}`` (no nesting)."""
        self.expect("{")
        end = self.text.find("}", self.pos)
        if end < 0:
            raise self.fail("unclosed {")
        raw = self.text[self.pos : end]
        self.pos = end + 1
        return raw.strip()

    # objects

    def object(self, owner: str, attribute: str) -> Node:
        self.skip()
        if self.peek("allow_archetype"):
            return self.slot()
        if self.peek("use_node"):
            self.word()
            rm_type = self.word()
            self.skip()
            match = re.compile(r"\S+").match(self.text, self.pos)
            assert match is not None
            self.pos = match.end()
            return Node("use_node", rm_type, item=match.group(0))
        if self.peek("C_DV_QUANTITY"):
            return self.quantity()
        if self.peek("["):
            return self.code_phrase()
        rm_type = self.word()
        node_id = ""
        if self.peek("["):
            self.expect("[")
            end = self.text.index("]", self.pos)
            node_id = self.text[self.pos : end]
            self.pos = end + 1
        occurrences = ONE
        if self.peek("occurrences"):
            self.word()
            self.expect("matches")
            occurrences = parse_interval(self.braced(), self)
        self.expect("matches")
        self.expect("{")
        node = Node("complex", rm_type, node_id, occurrences)
        if self.peek("*"):
            self.expect("*")
            self.expect("}")
            return node
        while not self.peek("}"):
            node.attributes.append(self.attribute(rm_type))
        self.expect("}")
        return node

    def slot(self) -> Node:
        self.word()
        rm_type = self.word()
        match = _NODE_ID.match(self.text, self.pos)
        if match is None:
            raise self.fail("slot without a node id")
        self.pos = match.end()
        occurrences = ONE
        if self.peek("occurrences"):
            self.word()
            self.expect("matches")
            occurrences = parse_interval(self.braced(), self)
        self.expect("matches")
        self.expect("{")
        includes: list[str] = []
        while not self.peek("}"):
            keyword = self.word()
            if keyword != "include":
                raise self.fail(f"slot statement {keyword!r} is not supported")
            self.expect("archetype_id/value")
            self.expect("matches")
            raw = self.braced()
            if not (raw.startswith("/") and raw.endswith("/")):
                raise self.fail(f"slot pattern {raw!r} is not a regular expression")
            includes.append(raw[1:-1])
        self.expect("}")
        return Node("slot", rm_type, match.group(1), occurrences, item=tuple(includes))

    def code_phrase(self) -> Node:
        self.expect("[")
        end = self.text.index("]", self.pos)
        raw = re.sub(r"\s+", "", self.text[self.pos : end])
        self.pos = end + 1
        if "::" not in raw:
            raise self.fail(f"code constraint [{raw}] (no terminology) is not supported")
        terminology, codes = raw.split("::", 1)
        code_list = tuple(code for code in codes.split(",") if code)
        if terminology == "local" and not all(c.startswith("at") for c in code_list):
            raise self.fail(f"code constraint [{raw}] is not supported")
        return Node("code_phrase", "CODE_PHRASE", item=(terminology, code_list))

    def quantity(self) -> Node:
        self.word()
        self.skip()
        start = self.pos
        value = _Dadl(self.text, self.pos, self.archetype_id).value()
        self.pos = start + value[1]
        document = value[0]
        if not isinstance(document, dict):
            raise self.fail("C_DV_QUANTITY without attributes")
        unknown = set(document) - {"property", "list"}
        if unknown:
            raise self.fail(f"C_DV_QUANTITY attributes {sorted(unknown)} are not supported")
        prop = document.get("property")
        items: list[tuple[str, Interval | None, Interval | None]] = []
        for key in sorted(document.get("list", {}), key=int):
            entry = document["list"][key]
            extra = set(entry) - {"units", "magnitude", "precision"}
            if extra:
                raise self.fail(f"C_DV_QUANTITY item attributes {sorted(extra)}")
            magnitude = (
                parse_interval(entry["magnitude"][1:-1], self) if "magnitude" in entry else None
            )
            precision = (
                parse_interval(entry["precision"][1:-1], self) if "precision" in entry else None
            )
            items.append((entry["units"], magnitude, precision))
        return Node("quantity", "DV_QUANTITY", item=(prop, tuple(items)))

    # attributes

    def attribute(self, owner: str) -> Attribute:
        name = self.word()
        existence: Interval | None = None
        cardinality: tuple[Interval, bool, bool] | None = None
        if self.peek("existence"):
            self.word()
            self.expect("matches")
            existence = parse_interval(self.braced(), self)
        if self.peek("cardinality"):
            self.word()
            self.expect("matches")
            parts = [part.strip() for part in self.braced().split(";")]
            flags = set(parts[1:])
            unknown = flags - {"ordered", "unordered", "unique"}
            if unknown:
                raise self.fail(f"cardinality flags {sorted(unknown)}")
            cardinality = (parse_interval(parts[0], self), "ordered" in flags, "unique" in flags)
        self.expect("matches")
        multiple = cardinality is not None or name in _MULTIPLE
        attribute = Attribute(name, [], existence, cardinality, multiple)
        self.skip()
        if self._object_follows():
            self.expect("{")
            while not self.peek("}"):
                attribute.children.append(self.object(owner, name))
            self.expect("}")
        else:
            attribute.children.append(self.primitive(owner, name))
        return attribute

    def _object_follows(self) -> bool:
        match = re.compile(r"\{\s*").match(self.text, self.pos)
        if match is None:
            raise self.fail("expected {")
        rest = self.text[match.end() :]
        if rest.startswith(("allow_archetype", "use_node", "C_DV_QUANTITY", "[")):
            return True
        return (
            re.match(r"[A-Z][A-Z0-9_]*(?:<[A-Z0-9_,]+>)?\s*(?:\[|matches|occurrences)", rest)
            is not None
        )

    def primitive(self, owner: str, attribute: str) -> Node:
        raw = self.braced()
        return primitive_node(raw, owner, attribute, self)


def parse_interval(raw: str, reader: _Cadl | None = None) -> Interval:
    """Read ``0..1``, ``1..*``, ``|>=0|``, ``|0.0..1000.0|``, ``|>=PT0S|`` and the like."""
    text = raw.strip()
    if text.startswith("|") and text.endswith("|"):
        text = text[1:-1].strip()
    for op, lower_inc in ((">=", True), (">", False)):
        if text.startswith(op):
            return Interval(text[len(op) :].strip(), None, lower_inc, False)
    for op, upper_inc in (("<=", True), ("<", False)):
        if text.startswith(op):
            return Interval(None, text[len(op) :].strip(), False, upper_inc)
    if ".." in text and not re.fullmatch(r"-?[0-9]+\.[0-9]+", text):
        lower, upper = (part.strip() for part in text.split("..", 1))
        if upper == "*":
            return Interval(lower, None, True, False)
        return Interval(lower, upper)
    if re.fullmatch(r"-?[0-9.]+|P[0-9A-Z]+", text):
        return Interval(text, text)
    message = f"cannot read the interval {raw!r}"
    raise reader.fail(message) if reader else TemplateBuildError(message)


def primitive_node(raw: str, owner: str, attribute: str, reader: _Cadl) -> Node:
    """A C_PRIMITIVE_OBJECT from the raw text of a primitive constraint."""
    text = raw.strip()
    if text.startswith('"'):
        values = re.findall(r'"((?:[^"\\]|\\.)*)"', text)
        return Node("primitive", "STRING", item=("C_STRING", ("list", tuple(values))))
    if text.startswith("/") and text.endswith("/"):
        return Node("primitive", "STRING", item=("C_STRING", ("pattern", text[1:-1])))
    if text.lower() in {"true", "false", "true, false", "false, true"}:
        valid = {part.strip().lower() for part in text.split(",")}
        return Node("primitive", "BOOLEAN", item=("C_BOOLEAN", ("true" in valid, "false" in valid)))
    duration = re.fullmatch(r"(P[YMWDTHS]*)?\s*/?\s*(\|[^|]*\|)?", text)
    if duration and (duration.group(1) or (duration.group(2) and "P" in duration.group(2))):
        pattern = duration.group(1)
        span = parse_interval(duration.group(2), reader) if duration.group(2) else None
        return Node("primitive", "DURATION", item=("C_DURATION", (pattern, span)))
    if text.startswith("|"):
        span = parse_interval(text, reader)
        bounds = (span.lower or "", span.upper or "")
        real = owner in _REAL_OWNERS or any(re.search(r"[0-9]\.[0-9]", b) for b in bounds)
        kind = ("REAL", "C_REAL") if real else ("INTEGER", "C_INTEGER")
        return Node("primitive", kind[0], item=(kind[1], ("range", span)))
    raise reader.fail(f"primitive constraint {raw!r} of {owner}.{attribute} is not supported")


class _Dadl:
    """A reader of the dADL that C_DV_QUANTITY and the term definitions use."""

    def __init__(self, text: str, pos: int, archetype_id: str) -> None:
        self.text = text
        self.pos = pos
        self.start = pos
        self.archetype_id = archetype_id

    def fail(self, message: str) -> TemplateBuildError:
        return TemplateBuildError(f"{self.archetype_id}: dADL {message} at offset {self.pos}")

    def skip(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def value(self) -> tuple[Any, int]:
        """Read ``< ... >`` at the position; return the value and the characters read."""
        found = self.block()
        return found, self.pos - self.start

    def block(self) -> Any:
        self.skip()
        if self.text[self.pos] != "<":
            raise self.fail("expected <")
        self.pos += 1
        self.skip()
        char = self.text[self.pos]
        result: Any
        if char == '"':
            result = self.string()
            self.skip()
            if self.text[self.pos] == ",":
                raise self.fail("string lists are not supported")
        elif char == "[" and self.text.startswith('["', self.pos):
            result = {}
            while self.text.startswith('["', self.pos):
                self.pos += 1
                key = self.string()
                if self.text[self.pos] != "]":
                    raise self.fail("expected ]")
                self.pos += 1
                self.equals()
                result[key] = self.block()
                self.skip()
        elif char == "[":
            end = self.text.index("]", self.pos)
            result = self.text[self.pos + 1 : end]
            self.pos = end + 1
        elif char == "|":
            end = self.text.index("|", self.pos + 1)
            result = self.text[self.pos : end + 1]
            self.pos = end + 1
        else:
            result = {}
            while re.match(r"[a-z_]", self.text[self.pos]):
                match = re.compile(r"[a-z_][a-z0-9_]*").match(self.text, self.pos)
                assert match is not None
                self.pos = match.end()
                self.equals()
                result[match.group(0)] = self.block()
                self.skip()
        self.skip()
        if self.text[self.pos] != ">":
            raise self.fail(f"expected >, found {self.text[self.pos : self.pos + 20]!r}")
        self.pos += 1
        return result

    def equals(self) -> None:
        self.skip()
        if self.text[self.pos] != "=":
            raise self.fail("expected =")
        self.pos += 1

    def string(self) -> str:
        if self.text[self.pos] != '"':
            raise self.fail("expected a string")
        out: list[str] = []
        index = self.pos + 1
        while True:
            char = self.text[index]
            if char == "\\":
                out.append(self.text[index + 1])
                index += 2
                continue
            if char == '"':
                break
            out.append(char)
            index += 1
        self.pos = index + 1
        return "".join(out)


@dataclass(frozen=True)
class Archetype:
    """A parsed ADL 1.4 archetype: its ID, definition and English terms."""

    archetype_id: str
    definition: Node
    terms: Mapping[str, Mapping[str, str]]


def parse_adl(adl: str) -> Archetype:
    """Parse the definition and the English term definitions of an ADL 1.4 archetype.

    Raises:
        TemplateBuildError: a construct the generator does not support.
    """
    text = _normalise(adl)
    archetype_id = archetype_id_of(text)
    definition = _strip_comments(_section(text, "definition", ("ontology", "invariant")))
    reader = _Cadl(definition, archetype_id)
    root = reader.object("", "")
    reader.skip()
    if reader.pos != len(reader.text):
        raise reader.fail("text after the root node")
    _resolve_use_nodes(root, root, archetype_id)
    ontology = _section(text, "ontology", ())
    terms = _english_terms(ontology, archetype_id)
    return Archetype(archetype_id, root, terms)


def _english_terms(ontology: str, archetype_id: str) -> Mapping[str, Mapping[str, str]]:
    match = re.search(r"term_definitions\s*=\s*", ontology)
    if match is None:
        raise TemplateBuildError(f"{archetype_id}: no term definitions")
    document, _ = _Dadl(ontology, match.end(), archetype_id).value()
    language = document.get(LANGUAGE)
    if not isinstance(language, dict) or "items" not in language:
        raise TemplateBuildError(f"{archetype_id}: no {LANGUAGE!r} term definitions")
    return {code: dict(items) for code, items in language["items"].items()}


def _find(root: Node, path: str, archetype_id: str) -> tuple[Attribute, int]:
    """The attribute holding the node at ``path`` and the node's index in it."""
    steps = re.findall(r"/([a-z_]+)\[([^\]]+)\]", path)
    if "".join(f"/{a}[{n}]" for a, n in steps) != path or not steps:
        raise TemplateBuildError(f"{archetype_id}: cannot read the path {path!r}")
    node = root
    found: tuple[Attribute, int] | None = None
    for attribute_name, node_id in steps:
        found = None
        for attribute in node.attributes:
            if attribute.name != attribute_name:
                continue
            for index, child in enumerate(attribute.children):
                if child.node_id == node_id:
                    found = (attribute, index)
        if found is None:
            raise TemplateBuildError(f"{archetype_id}: no node at {path!r}")
        node = found[0].children[found[1]]
    assert found is not None
    return found


def _resolve_use_nodes(node: Node, root: Node, archetype_id: str) -> None:
    for attribute in node.attributes:
        for index, child in enumerate(attribute.children):
            if child.kind == "use_node":
                holder, position = _find(root, str(child.item), archetype_id)
                target = holder.children[position]
                if target.rm_type != child.rm_type or target.kind == "use_node":
                    raise TemplateBuildError(f"{archetype_id}: use_node {child.item} is not usable")
                attribute.children[index] = copy.deepcopy(target)
            else:
                _resolve_use_nodes(child, root, archetype_id)


# --- assembling the template --------------------------------------------------


def _git(mirror: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(mirror), *args], check=True, capture_output=True).stdout


def git_blob_id(data: bytes) -> str:
    """The git blob ID of ``data``."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def every_archetype(root_id: str = ROOT, placements: Sequence[Placement] = CONTENT) -> list[str]:
    """Every archetype ID the template uses, root first, in template order."""
    found = [root_id]

    def visit(placement: Placement) -> None:
        found.append(placement.archetype_id)
        for child in placement.slots.values():
            visit(child)

    for placement in placements:
        visit(placement)
    return found


def read_archetypes(
    mirror: Path, manifest: Mapping[str, Any], commit: str = MIRROR_COMMIT
) -> dict[str, tuple[bytes, Archetype]]:
    """Read and parse every archetype of the template at ``commit``.

    Raises:
        TemplateBuildError: an archetype is missing, its blob differs from the
            manifest, or it cannot be parsed.
    """
    if manifest.get("commit") != commit:
        raise TemplateBuildError(f"the manifest is for {manifest.get('commit')}, not {commit}")
    found: dict[str, tuple[bytes, Archetype]] = {}
    for archetype_id in every_archetype():
        entry = manifest["archetypes"].get(archetype_id)
        if entry is None:
            raise TemplateBuildError(f"{archetype_id} is not in the mirror at {commit[:7]}")
        data = _git(mirror, "cat-file", "blob", f"{commit}:{entry['path']}")
        if git_blob_id(data) != entry["git_blob"]:
            raise TemplateBuildError(f"{archetype_id}: the git blob differs from the manifest")
        parsed = parse_adl(data.decode("utf-8"))
        if parsed.archetype_id != archetype_id:
            raise TemplateBuildError(f"{entry['path']} holds {parsed.archetype_id}")
        found[archetype_id] = (data, parsed)
    return found


def _root_of(archetype: Archetype, occurrences: Interval) -> Node:
    node = copy.deepcopy(archetype.definition)
    node.kind = "root"
    node.item = archetype.archetype_id
    node.occurrences = occurrences
    node.terms = archetype.terms
    return node


def place(placement: Placement, archetypes: Mapping[str, Archetype], occurrences: Interval) -> Node:
    """The archetype root of ``placement`` with its slots filled, checked against each slot."""
    archetype = archetypes[placement.archetype_id]
    node = _root_of(archetype, occurrences)
    for path, child in placement.slots.items():
        holder, index = _find(node, path, archetype.archetype_id)
        slot = holder.children[index]
        if slot.kind != "slot":
            raise TemplateBuildError(f"{archetype.archetype_id}{path} is not a slot")
        if slot.rm_type != archetypes[child.archetype_id].definition.rm_type:
            raise TemplateBuildError(f"{child.archetype_id} is not a {slot.rm_type}")
        if not any(re.fullmatch(pattern, child.archetype_id) for pattern in slot.item):
            raise TemplateBuildError(
                f"the slot {archetype.archetype_id}{path} does not admit {child.archetype_id}"
            )
        holder.children[index] = place(child, archetypes, slot.occurrences)
    return node


def assemble(
    archetypes: Mapping[str, Archetype],
    root_id: str = ROOT,
    placements: Sequence[Placement] = CONTENT,
) -> Node:
    """The template's definition: the root archetype with its content and filled slots."""
    root = _root_of(archetypes[root_id], ONE)
    if any(attribute.name == "content" for attribute in root.attributes):
        raise TemplateBuildError(f"{root_id} constrains content; the generator expects it open")
    many = Interval("0", None, True, False)
    content = Attribute(
        "content",
        [place(placement, archetypes, many) for placement in placements],
        cardinality=(many, False, False),
        multiple=True,
    )
    root.attributes.append(content)
    return root


# --- writing the OPT ----------------------------------------------------------


class _Writer:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def open(self, depth: int, tag: str, attributes: str = "") -> None:
        self.lines.append(f"{'  ' * depth}<{tag}{attributes}>")

    def close(self, depth: int, tag: str) -> None:
        self.lines.append(f"{'  ' * depth}</{tag}>")

    def leaf(self, depth: int, tag: str, text: str | None, attributes: str = "") -> None:
        if text is None or text == "":
            self.lines.append(f"{'  ' * depth}<{tag}{attributes}/>")
        else:
            self.lines.append(f"{'  ' * depth}<{tag}{attributes}>{escape(text)}</{tag}>")


def _interval(w: _Writer, depth: int, tag: str, interval: Interval) -> None:
    w.open(depth, tag)
    if interval.lower is not None:
        w.leaf(depth + 1, "lower_included", str(interval.lower_included).lower())
    if interval.upper is not None:
        w.leaf(depth + 1, "upper_included", str(interval.upper_included).lower())
    w.leaf(depth + 1, "lower_unbounded", str(interval.lower is None).lower())
    w.leaf(depth + 1, "upper_unbounded", str(interval.upper is None).lower())
    if interval.lower is not None:
        w.leaf(depth + 1, "lower", interval.lower)
    if interval.upper is not None:
        w.leaf(depth + 1, "upper", interval.upper)
    w.close(depth, tag)


def _xsi(kind: str) -> str:
    return f' xsi:type="{kind}"'


def _object(w: _Writer, depth: int, tag: str, node: Node, owner: str, attribute: str) -> None:
    xsi = {
        "complex": "C_COMPLEX_OBJECT",
        "primitive": "C_PRIMITIVE_OBJECT",
        "slot": "ARCHETYPE_SLOT",
        "code_phrase": "C_CODE_PHRASE",
        "quantity": "C_DV_QUANTITY",
        "root": "C_ARCHETYPE_ROOT",
    }[node.kind]
    w.open(depth, tag, "" if tag == "definition" else _xsi(xsi))
    inner = depth + 1
    w.leaf(inner, "rm_type_name", node.rm_type)
    _interval(w, inner, "occurrences", node.occurrences)
    w.leaf(inner, "node_id", "at0000" if node.kind == "root" else node.node_id)
    if node.kind in {"complex", "root"}:
        for child_attribute in node.attributes:
            _attribute(w, inner, node.rm_type, child_attribute)
    if node.kind == "root":
        w.open(inner, "archetype_id")
        w.leaf(inner + 1, "value", str(node.item))
        w.close(inner, "archetype_id")
        for code in sorted(node.terms, key=_code_key):
            w.open(inner, "term_definitions", f' code="{code}"')
            for key in sorted(node.terms[code]):
                w.leaf(inner + 1, "items", node.terms[code][key], f' id="{key}"')
            w.close(inner, "term_definitions")
    elif node.kind == "primitive":
        _primitive(w, inner, node.item)
    elif node.kind == "slot":
        for pattern in node.item:
            _include(w, inner, pattern)
    elif node.kind == "code_phrase":
        terminology, codes = node.item
        w.open(inner, "terminology_id")
        w.leaf(inner + 1, "value", terminology)
        w.close(inner, "terminology_id")
        for code in codes:
            w.leaf(inner, "code_list", code)
    elif node.kind == "quantity":
        prop, items = node.item
        if prop is not None:
            terminology, code = str(prop).split("::", 1)
            w.open(inner, "property")
            w.open(inner + 1, "terminology_id")
            w.leaf(inner + 2, "value", terminology)
            w.close(inner + 1, "terminology_id")
            w.leaf(inner + 1, "code_string", code)
            w.close(inner, "property")
        for units, magnitude, precision in items:
            w.open(inner, "list")
            if magnitude is not None:
                _interval(w, inner + 1, "magnitude", magnitude)
            if precision is not None:
                _interval(w, inner + 1, "precision", precision)
            w.leaf(inner + 1, "units", units)
            w.close(inner, "list")
    w.close(depth, tag)


def _code_key(code: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"[0-9]+", code))


def _include(w: _Writer, depth: int, pattern: str) -> None:
    w.open(depth, "includes")
    w.open(depth + 1, "expression", _xsi("EXPR_BINARY_OPERATOR"))
    d = depth + 2
    w.leaf(d, "type", "Boolean")
    w.leaf(d, "operator", "2007")
    w.leaf(d, "precedence_overridden", "false")
    w.open(d, "left_operand", _xsi("EXPR_LEAF"))
    w.leaf(d + 1, "type", "String")
    w.leaf(d + 1, "item", "archetype_id/value", _xsi("xsd:string"))
    w.leaf(d + 1, "reference_type", "attribute")
    w.close(d, "left_operand")
    w.open(d, "right_operand", _xsi("EXPR_LEAF"))
    w.leaf(d + 1, "type", "C_STRING")
    w.open(d + 1, "item", _xsi("C_STRING"))
    w.leaf(d + 2, "pattern", pattern)
    w.close(d + 1, "item")
    w.leaf(d + 1, "reference_type", "constraint")
    w.close(d, "right_operand")
    w.close(depth + 1, "expression")
    w.close(depth, "includes")


def _primitive(w: _Writer, depth: int, item: tuple[str, Any]) -> None:
    kind, payload = item
    w.open(depth, "item", _xsi(kind))
    if kind == "C_STRING":
        how, value = payload
        if how == "pattern":
            w.leaf(depth + 1, "pattern", value)
        else:
            for entry in value:
                w.leaf(depth + 1, "list", entry)
    elif kind == "C_BOOLEAN":
        w.leaf(depth + 1, "true_valid", str(payload[0]).lower())
        w.leaf(depth + 1, "false_valid", str(payload[1]).lower())
    elif kind == "C_DURATION":
        pattern, span = payload
        if pattern:
            w.leaf(depth + 1, "pattern", pattern)
        if span is not None:
            _interval(w, depth + 1, "range", span)
    else:  # C_INTEGER, C_REAL
        _, span = payload
        _interval(w, depth + 1, "range", span)
    w.close(depth, "item")


def _attribute(w: _Writer, depth: int, owner: str, attribute: Attribute) -> None:
    existence = attribute.existence
    if existence is None:
        generic = "DV_INTERVAL" if owner.startswith("DV_INTERVAL<") else owner
        default = _EXISTENCE.get((generic, attribute.name))
        if default is None:
            raise TemplateBuildError(f"no RM existence known for {owner}.{attribute.name}")
        existence = Interval(str(default[0]), str(default[1]))
    kind = "C_MULTIPLE_ATTRIBUTE" if attribute.multiple else "C_SINGLE_ATTRIBUTE"
    w.open(depth, "attributes", _xsi(kind))
    w.leaf(depth + 1, "rm_attribute_name", attribute.name)
    _interval(w, depth + 1, "existence", existence)
    for child in attribute.children:
        _object(w, depth + 1, "children", child, owner, attribute.name)
    if attribute.multiple:
        interval, ordered, unique = attribute.cardinality or (
            Interval("0", None, True, False),
            False,
            False,
        )
        w.open(depth + 1, "cardinality")
        w.leaf(depth + 2, "is_ordered", str(ordered).lower())
        w.leaf(depth + 2, "is_unique", str(unique).lower())
        _interval(w, depth + 2, "interval", interval)
        w.close(depth + 1, "cardinality")
    w.close(depth, "attributes")


def render(definition: Node, sources: Mapping[str, Mapping[str, str]]) -> bytes:
    """The OPT 1.4 document of the template.

    ``sources`` maps each archetype ID to the facts recorded in the
    description (``revision``, ``git_blob``).
    """
    w = _Writer()
    w.lines.append('<?xml version="1.0" encoding="utf-8"?>')
    w.open(
        0,
        "template",
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        ' xmlns:xsd="http://www.w3.org/2001/XMLSchema"'
        ' xmlns="http://schemas.openehr.org/v1"',
    )
    w.open(1, "language")
    w.open(2, "terminology_id")
    w.leaf(3, "value", "ISO_639-1")
    w.close(2, "terminology_id")
    w.leaf(2, "code_string", LANGUAGE)
    w.close(1, "language")
    w.open(1, "description")
    w.leaf(2, "original_author", "ehr-strata project", ' id="name"')
    w.leaf(2, "lifecycle_state", "in_development")
    w.leaf(2, "other_details", "CC BY-SA 4.0", ' id="licence"')
    w.leaf(2, "other_details", "scripts/build_project_template.py", ' id="generator"')
    w.leaf(
        2, "other_details", f"https://github.com/openEHR/CKM-mirror@{MIRROR_COMMIT}", ' id="source"'
    )
    for archetype_id in sorted(sources):
        facts = sources[archetype_id]
        w.leaf(
            2,
            "other_details",
            f"revision {facts['revision']}, git blob {facts['git_blob']}",
            f' id="archetype:{archetype_id}"',
        )
    w.open(2, "details")
    w.open(3, "language")
    w.open(4, "terminology_id")
    w.leaf(5, "value", "ISO_639-1")
    w.close(4, "terminology_id")
    w.leaf(4, "code_string", LANGUAGE)
    w.close(3, "language")
    w.leaf(
        3,
        "purpose",
        "Synthetic test data for ehr-strata: one composition template that holds an entry "
        "for each tier of the project's tier model. Not for clinical use.",
    )
    w.leaf(
        3,
        "use",
        "Generated from the openEHR CKM mirror at the pinned commit by "
        "scripts/build_project_template.py; do not edit by hand (ADR-0026).",
    )
    w.close(2, "details")
    w.close(1, "description")
    w.open(1, "uid")
    w.leaf(2, "value", TEMPLATE_UID)
    w.close(1, "uid")
    w.open(1, "template_id")
    w.leaf(2, "value", TEMPLATE_ID)
    w.close(1, "template_id")
    w.leaf(1, "concept", CONCEPT)
    _object(w, 1, "definition", definition, "", "")
    w.close(0, "template")
    return ("\n".join(w.lines) + "\n").encode("utf-8")


def build(mirror: Path, manifest_path: Path = DEFAULT_MANIFEST) -> bytes:
    """Build the OPT from the mirror clone ``mirror``."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    read = read_archetypes(mirror, manifest)
    archetypes = {key: parsed for key, (_, parsed) in read.items()}
    sources = {
        key: {
            "revision": manifest["archetypes"][key]["revision"],
            "git_blob": manifest["archetypes"][key]["git_blob"],
        }
        for key in read
    }
    return render(assemble(archetypes), sources)


def iter_archetype_ids(opt: bytes) -> Iterator[str]:
    """The archetype IDs of the C_ARCHETYPE_ROOT nodes of an OPT, in document order."""
    yield from re.findall(r"<archetype_id>\s*<value>([^<]+)</value>", opt.decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mirror", type=Path, required=True, help="clone of the CKM mirror")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--verify", action="store_true", help="compare with --output, write nothing"
    )
    args = parser.parse_args(argv)
    try:
        opt = build(args.mirror, args.manifest)
    except (TemplateBuildError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.verify:
        if not args.output.is_file() or args.output.read_bytes() != opt:
            print(f"{args.output} differs from what the generator writes", file=sys.stderr)
            return 1
        print(f"{args.output}: up to date ({hashlib.sha256(opt).hexdigest()})")
        return 0
    args.output.write_bytes(opt)
    print(f"wrote {args.output} ({hashlib.sha256(opt).hexdigest()})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
