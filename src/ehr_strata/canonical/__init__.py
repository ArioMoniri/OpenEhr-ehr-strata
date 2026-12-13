"""The flattener: openEHR compositions to canonical records (SPEC section 4).

``flatten`` turns one composition in canonical JSON into one
``CanonicalRecord`` per ENTRY, with the diagnostics of what it could not read.
``flatten`` and ``resolve_entry`` are pure; fetching the composition for them
is the caller's job. ``resolve_entry`` reads an entry back by its entry path,
in canonical JSON document order. ``fetch_entry`` is the one function here
that does I/O: it fetches the composition a record's provenance names through
the client and resolves the path in it. Neither filters by tier. See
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
from ehr_strata.canonical.resolve import (
    AmbiguousEntryPathError,
    CompositionReader,
    EntryNotFoundError,
    EntryPath,
    EntryPathError,
    EntryPathStep,
    MalformedEntryPathError,
    NotACompositionError,
    entry_nodes,
    fetch_entry,
    parse_entry_path,
    resolve_entry,
)
from ehr_strata.canonical.times import ParsedTime, parse_date_time

__all__ = [
    "EMPTY",
    "MAX_DEPTH",
    "MAX_ENTRY_NODES",
    "AmbiguousEntryPathError",
    "CompositionReader",
    "Diagnostic",
    "EntryNotFoundError",
    "EntryPath",
    "EntryPathError",
    "EntryPathStep",
    "EntryTimeSource",
    "ExtractionMap",
    "ExtractionMapError",
    "FlattenResult",
    "MalformedEntryPathError",
    "NotACompositionError",
    "ParsedTime",
    "Problem",
    "QualifierSource",
    "default_extraction_map",
    "entry_nodes",
    "extraction_map_from_document",
    "fetch_entry",
    "flatten",
    "load_extraction_map",
    "parse_date_time",
    "parse_entry_path",
    "record_id_for",
    "resolve_entry",
    "split_entry_path",
    "versioned_object_id",
]
