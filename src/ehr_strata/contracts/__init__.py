"""Typed contracts of ``docs/SPEC.md`` section 7.

Everything other packages need is importable from here. The contracts change
only with an ADR.
"""

from __future__ import annotations

from ehr_strata.contracts.embedding import Embedder
from ehr_strata.contracts.records import CanonicalRecord, Coded, Provenance, Quantity, RmLink
from ehr_strata.contracts.tiers import (
    Band,
    OverrideRef,
    RuleDocumentError,
    Tier,
    TierAssignment,
    combine_bands,
    load_rule_schema,
    validate_rule_document,
)

__all__ = [
    "Band",
    "CanonicalRecord",
    "Coded",
    "Embedder",
    "OverrideRef",
    "Provenance",
    "Quantity",
    "RmLink",
    "RuleDocumentError",
    "Tier",
    "TierAssignment",
    "combine_bands",
    "load_rule_schema",
    "validate_rule_document",
]
