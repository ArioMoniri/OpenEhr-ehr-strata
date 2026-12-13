"""The text form of a canonical record, for embedding and lexical search.

``serialise`` writes one line of parts joined by ``"; "``, always in this
order:

1. the entry name;
2. for an entry about a relative, ``relative: <relationship>``, or the word
   ``relative`` alone when the record names no relationship;
3. the entry date as an ISO 8601 date (``2026-12-01``), in the UTC offset the
   record carries, left out when the record has no entry time;
4. every code of ``codes``, in the order of the tuple;
5. every quantity of ``quantities``, in the order of the tuple, as
   ``name value units``, preceded by the label of its analyte code if there
   is one;
6. every pair of ``text_items``, in the order of the tuple, as
   ``name: value``.

A code is written as its display text, or as ``terminology:code`` when it has
no display. The same label is written only once, however often the record
repeats it. Runs of whitespace inside any value become one space, and a part
that is empty is left out, so the text never has a line break, a double space
or trailing whitespace.

Not serialised: ``qualifiers`` (opaque at-codes; the rules and structured
filters read them), links, folder paths, provenance and identifiers.

The text is **not** where numbers are kept for comparison (SPEC invariant
I3): quantities stay structured in the record and in the store. The numbers
are written here only so that the text reads sensibly; ``format_number`` says
how.

The same record always gives the same text: the order comes only from the
tuples of the record, never from a dict or a set.
"""

from __future__ import annotations

import math
from decimal import Decimal

from ehr_strata.contracts import CanonicalRecord, Coded

DEFAULT_MAX_CHARS = 1000
"""Default length bound of a serialised record, in characters."""

TRUNCATION_SUFFIX = "[truncated]"
"""Last token of a text that was cut to fit the length bound."""

SEPARATOR = "; "

_SIGNIFICANT_DIGITS = 12


def format_number(value: float) -> str:
    """Write ``value`` as a plain decimal number without float noise.

    The rule:

    1. the value is rounded to 12 significant digits, which removes binary
       noise such as ``0.30000000000000004`` and is more precision than any
       clinical quantity carries;
    2. the result is written in positional notation with the fewest digits
       that identify it: never an exponent, no trailing zeros after the
       decimal point, no decimal point for a whole number (``5``, not
       ``5.0``), and zero is ``0`` whatever its sign.

    So ``7.2`` is written ``7.2`` and not ``7.199999999999999``. The text may
    differ from the stored magnitude beyond the twelfth digit; comparisons
    use the magnitude, never this text.

    Raises:
        ValueError: if ``value`` is NaN or an infinity.
    """
    if not math.isfinite(value):
        raise ValueError(f"only a finite number can be formatted, not {value!r}")
    rounded = float(f"{value:.{_SIGNIFICANT_DIGITS}g}")
    if rounded == 0.0:
        return "0"
    # repr() is the shortest string that reads back as the same float; going
    # through Decimal turns its exponent form, if any, into plain digits.
    text = format(Decimal(repr(rounded)), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _clean(text: str) -> str:
    """Collapse runs of whitespace to one space and strip both ends."""
    return " ".join(text.split())


def _label(coded: Coded) -> str:
    """Return the display of ``coded``, or ``terminology:code`` without one."""
    display = _clean(coded.display or "")
    return display or f"{_clean(coded.terminology)}:{_clean(coded.code)}"


def _parts(record: CanonicalRecord) -> list[str]:
    parts: list[str] = [_clean(record.name)]

    if record.relationship is not None:
        parts.append(f"relative: {_label(record.relationship)}")
    elif record.subject_is_relative:
        parts.append("relative")

    if record.entry_time is not None:
        parts.append(record.entry_time.date().isoformat())

    labels_written: set[str] = set()

    def add_label(coded: Coded) -> None:
        label = _label(coded)
        if label not in labels_written:
            labels_written.add(label)
            parts.append(label)

    for coded in record.codes:
        add_label(coded)

    for quantity in record.quantities:
        if quantity.code is not None:
            add_label(quantity.code)
        words = (_clean(quantity.name), format_number(quantity.magnitude), _clean(quantity.units))
        parts.append(" ".join(word for word in words if word))

    for name, value in record.text_items:
        name, value = _clean(name), _clean(value)
        if value:
            parts.append(f"{name}: {value}" if name else value)

    return [part for part in parts if part]


def _truncate(text: str, max_chars: int) -> str:
    """Cut ``text`` to ``max_chars`` at a token boundary and flag the cut."""
    if len(text) <= max_chars:
        return text
    tokens = text.split(" ")
    kept = 0
    # Room taken by the tokens kept so far, one space each, and the suffix.
    # The loop ends before the tokens run out: if all of them fitted next to
    # the suffix, the text would have been short enough above.
    used = len(TRUNCATION_SUFFIX)
    while used + len(tokens[kept]) + 1 <= max_chars:
        used += len(tokens[kept]) + 1
        kept += 1
    return " ".join([*tokens[:kept], TRUNCATION_SUFFIX])


def serialise(record: CanonicalRecord, *, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Return the short text form of ``record``.

    The module docstring describes the form. The text is never longer than
    ``max_chars``, and it is empty only for a record whose name is blank and
    which has nothing else to write. A text that would be longer is cut after
    the last whole token (tokens are separated by spaces) that leaves room
    for ``TRUNCATION_SUFFIX``, which is then appended as the last token; a
    token is never cut in two. If not even the first token fits, the text is
    the suffix alone.

    Args:
        record: the record to write.
        max_chars: the length bound in characters.

    Raises:
        ValueError: if ``max_chars`` is smaller than ``TRUNCATION_SUFFIX``.
    """
    if max_chars < len(TRUNCATION_SUFFIX):
        raise ValueError(
            f"max_chars must be at least {len(TRUNCATION_SUFFIX)} "
            f"(the length of {TRUNCATION_SUFFIX!r}), not {max_chars}"
        )
    return _truncate(SEPARATOR.join(_parts(record)), max_chars)
