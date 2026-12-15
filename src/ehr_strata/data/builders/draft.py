"""Canonical JSON compositions from plain values, shaped by a web template (issue 8).

A ``CompositionDraft`` collects values by web template ``id`` path, checks
each against the web template as it is set, and renders the composition in
canonical JSON on ``build``, which also checks that every mandatory node is
there. Nothing is sent anywhere: a value the template does not allow raises
``TemplateViolation`` before any HTTP call (ADR-0004, step 1).

Where the RM structure comes from:

- Every node id, node name and attribute is read from the web template's
  ``aqlPath`` of the node and of its parent. The web template folds the RM
  structure nodes (``ITEM_TREE``, ``HISTORY``, ``EVENT``) into its children's
  paths; they are rebuilt from those path steps. Their RM type follows from
  the reference model (the ``data`` of an ``OBSERVATION`` is a ``HISTORY``,
  and so on), not from the archetype.
- Each node is written once: a draft holds at most one instance of a node,
  so a node the template allows more than once is still written once.
- The text of every ELEMENT and LOCATABLE name is the web template's
  ``name``. The structure nodes that the web template does not describe get
  their RM type as name (``"Tree"``, ``"History"``, ``"Event"``): their names
  are not constrained by the template and EHRbase 2.40.0 accepts any.

Only synthetic data may be written: every free text (a ``DV_TEXT`` whose
value is not fixed by the template), the composer and the name of a relative
must begin with ``SYNTHETIC``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ehr_strata.data.builders.terminology import OPENEHR, RELATIONSHIPS, SETTINGS
from ehr_strata.data.builders.web_template import (
    Step,
    TemplateViolation,
    WebTemplate,
    WebTemplateNode,
    parse_aql_path,
)

SYNTHETIC_MARKER = "SYNTHETIC"
"""Prefix that every free text a builder writes must carry."""

RM_VERSION = "1.0.4"
"""Reference model release written into ``archetype_details``."""

ANY_ACTION = "/.*/"
"""``ACTIVITY.action_archetype_id`` written when the archetype does not constrain it."""

_ENTRY_TYPES = frozenset({"OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"})
_STRUCTURE_TYPES = _ENTRY_TYPES | {"SECTION", "CLUSTER", "EVENT", "POINT_EVENT", "ACTIVITY"}
_LIST_ATTRIBUTES = frozenset({"content", "items", "events", "activities"})
# The RM type of a structure node the web template folds into a path, by the
# RM type of its parent and the attribute that holds it.
_FOLDED: Mapping[tuple[str, str], tuple[str, str]] = {
    ("OBSERVATION", "data"): ("HISTORY", "History"),
    ("OBSERVATION", "protocol"): ("ITEM_TREE", "Tree"),
    ("HISTORY", "events"): ("POINT_EVENT", "Event"),
    ("POINT_EVENT", "data"): ("ITEM_TREE", "Tree"),
    ("POINT_EVENT", "state"): ("ITEM_TREE", "Tree"),
    ("EVALUATION", "data"): ("ITEM_TREE", "Tree"),
    ("EVALUATION", "protocol"): ("ITEM_TREE", "Tree"),
    ("INSTRUCTION", "protocol"): ("ITEM_TREE", "Tree"),
    ("ACTIVITY", "description"): ("ITEM_TREE", "Tree"),
    ("ACTION", "description"): ("ITEM_TREE", "Tree"),
    ("ACTION", "protocol"): ("ITEM_TREE", "Tree"),
    ("ADMIN_ENTRY", "data"): ("ITEM_TREE", "Tree"),
}


class NotSyntheticError(ValueError):
    """A free text that is not marked synthetic: only synthetic data may be written."""


def _require_synthetic(text: str, what: str) -> None:
    if not text.startswith(SYNTHETIC_MARKER):
        raise NotSyntheticError(
            f"{what} {text!r} does not begin with {SYNTHETIC_MARKER!r}; "
            "only synthetic data may be written"
        )


def _require_aware(value: datetime, what: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise TemplateViolation(f"{what} {value.isoformat()} has no time zone")


# --- values ------------------------------------------------------------------


@dataclass(frozen=True)
class Text:
    """A ``DV_TEXT``. Free text must begin with ``SYNTHETIC``."""

    value: str


@dataclass(frozen=True)
class Coded:
    """A ``DV_CODED_TEXT`` from the template's list, given by its code or its label."""

    value: str


@dataclass(frozen=True)
class Quantity:
    """A ``DV_QUANTITY``: a number and units the template allows."""

    magnitude: float
    unit: str


