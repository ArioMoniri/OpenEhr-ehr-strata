"""What each openEHR data value type becomes in a record (ADR-0021).

The flattener trusts the ``_type`` written in the JSON, never the template:
EHRbase stores a value of another type than the template allows without
complaint (``docs/openehr-client.md``). Numbers are kept as numbers and
compared as numbers (rule 5); nothing is converted from one type to another
and nothing is rounded.

=================  ==========================================================
Data value         Becomes
=================  ==========================================================
DV_QUANTITY        ``Quantity(magnitude, units)``; the element's name as code
                   if the name is coded. Precision, accuracy, magnitude
                   status, normal range and reference ranges are dropped.
DV_COUNT           ``Quantity(magnitude, units="")``.
DV_PROPORTION      percent (type 2, denominator 100): ``Quantity(numerator,
                   units="%")``; any other kind: the text
                   ``"<numerator>/<denominator>"``, not a number.
DV_ORDINAL         its symbol as a ``Coded``, and ``Quantity(value,
                   units="", code=symbol)``.
DV_SCALE           as DV_ORDINAL; the value may be fractional.
DV_CODED_TEXT      ``Coded(terminology, code, display=value)``; every
                   ``mappings`` target as a further ``Coded`` (display
                   ``None``, path ``.../value/mappings``).
DV_TEXT            a text item ``(element name, value)``; mappings as above.
DV_PARAGRAPH       one text item per DV_TEXT it holds.
DV_DATE_TIME,      a text item with the value as written; when the ELEMENT
DV_DATE, DV_TIME   is the source of the entry time, that time as well.
DV_DURATION        a text item with the ISO 8601 duration as written; not
                   converted to seconds (a month has no fixed length).
DV_BOOLEAN         a text item ``"true"`` or ``"false"``.
DV_IDENTIFIER      a text item with ``id``; issuer, assigner and type are
                   dropped.
DV_URI,            a text item with the URI.
DV_EHR_URI
DV_PARSABLE        a text item with the value; the formalism is dropped.
DV_MULTIMEDIA      a text item with ``uri`` if it has one; inline data,
                   media type and size are dropped.
DV_STATE           its value as a ``Coded``.
DV_INTERVAL        each bound as the data value it is, at
                   ``.../value/lower`` and ``.../value/upper``; whether a
                   bound is included and unboundedness are dropped.
=================  ==========================================================

Any other ``_type`` is reported as ``unknown_data_value``; a known type
without what it needs as ``malformed_data_value``. Neither raises.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ehr_strata.canonical.diagnostics import Diagnostic, Problem
from ehr_strata.contracts import Coded, Quantity

# The largest integer a float holds exactly; a larger count would be rounded.
_EXACT_INTEGER = 2**53
_PERCENT = 2


@dataclass(slots=True)
class Collected:
    """What has been read from the values of one entry so far."""

    codes: list[Coded] = field(default_factory=list)
    quantities: list[Quantity] = field(default_factory=list)
    text_items: list[tuple[str, str]] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    entry_path: str = ""

    def report(self, path: str, problem: Problem) -> None:
        """Record a diagnostic at ``path`` within the entry."""
        self.diagnostics.append(Diagnostic(path=self.entry_path + path, problem=problem))


def number(value: object) -> float | None:
    """Return ``value`` as a float if it is a JSON number a float holds exactly.

    Booleans, strings, NaN, the infinities and integers beyond 2**53 give
    ``None``: they are rejected, not converted.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return float(value) if abs(value) <= _EXACT_INTEGER else None
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _nonempty(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def coded(value: object, path: str) -> Coded | None:
    """Return the ``Coded`` of a DV_CODED_TEXT, or ``None`` if it has no usable code."""
    if not isinstance(value, Mapping):
        return None
    return code_phrase(value.get("defining_code"), path, _text(value.get("value")))


def code_phrase(value: object, path: str, display: str | None) -> Coded | None:
    """Return the ``Coded`` of a CODE_PHRASE, or ``None`` if terminology or code is missing."""
    if not isinstance(value, Mapping):
        return None
    terminology_id = value.get("terminology_id")
    terminology = (
        _nonempty(terminology_id.get("value")) if isinstance(terminology_id, Mapping) else None
    )
    code = _nonempty(value.get("code_string"))
    if terminology is None or code is None:
        return None
    return Coded(terminology=terminology, code=code, display=display, path=path)


def _mappings(value: Mapping[str, Any], path: str, out: Collected) -> None:
    mappings = value.get("mappings")
    if mappings is None:
        return
    if not isinstance(mappings, list):
        out.report(f"{path}/mappings", "malformed_data_value")
        return
    for mapping in mappings:
        target = mapping.get("target") if isinstance(mapping, Mapping) else None
        found = code_phrase(target, f"{path}/mappings", None)
        if found is None:
            out.report(f"{path}/mappings", "malformed_data_value")
        else:
            out.codes.append(found)


def _format_number(value: object) -> str:
    return json.dumps(value)


@dataclass(frozen=True, slots=True)
class _Element:
    name: str
    name_code: Coded | None


_Reader = Callable[[Mapping[str, Any], _Element, str, Collected, int], bool]


def _read_text(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    text = _text(value.get("value"))
    if text is None:
        return False
    out.text_items.append((element.name, text))
    _mappings(value, path, out)
    return True


def _read_coded_text(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    found = coded(value, path)
    if found is None:
        return False
    out.codes.append(found)
    _mappings(value, path, out)
    return True


def _quantity(
    element: _Element, magnitude: float, units: str, path: str, code: Coded | None
) -> Quantity:
    return Quantity(name=element.name, code=code, magnitude=magnitude, units=units, path=path)


def _read_quantity(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    magnitude = number(value.get("magnitude"))
    units = _text(value.get("units"))
    if magnitude is None or units is None:
        return False
    out.quantities.append(_quantity(element, magnitude, units, path, element.name_code))
    return True


def _read_count(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    raw = value.get("magnitude")
    magnitude = number(raw)
    if magnitude is None or not isinstance(raw, int):
        return False
    out.quantities.append(_quantity(element, magnitude, "", path, element.name_code))
    return True


def _read_proportion(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    numerator_raw, denominator_raw = value.get("numerator"), value.get("denominator")
    numerator, denominator = number(numerator_raw), number(denominator_raw)
    kind = value.get("type")
    if numerator is None or denominator is None or isinstance(kind, bool):
        return False
    if not isinstance(kind, int):
        return False
    if kind == _PERCENT:
        # The RM's invariant for a percent: the denominator is 100.
        if denominator != 100.0:
            return False
        out.quantities.append(_quantity(element, numerator, "%", path, element.name_code))
        return True
    text = f"{_format_number(numerator_raw)}/{_format_number(denominator_raw)}"
    out.text_items.append((element.name, text))
    return True


def _read_ordinal(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    raw = value.get("value")
    magnitude = number(raw)
    if magnitude is None:
        return False
    if value.get("_type") == "DV_ORDINAL" and not isinstance(raw, int):
        return False
    symbol = coded(value.get("symbol"), f"{path}/symbol")
    if symbol is None:
        out.report(f"{path}/symbol", "malformed_data_value")
    else:
        out.codes.append(symbol)
    out.quantities.append(_quantity(element, magnitude, "", path, symbol))
    return True


def _read_string_attribute(attribute: str) -> _Reader:
    def read(
        value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
    ) -> bool:
        text = _text(value.get(attribute))
        if text is None:
            return False
        out.text_items.append((element.name, text))
        return True

    return read


def _read_boolean(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    flag = value.get("value")
    if not isinstance(flag, bool):
        return False
    out.text_items.append((element.name, "true" if flag else "false"))
    return True


def _read_paragraph(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, depth: int
) -> bool:
    items = value.get("items")
    if not isinstance(items, list):
        return False
    for item in items:
        _collect(item, element, f"{path}/items", out, depth + 1)
    return True


def _read_multimedia(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    uri = value.get("uri")
    text = _text(uri.get("value")) if isinstance(uri, Mapping) else None
    if text is not None:
        out.text_items.append((element.name, text))
    return True


def _read_state(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, _: int
) -> bool:
    found = coded(value.get("value"), f"{path}/value")
    if found is None:
        return False
    out.codes.append(found)
    return True


def _read_interval(
    value: Mapping[str, Any], element: _Element, path: str, out: Collected, depth: int
) -> bool:
    for bound in ("lower", "upper"):
        if value.get(bound) is not None:
            _collect(value[bound], element, f"{path}/{bound}", out, depth + 1)
    return True


_READERS: Mapping[str, _Reader] = {
    "DV_TEXT": _read_text,
    "DV_CODED_TEXT": _read_coded_text,
    "DV_QUANTITY": _read_quantity,
    "DV_COUNT": _read_count,
    "DV_PROPORTION": _read_proportion,
    "DV_ORDINAL": _read_ordinal,
    "DV_SCALE": _read_ordinal,
    "DV_DATE_TIME": _read_string_attribute("value"),
    "DV_DATE": _read_string_attribute("value"),
    "DV_TIME": _read_string_attribute("value"),
    "DV_DURATION": _read_string_attribute("value"),
    "DV_BOOLEAN": _read_boolean,
    "DV_IDENTIFIER": _read_string_attribute("id"),
    "DV_URI": _read_string_attribute("value"),
    "DV_EHR_URI": _read_string_attribute("value"),
    "DV_PARSABLE": _read_string_attribute("value"),
    "DV_PARAGRAPH": _read_paragraph,
    "DV_MULTIMEDIA": _read_multimedia,
    "DV_STATE": _read_state,
    "DV_INTERVAL": _read_interval,
}
"""Data value types the flattener reads, by ``_type``. ``DV_INTERVAL<T>`` may
also be written with its parameter, ``DV_INTERVAL<DV_QUANTITY>``."""

MAX_VALUE_DEPTH = 16
"""How deep data values may nest (intervals and paragraphs) before the rest is skipped."""


def _collect(value: object, element: _Element, path: str, out: Collected, depth: int) -> None:
    if depth > MAX_VALUE_DEPTH:
        out.report(path, "too_deep")
        return
    if not isinstance(value, Mapping):
        out.report(path, "malformed_data_value")
        return
    rm_type = value.get("_type")
    if isinstance(rm_type, str) and rm_type.startswith("DV_INTERVAL<"):
        rm_type = "DV_INTERVAL"
    reader = _READERS.get(rm_type) if isinstance(rm_type, str) else None
    if reader is None:
        out.report(path, "unknown_data_value")
        return
    if not reader(value, element, path, out, depth):
        out.report(path, "malformed_data_value")


def collect_element_value(
    value: object, name: str, name_code: Coded | None, path: str, out: Collected
) -> None:
    """Read the data value of an ELEMENT named ``name`` at ``path`` into ``out``.

    ``path`` is the path of the value within the entry (``.../items[<node id>]/value``).
    Never raises; what cannot be read is reported in ``out.diagnostics``.
    """
    _collect(value, _Element(name=name, name_code=name_code), path, out, 0)
