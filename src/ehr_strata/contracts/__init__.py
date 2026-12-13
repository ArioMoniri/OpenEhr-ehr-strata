"""Typed contracts of ``docs/SPEC.md`` section 7.

Everything other packages need is importable from here. The contracts change
only with an ADR.
"""

from __future__ import annotations

from ehr_strata.contracts.embedding import Embedder
from ehr_strata.contracts.index import (
    Edge,
    EdgeHit,
    EdgeType,
    Hit,
    IndexDimensionError,
    IndexStore,
    QuantityOperator,
    QuantityPredicate,
    StructuredFilter,
    TierAccessError,
    TierQuery,
)
from ehr_strata.contracts.links import (
    DIRECTED_EDGE_TYPES,
    HEREDITARY_EDGE_TYPES,
    SYMMETRIC_EDGE_TYPES,
    EntryRef,
    LinkSource,
    RelativeLink,
)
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
    "DIRECTED_EDGE_TYPES",
    "HEREDITARY_EDGE_TYPES",
    "SYMMETRIC_EDGE_TYPES",
    "Band",
    "CanonicalRecord",
    "Coded",
    "Edge",
    "EdgeHit",
    "EdgeType",
    "Embedder",
    "EntryRef",
    "Hit",
    "IndexDimensionError",
    "IndexStore",
    "LinkSource",
    "OverrideRef",
    "Provenance",
    "Quantity",
    "QuantityOperator",
    "QuantityPredicate",
    "RelativeLink",
    "RmLink",
    "RuleDocumentError",
    "StructuredFilter",
    "Tier",
    "TierAccessError",
    "TierAssignment",
    "TierQuery",
    "combine_bands",
    "load_rule_schema",
    "validate_rule_document",
]
