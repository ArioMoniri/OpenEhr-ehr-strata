"""Safe YAML reading shared by the rule loader and the override loader.

``UniqueKeyLoader`` is PyYAML's safe loader with YAML's rule that keys are
unique enforced. ``structure_problem`` checks a parsed document for the two
things safe loading lets through: an alias that refers to itself, and
aliases that expand to a structure too large to walk ("billion laughs").

PyYAML builds an aliased value once and shares it, so such a file is cheap
to parse; it is every later walk over the document (validation, the rules
compiler) that would see the expanded size. The check counts each value as
often as it appears, but visits each distinct value once, so it is linear in
the size of the file (ADR-0019).
"""

from __future__ import annotations

from typing import Any

# PyYAML ships no type information; the stub package would be a second
# dependency, so the module is treated as Any here.
import yaml  # type: ignore[import-untyped]

MAX_EXPANDED_VALUES = 100_000
"""The most values a document may hold once its aliases are expanded.

Every scalar, list and mapping counts once for each place it appears. The
shipped rule file holds a few thousand; a hand-written file that needs more
is not a rule or override file.
"""

_MERGE_TAG = "tag:yaml.org,2002:merge"


class UniqueKeyLoader(yaml.SafeLoader):  # type: ignore[misc]
    """``yaml.SafeLoader`` that refuses a mapping with the same key twice.

    It constructs exactly what ``yaml.safe_load`` constructs: plain data, no
    tag that builds a Python object. The one difference is that YAML's rule
    that keys are unique is enforced; PyYAML alone keeps the last of two equal
    keys silently, so a rule with two ``when`` keys would load with the second.
    """

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        """Build the mapping of ``node`` after checking its keys are unique."""
        seen: set[Any] = set()
        # The keys as written. A merge key ("<<") is skipped: the keys it
        # brings in may be replaced by keys written next to it.
        for key_node, _ in node.value:
            if key_node.tag == _MERGE_TAG:
                continue
            key = self.construct_object(key_node, deep=True)
            try:
                duplicate = key in seen
            except TypeError:
                # Not hashable, so not usable as a key; the parent class
                # reports that.
                break
            if duplicate:
                raise yaml.constructor.ConstructorError(
                    "while reading a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


class _Cycle(Exception):
    """Raised inside the walk when a value contains itself."""


def _size(node: object, sizes: dict[int, int], open_: set[int]) -> int:
    if not isinstance(node, (dict, list)):
        return 1
    key = id(node)
    if key in sizes:
        return sizes[key]
    if key in open_:
        raise _Cycle
    open_.add(key)
    children = node.values() if isinstance(node, dict) else node
    total = 1 + sum(_size(child, sizes, open_) for child in children)
    open_.discard(key)
    sizes[key] = total
    return total


def expanded_size(document: object) -> int:
    """Return how many values ``document`` holds with its aliases expanded.

    A scalar is one value; a list or mapping is one plus its members (for a
    mapping, its values; keys are scalars). A value shared by several aliases
    is counted every time, but visited once.

    Raises:
        ValueError: if the document contains itself.
    """
    try:
        return _size(document, {}, set())
    except _Cycle:
        raise ValueError("a YAML alias refers to itself") from None


def structure_problem(document: object) -> str | None:
    """Say what is wrong with the shape of a parsed document, or ``None``.

    Two problems are found: a value that contains itself (a recursive alias),
    and a document larger than ``MAX_EXPANDED_VALUES`` once its aliases are
    expanded.
    """
    try:
        size = expanded_size(document)
    except ValueError as error:
        return str(error)
    if size > MAX_EXPANDED_VALUES:
        return (
            f"the YAML expands to more than {MAX_EXPANDED_VALUES:,} values through aliases "
            f"({size:,}); a rule or override file is never that large"
        )
    return None
