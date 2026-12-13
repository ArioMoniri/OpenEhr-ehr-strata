"""Tier assignment: the rules engine over ``rules/tier_model.yaml``.

``load_rules`` reads a rule file into an immutable ``RuleSet``; ``assign`` is
the pure function of SPEC section 7 that maps one canonical record, a rule
set and a reference instant to a ``TierAssignment``. Predicate semantics are
in ADR-0016. Overrides (issue 18) are not applied yet.
"""

from __future__ import annotations

from ehr_strata.tiers.engine import EMPTY, OverrideSet, Rule, RuleSet, Settings, assign
from ehr_strata.tiers.loader import DEFAULT_RULES_RESOURCE, load_rules

__all__ = [
    "DEFAULT_RULES_RESOURCE",
    "EMPTY",
    "OverrideSet",
    "Rule",
    "RuleSet",
    "Settings",
    "assign",
    "load_rules",
]
