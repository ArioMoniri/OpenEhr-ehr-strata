"""A read-only view of an EHRbase web template (issue 8).

The web template is what EHRbase 2.40.0 returns for
``GET /rest/openehr/v1/definition/template/adl1.4/{template_id}`` with
``Accept: application/json``. The builders take every node id, name, AQL
path, cardinality and allowed value from it; none is written in their code.

A node is addressed by the ``id`` values of the web template, from the child
of the root down, as in the FLAT format: ``("problem_list",
"problem_diagnosis", "problem_diagnosis_name")``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

# One step of an AQL path: an attribute with an optional predicate in brackets.
_STEP = re.compile(r"([a-z_]+)(?:\[([^\]]*)\])?")
_NAME_PREDICATE = re.compile(r"^(\S+) and name/value='((?:[^'\\]|\\.)*)'$")


class TemplateViolation(ValueError):
    """A value or structure the template does not allow; raised before anything is sent."""


@dataclass(frozen=True)
class Step:
    """One step of an AQL path: ``attribute[node_id and name/value='name']``."""

    attribute: str
    node_id: str | None
    name: str | None


def parse_aql_path(aql_path: str) -> tuple[Step, ...]:
    """Split a web template ``aqlPath`` into its steps.

    Raises:
        TemplateViolation: the path is not of the form the web template uses.
    """
    if not aql_path.startswith("/"):
        raise TemplateViolation(f"not an absolute AQL path: {aql_path!r}")
    steps = []
    for raw in _split(aql_path[1:]):
        match = _STEP.fullmatch(raw)
        if match is None:
            raise TemplateViolation(f"cannot read the step {raw!r} of {aql_path!r}")
        attribute, predicate = match.groups()
        node_id: str | None = None
        name: str | None = None
        if predicate is not None:
            named = _NAME_PREDICATE.fullmatch(predicate)
            if named is not None:
                node_id, name = named.group(1), named.group(2).replace("\\'", "'")
            else:
                node_id = predicate
        steps.append(Step(attribute, node_id, name))
    return tuple(steps)


def _split(path: str) -> Iterator[str]:
    """Split on ``/`` outside brackets and quotes."""
    depth = 0
    quoted = False
    start = 0
    for index, char in enumerate(path):
        if char == "'" and depth:
            quoted = not quoted
        elif char == "[" and not quoted:
            depth += 1
        elif char == "]" and not quoted:
            depth -= 1
        elif char == "/" and depth == 0:
            yield path[start:index]
            start = index + 1
    yield path[start:]


@dataclass(frozen=True)
class WebTemplateNode:
    """One node of a web template, as EHRbase gives it."""

    id: str
    name: str
    rm_type: str
    node_id: str | None
    min: int
    max: int
    aql_path: str
    in_context: bool
    inputs: tuple[Mapping[str, Any], ...]
    children: tuple[WebTemplateNode, ...] = field(repr=False)

    @property
    def is_locatable(self) -> bool:
        """Whether the node is an archetyped or at-coded node (a step with a node id)."""
        return self.node_id is not None and self.aql_path != "" and "[" in self.last_step

    @property
    def last_step(self) -> str:
        """The last step of the AQL path, or of the ELEMENT path for a data value node."""
        return list(_split(self.element_path or "/"))[-1]

    @property
    def element_path(self) -> str:
        """The AQL path of the node itself; for a data value, that of its ELEMENT."""
        if self.rm_type.startswith("DV_") and self.aql_path.endswith("/value"):
            return self.aql_path[: -len("/value")]
        return self.aql_path

    def child(self, child_id: str) -> WebTemplateNode:
        """Return the child with web template ``id`` ``child_id``.

        Raises:
            TemplateViolation: there is no such child.
        """
        for candidate in self.children:
            if candidate.id == child_id:
                return candidate
        known = ", ".join(c.id for c in self.children)
        raise TemplateViolation(f"no node {child_id!r} under {self.id!r} (has: {known})")


def _node(document: Mapping[str, Any]) -> WebTemplateNode:
    return WebTemplateNode(
        id=str(document["id"]),
        name=str(document.get("name", document["id"])),
        rm_type=str(document["rmType"]),
        node_id=document.get("nodeId"),
        min=int(document.get("min", 0)),
        max=int(document.get("max", -1)),
        aql_path=str(document.get("aqlPath", "")),
        in_context=bool(document.get("inContext", False)),
        inputs=tuple(document.get("inputs", ())),
        children=tuple(_node(child) for child in document.get("children", ())),
    )


@dataclass(frozen=True)
class WebTemplate:
    """A parsed web template."""

    template_id: str
    default_language: str
    root: WebTemplateNode

    @classmethod
    def from_json(cls, document: Mapping[str, Any]) -> WebTemplate:
        """Read the JSON document EHRbase returns for a web template.

        Raises:
            TemplateViolation: the document is not a web template of a COMPOSITION.
        """
        try:
            root = _node(document["tree"])
            template_id = str(document["templateId"])
        except (KeyError, TypeError) as exc:
            raise TemplateViolation(f"not a web template: missing {exc}") from None
        if root.rm_type != "COMPOSITION" or root.node_id is None:
            raise TemplateViolation(
                f"the web template of {template_id!r} is rooted in {root.rm_type}, "
                "not an archetyped COMPOSITION"
            )
        return cls(template_id, str(document.get("defaultLanguage", "en")), root)

    def node(self, *ids: str) -> WebTemplateNode:
        """Return the node at the web template ``id`` path ``ids`` below the root.

        Raises:
            TemplateViolation: the path names a node the template does not have.
        """
        node = self.root
        for child_id in ids:
            node = node.child(child_id)
        return node

    def walk(self) -> Iterator[tuple[tuple[str, ...], WebTemplateNode]]:
        """Every node below the root, depth first, with its ``id`` path."""

        def visit(
            node: WebTemplateNode, ids: tuple[str, ...]
        ) -> Iterator[tuple[tuple[str, ...], WebTemplateNode]]:
            for child in node.children:
                child_ids = (*ids, child.id)
                yield child_ids, child
                yield from visit(child, child_ids)

        yield from visit(self.root, ())

    def locatable_paths(self) -> frozenset[str]:
        """Every path to a LOCATABLE that the web template describes, prefixes included.

        For a data value node this is the path of its ELEMENT. The prefixes are
        the RM structure nodes (ITEM_TREE, HISTORY, EVENT) that the web
        template folds into its children's paths.
        """
        found: set[str] = set()
        for _, node in self.walk():
            steps = parse_aql_path(node.element_path) if node.element_path else ()
            prefix = ""
            for step in steps:
                if step.node_id is None:
                    break
                prefix += f"/{step.attribute}[{_predicate(step)}]"
                found.add(prefix)
        return frozenset(found)

    def locatable_names(self) -> Mapping[str, str]:
        """The name of every LOCATABLE the web template names, by path without name predicates."""
        names: dict[str, str] = {}
        for _, node in self.walk():
            if node.is_locatable:
                names[_without_names(node.element_path)] = node.name
        return names


def _predicate(step: Step) -> str:
    if step.name is None:
        return str(step.node_id)
    escaped = step.name.replace("'", "\\'")
    return f"{step.node_id} and name/value='{escaped}'"


def _without_names(aql_path: str) -> str:
    return "".join(
        f"/{step.attribute}[{step.node_id}]" if step.node_id else f"/{step.attribute}"
        for step in parse_aql_path(aql_path)
    )
