"""Typed contracts of ``docs/SPEC.md`` section 7.

Everything other packages need is importable from here. The contracts change
only with an ADR. The evaluation file formats (ADR-0023) are the submodule
``ehr_strata.contracts.eval``, imported as a module rather than name by name.
"""

from __future__ import annotations

from ehr_strata.contracts import eval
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
from ehr_strata.contracts.retrieval import (
    Ablation,
    ContextItem,
    EhrAccessError,
    IndexNotReadyError,
    IndexVersion,
    LayeredContext,
    RetrievalMode,
    RetrievalRequest,
    Retriever,
    Scope,
    TierPlan,
    TierStatus,
    TimeWeighting,
    plan_tiers,
)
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
    "Ablation",
    "Band",
    "CanonicalRecord",
    "Coded",
    "ContextItem",
    "Edge",
    "EdgeHit",
    "EdgeType",
    "EhrAccessError",
    "Embedder",
    "EntryRef",
    "Hit",
    "IndexDimensionError",
    "IndexNotReadyError",
    "IndexStore",
    "IndexVersion",
    "LayeredContext",
    "LinkSource",
    "OverrideRef",
    "Provenance",
    "Quantity",
    "QuantityOperator",
    "QuantityPredicate",
    "RelativeLink",
    "RetrievalMode",
    "RetrievalRequest",
    "Retriever",
    "RmLink",
    "RuleDocumentError",
    "Scope",
    "StructuredFilter",
    "Tier",
    "TierAccessError",
    "TierAssignment",
    "TierPlan",
    "TierQuery",
    "TierStatus",
    "TimeWeighting",
    "combine_bands",
    "eval",
    "load_rule_schema",
    "plan_tiers",
    "validate_rule_document",
]
