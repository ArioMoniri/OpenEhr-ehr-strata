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

# PyYAML ships no type information; the stub package would be a second
# dependency, so the module is treated as Any here (as for jsonschema).
import yaml  # type: ignore[import-untyped]

from ehr_strata.contracts.tiers import RuleDocumentError
from ehr_strata.tiers._yaml import UniqueKeyLoader, structure_problem
from ehr_strata.tiers.engine import RuleSet

DEFAULT_RULES_RESOURCE = "tier_model.yaml"
"""Name of the packaged rule file inside ``ehr_strata.tiers``."""


def load_rules(path: str | os.PathLike[str] | None = None) -> RuleSet:
    """Read, validate and compile a rule file.

    The YAML is parsed with PyYAML's safe loader: plain data only, no tags
    that construct Python objects. Anchors, aliases and merge keys are
    allowed. Three things plain safe loading lets through are refused: the same
    key twice in one mapping, an alias that refers to itself, and aliases that
    expand to more than ``MAX_EXPANDED_VALUES`` values (``ehr_strata.tiers._yaml``).

    Args:
        path: the rule file. ``None`` reads the rule file that ships with the
            package (version 0.3, ``rules/tier_model.yaml`` in the repository).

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
        document = yaml.load(data.decode("utf-8"), Loader=UniqueKeyLoader)
    except UnicodeDecodeError as error:
        raise RuleDocumentError([f"{source}: not UTF-8 text: {error}"]) from error
    except yaml.YAMLError as error:
        detail = " ".join(str(error).split())
        raise RuleDocumentError([f"{source}: not valid YAML: {detail}"]) from error
    problem = structure_problem(document)
    if problem is not None:
        raise RuleDocumentError([f"{source}: not a rule document: {problem}"])
    return RuleSet.from_document(document)
