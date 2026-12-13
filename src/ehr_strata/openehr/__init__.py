"""Thin typed async client for the openEHR REST API of EHRbase.

The endpoints are those listed in ``docs/SPEC.md`` section 7; what EHRbase
2.40.0 really answers on each is recorded in ``docs/openehr-client.md``.
"""

from __future__ import annotations

from ehr_strata.openehr.client import AuthHeaderProvider, OpenEhrClient
from ehr_strata.openehr.errors import (
    AuthError,
    CompositionDeletedError,
    ConflictError,
    ItemTagsDisabledError,
    NotFoundError,
    OpenEhrError,
    PreconditionFailedError,
    ProtocolError,
    ServerError,
    TransportError,
    UnsupportedError,
    ValidationError,
)
from ehr_strata.openehr.models import (
    AqlColumn,
    AqlResult,
    CompositionFormat,
    CompositionVersion,
    Contribution,
    Directory,
    Ehr,
    ItemTag,
    RevisionHistoryItem,
    ServerStatus,
    TemplateSummary,
    Version,
    VersionUid,
)

__all__ = [
    "AqlColumn",
    "AqlResult",
    "AuthError",
    "AuthHeaderProvider",
    "CompositionDeletedError",
    "CompositionFormat",
    "CompositionVersion",
    "ConflictError",
    "Contribution",
    "Directory",
    "Ehr",
    "ItemTag",
    "ItemTagsDisabledError",
    "NotFoundError",
    "OpenEhrClient",
    "OpenEhrError",
    "PreconditionFailedError",
    "ProtocolError",
    "RevisionHistoryItem",
    "ServerError",
    "ServerStatus",
    "TemplateSummary",
    "TransportError",
    "UnsupportedError",
    "ValidationError",
    "Version",
    "VersionUid",
]