@dataclass(frozen=True)
class DateTime:
    """A ``DV_DATE_TIME``; the time zone is required."""

    value: datetime


@dataclass(frozen=True)
class Term:
    """A ``DV_CODED_TEXT`` whose code is from an external terminology (issue 125).

    Written where the template has a free ``DV_TEXT`` (a ``DV_CODED_TEXT`` is
    a ``DV_TEXT``). ``value`` is the display text and must begin with
    ``SYNTHETIC``; ``terminology`` and ``code`` are copied from a primary
    source (for example a MONDO identifier of the variant catalogue).
    """

    value: str
    terminology: str
    code: str


@dataclass(frozen=True)
class Parsable:
    """A ``DV_PARSABLE``: a value and its formalism (issue 125)."""

    value: str
    formalism: str


DataValue = Text | Coded | Quantity | DateTime | Term | Parsable


@dataclass(frozen=True)
class Relative:
    """The subject of an entry about a relative: ``PARTY_RELATED`` with a coded relationship.

    ``relationship`` is a rubric of the openEHR terminology group "subject
    relationship" (``ehr_strata.data.builders.terminology.RELATIONSHIPS``).
    """

    relationship: str
    name: str = "SYNTHETIC relative"

    def __post_init__(self) -> None:
        """Check the relationship and that the name is synthetic."""
        if self.relationship not in RELATIONSHIPS:
            raise ValueError(
                f"unknown relationship {self.relationship!r}; "
                f"one of: {', '.join(sorted(RELATIONSHIPS))}"
            )
        _require_synthetic(self.name, "the name of the relative")

    def canonical(self) -> dict[str, Any]:
        """The ``PARTY_RELATED`` in canonical JSON."""
        return {
            "_type": "PARTY_RELATED",
            "name": self.name,
            "relationship": _coded_text(
                self.relationship, OPENEHR, RELATIONSHIPS[self.relationship]
            ),
        }


def _code_phrase(terminology: str, code: str) -> dict[str, Any]:
    return {
        "_type": "CODE_PHRASE",
        "terminology_id": {"_type": "TERMINOLOGY_ID", "value": terminology},
        "code_string": code,
    }


def _coded_text(value: str, terminology: str, code: str) -> dict[str, Any]:
    return {
        "_type": "DV_CODED_TEXT",
        "value": value,
        "defining_code": _code_phrase(terminology, code),
    }


def _date_time(value: datetime) -> dict[str, Any]:
    return {"_type": "DV_DATE_TIME", "value": value.isoformat()}


def _text(value: str) -> dict[str, Any]:
    return {"_type": "DV_TEXT", "value": value}


def _input(node: WebTemplateNode, suffix: str | None) -> Mapping[str, Any] | None:
    for candidate in node.inputs:
        if candidate.get("suffix") == suffix:
            return candidate
    return None


def fixed_texts(node: WebTemplateNode) -> tuple[str, ...]:
    """The values a closed ``DV_TEXT`` list of the template allows; empty if the text is free."""
    found = _input(node, None)
    if found is None or found.get("listOpen", True) or "list" not in found:
        return ()
    return tuple(str(item["value"]) for item in found["list"])


def _check_range(node: WebTemplateNode, magnitude: float, unit: Mapping[str, Any]) -> None:
    bounds = unit.get("validation", {}).get("range")
    if not bounds:
        return
    low, high = bounds.get("min"), bounds.get("max")
    low_ok = low is None or (magnitude > low if bounds.get("minOp") == ">" else magnitude >= low)
    high_ok = high is None or (
        magnitude < high if bounds.get("maxOp") == "<" else magnitude <= high
    )
    if not (low_ok and high_ok):
        raise TemplateViolation(
            f"{magnitude} {unit['value']} is out of the range the template allows for "
            f"{node.id!r}: {bounds.get('minOp', '')}{low} .. {bounds.get('maxOp', '')}{high}"
        )


