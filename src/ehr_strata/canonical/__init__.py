"""The flattener: openEHR compositions to canonical records (SPEC section 4).

``flatten`` turns one composition in canonical JSON into one
``CanonicalRecord`` per ENTRY, with the diagnostics of what it could not read.
It is pure; fetching compositions is the caller's job. See
``docs/flattener.md`` and ADR-0021.
"""

from ehr_strata.canonical.diagnostics import Diagnostic, Problem
from ehr_strata.canonical.extraction import (
    EMPTY,
    EntryTimeSource,
    ExtractionMap,
    ExtractionMapError,
    QualifierSource,
    default_extraction_map,
    extraction_map_from_document,
    load_extraction_map,
)
from ehr_strata.canonical.flatten import MAX_DEPTH, MAX_ENTRY_NODES, FlattenResult, flatten
from ehr_strata.canonical.paths import record_id_for, split_entry_path, versioned_object_id
from ehr_strata.canonical.times import ParsedTime, parse_date_time

__all__ = [
    "EMPTY",
    "MAX_DEPTH",
    "MAX_ENTRY_NODES",
    "Diagnostic",
    "EntryTimeSource",
    "ExtractionMap",
    "ExtractionMapError",
    "FlattenResult",
    "ParsedTime",
    "Problem",
    "QualifierSource",
    "default_extraction_map",
    "extraction_map_from_document",
    "flatten",
    "load_extraction_map",
    "parse_date_time",
    "record_id_for",
    "split_entry_path",
    "versioned_object_id",
]
