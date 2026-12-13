"""Reading a tier rule file from YAML.

The file read by default ships inside the package, so it is found from an
installed wheel as well as from a checkout. ``rules/tier_model.yaml`` in the
repository is the copy people edit; a test keeps the two byte for byte
identical (the arrangement ADR-0015 chose for the schema).
"""

from __future__ import annotations

import os
from importlib import resources
from pathlib import Path
from typing import Any

# PyYAML ships no type information; the stub package would be a second
# dependency, so the module is treated as Any here (as for jsonschema).
import yaml  # type: ignore[import-untyped]

from ehr_strata.contracts.tiers import RuleDocumentError
from ehr_strata.tiers.engine import RuleSet

DEFAULT_RULES_RESOURCE = "tier_model.yaml"
"""Name of the packaged rule file inside ``ehr_strata.tiers``."""


_MERGE_TAG = "tag:yaml.org,2002:merge"


class _UniqueKeyLoader(yaml.SafeLoader):  # type: ignore[misc]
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


def _refers_to_itself(node: object, ancestors: frozenset[int] = frozenset()) -> bool:
    """Say whether a parsed YAML value contains itself (a recursive alias)."""
    if not isinstance(node, (dict, list)):
        return False
    if id(node) in ancestors:
        return True
    inside = ancestors | {id(node)}
    children = node.values() if isinstance(node, dict) else node
    return any(_refers_to_itself(child, inside) for child in children)


def load_rules(path: str | os.PathLike[str] | None = None) -> RuleSet:
    """Read, validate and compile a rule file.

    The YAML is parsed with PyYAML's safe loader: plain data only, no tags
    that construct Python objects. Anchors, aliases and merge keys are
    allowed. Two things plain safe loading lets through are refused: the same
    key twice in one mapping, and an alias that refers to itself.

    Args:
        path: the rule file. ``None`` reads the rule file that ships with the
            package (version 0.2, ``rules/tier_model.yaml`` in the repository).

    Returns:
        The immutable rule set. Each call reads the file again; nothing is
        cached.

    Raises:
        RuleDocumentError: if the file is not UTF-8, is not YAML, has a
            duplicate key or a recursive alias, or is not a well-formed rule
            document. ``problems`` lists what is wrong.
        OSError: if the file cannot be read (for example
            ``FileNotFoundError``).
    """
    if path is None:
        source = f"{DEFAULT_RULES_RESOURCE} (packaged)"
        data = resources.files("ehr_strata.tiers").joinpath(DEFAULT_RULES_RESOURCE).read_bytes()
    else:
        source = os.fspath(path)
        data = Path(path).read_bytes()
    try:
        # The loader is a SafeLoader subclass: this is safe loading.
        document = yaml.load(data.decode("utf-8"), Loader=_UniqueKeyLoader)
    except UnicodeDecodeError as error:
        raise RuleDocumentError([f"{source}: not UTF-8 text: {error}"]) from error
    except yaml.YAMLError as error:
        detail = " ".join(str(error).split())
        raise RuleDocumentError([f"{source}: not valid YAML: {detail}"]) from error
    if _refers_to_itself(document):
        raise RuleDocumentError([f"{source}: not a rule document: a YAML alias refers to itself"])
    return RuleSet.from_document(document)