def _canonical_value(node: WebTemplateNode, value: DataValue) -> dict[str, Any]:
    """Check ``value`` against the web template node and return it in canonical JSON."""
    if isinstance(value, Term):
        if node.rm_type != "DV_TEXT" or fixed_texts(node):
            raise TemplateViolation(f"{node.id!r} does not take a free coded text")
        _require_synthetic(value.value, f"the text of {node.id!r}")
        if not value.terminology.strip() or not value.code.strip():
            raise TemplateViolation(f"the code of {node.id!r} needs a terminology and a code")
        return _coded_text(value.value, value.terminology, value.code)
    if isinstance(value, Parsable):
        if node.rm_type != "DV_PARSABLE":
            raise TemplateViolation(f"{node.id!r} takes a {node.rm_type}, not a DV_PARSABLE")
        if not value.value or not value.formalism.strip():
            raise TemplateViolation(f"the value of {node.id!r} needs a value and a formalism")
        return {"_type": "DV_PARSABLE", "value": value.value, "formalism": value.formalism}
    wanted = {
        Text: "DV_TEXT",
        Coded: "DV_CODED_TEXT",
        Quantity: "DV_QUANTITY",
        DateTime: "DV_DATE_TIME",
    }
    if wanted[type(value)] != node.rm_type:
        raise TemplateViolation(f"{node.id!r} takes a {node.rm_type}, not a {wanted[type(value)]}")
    if isinstance(value, Text):
        allowed = fixed_texts(node)
        if allowed:
            if value.value not in allowed:
                raise TemplateViolation(
                    f"{value.value!r} is not one of the texts {node.id!r} allows: {allowed}"
                )
        else:
            _require_synthetic(value.value, f"the free text of {node.id!r}")
        return _text(value.value)
    if isinstance(value, Coded):
        codes = _input(node, "code")
        if codes is None or "list" not in codes:
            raise TemplateViolation(f"{node.id!r} has no list of codes in the web template")
        for item in codes["list"]:
            if value.value in (item["value"], item.get("label")):
                terminology = str(codes.get("terminology", "local"))
                return _coded_text(str(item["label"]).strip(), terminology, str(item["value"]))
        labels = [str(item.get("label", item["value"])).strip() for item in codes["list"]]
        raise TemplateViolation(f"{value.value!r} is not one of the codes of {node.id!r}: {labels}")
    if isinstance(value, Quantity):
        magnitude = value.magnitude
        if isinstance(magnitude, bool) or not isinstance(magnitude, int | float):
            raise TemplateViolation(f"the magnitude of {node.id!r} must be a number")
        if not math.isfinite(magnitude):
            raise TemplateViolation(f"the magnitude of {node.id!r} must be finite")
        units = _input(node, "unit")
        allowed_units = {str(item["value"]): item for item in (units or {}).get("list", ())}
        if value.unit not in allowed_units:
            raise TemplateViolation(
                f"the unit {value.unit!r} is not one {node.id!r} allows: {sorted(allowed_units)}"
            )
        _check_range(node, float(magnitude), allowed_units[value.unit])
        return {"_type": "DV_QUANTITY", "magnitude": float(magnitude), "units": value.unit}
    _require_aware(value.value, f"the time of {node.id!r}")
    return _date_time(value.value)


# --- the draft ---------------------------------------------------------------


