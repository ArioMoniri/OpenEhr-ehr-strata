"""Variant definitions used by the synthetic family generator."""

from ehr_strata.data.variants.catalogue import (
    COLUMNS,
    CONDITION_COLUMNS,
    Variant,
    VariantCondition,
    load_catalogue,
    load_conditions,
)

__all__ = [
    "COLUMNS",
    "CONDITION_COLUMNS",
    "Variant",
    "VariantCondition",
    "load_catalogue",
    "load_conditions",
]
