"""Tier assignment: the rules engine over ``rules/tier_model.yaml``.

``load_rules`` reads a rule file into an immutable ``RuleSet``; ``assign`` is
the pure function of SPEC section 7 that maps one canonical record, a rule
set and a reference instant to a ``TierAssignment``. Predicate semantics are
in ADR-0016. ``load_overrides`` reads the clinician override file, which
``assign`` applies last (ADR-0019).
"""

from __future__ import annotations

from ehr_strata.tiers.engine import Rule, RuleSet, Settings, assign
from ehr_strata.tiers.loader import DEFAULT_RULES_RESOURCE, load_rules
from ehr_strata.tiers.overrides import (
    EMPTY,
    Override,
    OverrideConflictError,
    OverrideDocumentError,
    OverrideMismatchError,
    OverrideSet,
    load_overrides,
)

__all__ = [
    "DEFAULT_RULES_RESOURCE",
    "EMPTY",
    "Override",
    "OverrideConflictError",
    "OverrideDocumentError",
    "OverrideMismatchError",
    "OverrideSet",
    "Rule",
    "RuleSet",
    "Settings",
    "assign",
    "load_overrides",
    "load_rules",
]