class CompositionDraft:
    """A composition of one template, filled in by web template ``id`` paths."""

    def __init__(
        self,
        template: WebTemplate,
        *,
        start_time: datetime,
        setting: str,
        composer: str,
        territory: str,
    ) -> None:
        """Start a composition.

        Args:
            template: the web template of the composition's template.
            start_time: ``context/start_time``; must have a time zone.
            setting: a rubric of the openEHR terminology group "setting".
            composer: the name of the composer; must begin with ``SYNTHETIC``.
            territory: ISO 3166-1 alpha-2 code of the territory.

        Raises:
            TemplateViolation: the start time has no time zone.
            NotSyntheticError: the composer is not marked synthetic.
            ValueError: the setting is not in the openEHR terminology.
        """
        _require_aware(start_time, "the start time")
        if setting not in SETTINGS:
            raise ValueError(f"unknown setting {setting!r}; one of: {', '.join(SETTINGS)}")
        _require_synthetic(composer, "the composer")
        self._template = template
        self._start_time = start_time
        self._setting = setting
        self._composer = composer
        self._territory = territory
        self._values: dict[tuple[str, ...], dict[str, Any]] = {}
        self._subjects: dict[tuple[str, ...], Relative] = {}

    @property
    def template(self) -> WebTemplate:
        """The web template the draft follows."""
        return self._template

    def set(self, ids: Sequence[str], value: DataValue) -> None:
        """Set the data value at the web template ``id`` path ``ids``.

        Raises:
            TemplateViolation: the template has no such node, the node is not
                a data value, the value breaks the template, or it is set already.
            NotSyntheticError: a free text not marked synthetic.
        """
        key = tuple(ids)
        node = self._template.node(*key)
        if not node.rm_type.startswith("DV_"):
            raise TemplateViolation(f"{node.id!r} is a {node.rm_type}, not a data value")
        if key in self._values:
            raise TemplateViolation(
                f"{'/'.join(key)} is set already; the draft writes each node once"
            )
        self._values[key] = _canonical_value(node, value)

    def set_subject(self, ids: Sequence[str], subject: Relative) -> None:
        """Make the entry at ``ids`` about a relative.

        Raises:
            TemplateViolation: the node at ``ids`` is not an entry.
        """
        key = tuple(ids)
        node = self._template.node(*key)
        if node.rm_type not in _ENTRY_TYPES:
            raise TemplateViolation(f"{node.id!r} is a {node.rm_type}, not an entry")
        self._subjects[key] = subject

    def build(self) -> dict[str, Any]:
        """Render the composition in canonical JSON.

        Raises:
            TemplateViolation: a mandatory node is missing, or the template
                has a structure the renderer does not know.
        """
        root = self._template.root
        present = {
            key[:n] for key in (*self._values, *self._subjects) for n in range(1, len(key) + 1)
        }
        composition: dict[str, Any] = {
            "_type": "COMPOSITION",
            "name": _text(root.name),
            "archetype_node_id": root.node_id,
            "archetype_details": {
                "_type": "ARCHETYPED",
                "archetype_id": {"_type": "ARCHETYPE_ID", "value": root.node_id},
                "template_id": {"_type": "TEMPLATE_ID", "value": self._template.template_id},
                "rm_version": RM_VERSION,
            },
            "language": _code_phrase("ISO_639-1", self._template.default_language),
            "territory": _code_phrase("ISO_3166-1", self._territory),
            "category": self._category(),
            "composer": {"_type": "PARTY_IDENTIFIED", "name": self._composer},
            "context": {
                "_type": "EVENT_CONTEXT",
                "start_time": _date_time(self._start_time),
                "setting": _coded_text(self._setting, OPENEHR, SETTINGS[self._setting]),
            },
        }
        self._render_children(root, (), composition, "COMPOSITION", present)
        return composition

    def _category(self) -> dict[str, Any]:
        node = self._template.root.child("category")
        codes = _input(node, "code")
        items = (codes or {}).get("list", ())
        if len(items) != 1:
            raise TemplateViolation(
                "the template does not fix the composition category to one code"
            )
        (item,) = items
        terminology = str((codes or {}).get("terminology", OPENEHR))
        return _coded_text(str(item["label"]), terminology, str(item["value"]))

    def _render_children(
        self,
        node: WebTemplateNode,
        ids: tuple[str, ...],
        target: dict[str, Any],
        target_type: str,
        present: AbstractSet[tuple[str, ...]],
    ) -> None:
        parent_steps = parse_aql_path(node.element_path) if node.aql_path else ()
        for child in node.children:
            child_ids = (*ids, child.id)
            if child_ids not in present:
                if child.min >= 1 and not child.in_context and child.is_locatable:
                    where = "/".join(ids) or "the composition"
                    raise TemplateViolation(
                        f"the mandatory node {child.id!r} ({child.name}) under {where} is missing"
                    )
                continue
            steps = parse_aql_path(child.element_path)
            if steps[: len(parent_steps)] != parent_steps:
                raise TemplateViolation(f"{child.aql_path!r} is not below {node.aql_path!r}")
            folded = steps[len(parent_steps) : -1]
            container, container_type = target, target_type
            for step in folded:
                container, container_type = self._folded(container, container_type, step)
            self._render(child, child_ids, steps[-1], container, container_type, present)

    def _folded(
        self, container: dict[str, Any], container_type: str, step: Step
    ) -> tuple[dict[str, Any], str]:
        """Return the structure node at ``step`` in ``container``, created if needed."""
        rm = _FOLDED.get((container_type, step.attribute))
        if rm is None or step.node_id is None:
            raise TemplateViolation(
                f"cannot rebuild the structure at {step.attribute}[{step.node_id}] "
                f"of a {container_type}"
            )
        rm_type, name = rm
        existing = self._find(container, step)
        if existing is not None:
            return existing, rm_type
        created: dict[str, Any] = {
            "_type": rm_type,
            "name": _text(name),
            "archetype_node_id": step.node_id,
        }
        if rm_type == "ITEM_TREE":
            created["items"] = []
        if rm_type == "HISTORY":
            created["events"] = []
        self._attach(container, step.attribute, created)
        return created, rm_type

    @staticmethod
    def _find(container: dict[str, Any], step: Step) -> dict[str, Any] | None:
        held = container.get(step.attribute)
        candidates: list[dict[str, Any]] = (
            held if isinstance(held, list) else [held] if isinstance(held, dict) else []
        )
        for candidate in candidates:
            if candidate.get("archetype_node_id") == step.node_id:
                return candidate
        return None

    @staticmethod
    def _attach(container: dict[str, Any], attribute: str, value: dict[str, Any]) -> None:
        if attribute in _LIST_ATTRIBUTES:
            container.setdefault(attribute, []).append(value)
        elif attribute in container:
            raise TemplateViolation(f"{attribute} is written twice")
        else:
            container[attribute] = value

    def _render(
        self,
        node: WebTemplateNode,
        ids: tuple[str, ...],
        step: Step,
        container: dict[str, Any],
        container_type: str,
        present: AbstractSet[tuple[str, ...]],
    ) -> None:
        if node.rm_type.startswith("DV_"):
            value = self._values.get(ids)
            if value is None:
                return
            if step.node_id is None:
                # An RM attribute that holds the value itself, such as EVENT.time.
                container[step.attribute] = value
                return
            element = {
                "_type": "ELEMENT",
                "name": _text(node.name),
                "archetype_node_id": step.node_id,
                "value": value,
            }
            self._attach(container, step.attribute, element)
            return
        if node.rm_type == "ELEMENT" and step.node_id is not None:
            self._render_choice(node, ids, step, container)
            return
        if node.rm_type not in _STRUCTURE_TYPES or step.node_id is None:
            raise TemplateViolation(f"the builders cannot write a {node.rm_type} ({node.id!r})")
        rm_type = "POINT_EVENT" if node.rm_type == "EVENT" else node.rm_type
        created: dict[str, Any] = {
            "_type": rm_type,
            "name": _text(node.name),
            "archetype_node_id": step.node_id,
        }
        if not _is_node_code(step.node_id):
            created["archetype_details"] = {
                "_type": "ARCHETYPED",
                "archetype_id": {"_type": "ARCHETYPE_ID", "value": step.node_id},
                "rm_version": RM_VERSION,
            }
        if rm_type in _ENTRY_TYPES:
            created["language"] = _code_phrase("ISO_639-1", self._template.default_language)
            created["encoding"] = _code_phrase("IANA_character-sets", "UTF-8")
            relative = self._subjects.get(ids)
            created["subject"] = relative.canonical() if relative else {"_type": "PARTY_SELF"}
        if rm_type == "INSTRUCTION":
            # RM attribute the web template leaves to the caller; not clinical content.
            created["narrative"] = _text(f"{SYNTHETIC_MARKER} {node.name}")
        if rm_type == "ACTIVITY":
            # Any ACTION archetype may record this activity: the pattern EHRbase writes too.
            created["action_archetype_id"] = ANY_ACTION
        if rm_type in {"SECTION", "CLUSTER"}:
            created["items"] = []
        self._attach(container, step.attribute, created)
        self._render_children(node, ids, created, rm_type, present)
        if rm_type == "OBSERVATION":
            _finish_history(node, created)
        if rm_type == "POINT_EVENT" and "time" not in created:
            raise TemplateViolation(f"the mandatory time of the event {node.id!r} is missing")

    def _render_choice(
        self,
        node: WebTemplateNode,
        ids: tuple[str, ...],
        step: Step,
        container: dict[str, Any],
    ) -> None:
        """Write an ELEMENT whose value may be one of several data value types.

        The web template lists one child per type, each at the ELEMENT's
        ``/value``; exactly one of them may be set.
        """
        chosen = [
            self._values[(*ids, child.id)]
            for child in node.children
            if (*ids, child.id) in self._values
        ]
        if len(chosen) != 1:
            raise TemplateViolation(
                f"the element {node.id!r} takes one value of one type, not {len(chosen)}"
            )
        element = {
            "_type": "ELEMENT",
            "name": _text(node.name),
            "archetype_node_id": step.node_id,
            "value": chosen[0],
        }
        self._attach(container, step.attribute, element)


def _is_node_code(node_id: str) -> bool:
    return node_id.startswith("at") and node_id[2:3].isdigit()


def _finish_history(node: WebTemplateNode, observation: dict[str, Any]) -> None:
    """Set ``HISTORY.origin`` to the earliest event time; every event needs a time."""
    history = observation.get("data")
    if history is None:
        raise TemplateViolation(f"the observation {node.id!r} has no data")
    times = []
    for event in history.get("events", []):
        if "time" not in event:
            raise TemplateViolation(f"the mandatory time of an event of {node.id!r} is missing")
        times.append(event["time"]["value"])
    if not times:
        raise TemplateViolation(f"the observation {node.id!r} has no event")
    history["origin"] = {"_type": "DV_DATE_TIME", "value": min(times, key=datetime.fromisoformat)}
