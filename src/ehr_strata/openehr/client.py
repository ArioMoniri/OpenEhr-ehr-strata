"""Async client for the openEHR REST endpoints ehr-strata uses (SPEC section 7).

The client is deliberately thin. It builds requests, checks answers, turns
failures into the typed errors of :mod:`ehr_strata.openehr.errors` and returns
the typed results of :mod:`ehr_strata.openehr.models`. It holds no clinical
logic and does not interpret composition content.

Everything here was checked against EHRbase 2.40.0; where EHRbase departs from
what the openEHR REST specification suggests, the method's docstring says so.

Logging: one record per HTTP attempt on the logger ``ehr_strata.openehr``, with
the method, the path *template*, the status and the duration. Bodies, query
strings, identifiers, headers and server messages are never logged: request and
response bodies are patient data. The text of every exception raised here is
built the same way, so it can be logged; the attributes ``url`` and
``server_message`` of an error cannot (see :mod:`ehr_strata.openehr.errors`).

The HTTP library logs by itself: the logger ``httpx2`` writes the full URL of
every request at INFO, and ``httpcore2`` writes response headers (the ETag and
Location hold identifiers) at DEBUG. A service that uses this client sets
``httpx2`` to WARNING and keeps ``httpcore2`` above DEBUG.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Self
from urllib.parse import quote
from uuid import UUID

import httpx2
import pydantic

from ehr_strata.openehr.errors import (
    UNMAPPED_PATH_MESSAGE,
    CompositionDeletedError,
    ItemTagsDisabledError,
    NotFoundError,
    ProtocolError,
    TransportError,
    error_from_response,
    safe_url,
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
    parse_datetime,
)

logger = logging.getLogger("ehr_strata.openehr")

AuthHeaderProvider = Callable[[], Mapping[str, str] | Awaitable[Mapping[str, str]]]
"""Returns the authentication headers for one request, e.g. ``{"Authorization": ...}``."""

_API = "/rest/openehr/v1"
_STATUS = "/rest/status"
_EHR = _API + "/ehr"
_EHR_BY_ID = _API + "/ehr/{ehr_id}"
_TEMPLATES = _API + "/definition/template/adl1.4"
_TEMPLATE = _TEMPLATES + "/{template_id}"
_TEMPLATE_EXAMPLE = _TEMPLATE + "/example"
_COMPOSITIONS = _EHR_BY_ID + "/composition"
_COMPOSITION = _COMPOSITIONS + "/{uid}"
_REVISION_HISTORY = _EHR_BY_ID + "/versioned_composition/{uid}/revision_history"
_VERSION = _EHR_BY_ID + "/versioned_composition/{uid}/version/{version_uid}"
_CONTRIBUTIONS = _EHR_BY_ID + "/contribution"
_DIRECTORY = _EHR_BY_ID + "/directory"
_AQL = _API + "/query/aql"
# Experimental in EHRbase; not the path of openEHR REST API 1.1.0 (ADR-0002).
_COMPOSITION_TAGS = "/rest/experimental/tags/ehr/{ehr_id}/composition/{uid}/item_tag"

_JSON = "application/json"
_XML = "application/xml"
_WEB_TEMPLATE = "application/openehr.wt+json"

# Gateway statuses: the request did not reach EHRbase or EHRbase was not ready.
_RETRY_STATUSES = frozenset({502, 503, 504})

_SHAPE_ERRORS = (KeyError, IndexError, TypeError, ValueError, pydantic.ValidationError)


def _prefer(return_body: bool) -> str:
    return "return=representation" if return_body else "return=minimal"


def _if_match(version_uid: str) -> str:
    # EHRbase accepts the UID with or without quotes; the quoted form is the
    # entity-tag syntax of RFC 9110 and the form of the ETag it sends.
    return f'"{version_uid}"'


def _versioned_object_id(uid: str | UUID) -> UUID:
    """Return the versioned object ID of a version UID or of the ID itself."""
    if isinstance(uid, UUID):
        return uid
    if "::" in uid:
        return VersionUid.parse(uid).object_id
    return UUID(uid)


def _at_time(at_time: datetime) -> str:
    if at_time.utcoffset() is None:
        raise ValueError("at_time must be timezone-aware (it has no UTC offset)")
    return at_time.isoformat()


class OpenEhrClient:
    """Typed async client for EHRbase's openEHR REST API.

    Use it as an async context manager, or call :meth:`aclose` when done::

        async with OpenEhrClient("http://127.0.0.1:8080/ehrbase") as client:
            ehr = await client.create_ehr()

    Requests that only read (every ``GET`` and the AQL ``POST``) are retried a
    bounded number of times after a transport failure or a 502, 503 or 504.
    Requests that write are never retried: a repeated write whose first attempt
    did reach the server would fail on its own ``If-Match`` or create a second
    composition.
    """

    def __init__(
        self,
        base_url: str,
        *,
        http: httpx2.AsyncClient | None = None,
        auth_headers: AuthHeaderProvider | None = None,
        timeout: float = 30.0,
        max_retries: int = 2,
        retry_backoff: float = 0.25,
        item_tags_enabled: bool = False,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Create a client.

        Args:
            base_url: EHRbase's root URL including its context path, e.g.
                ``http://127.0.0.1:8080/ehrbase``.
            http: an ``httpx2.AsyncClient`` to send requests with. It is used as
                it is configured, except for the timeout, and is not closed by
                this client. Without one, the client creates its own, without
                proxy settings from the environment (the CDR is reached directly).
            auth_headers: called before every request for the headers that
                authenticate it; may be a coroutine function. The development
                stack runs without authentication.
            timeout: seconds, for connecting, for each read and write and for
                waiting for a connection. It is sent with every request, so it
                also holds for an ``http`` client that was configured without one.
            max_retries: how often a read is repeated after a transient failure.
            retry_backoff: seconds before the first retry; doubles each time.
            item_tags_enabled: the setting ``openehr.item_tags_enabled``. Item
                tags are experimental in EHRbase and off by default there too.
            sleep: waits between retries; replaceable in tests.

        Raises:
            ValueError: if ``base_url`` is not an http(s) URL, ``timeout`` is not
                positive or another number is negative. The text does not
                repeat ``base_url``, which can hold credentials.
        """
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must be an http:// or https:// URL")
        if not timeout > 0:
            raise ValueError("timeout must be a positive number of seconds")
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        if retry_backoff < 0:
            raise ValueError("retry_backoff must not be negative")
        self._base_url = base_url.rstrip("/")
        self._owns_http = http is None
        self._timeout = httpx2.Timeout(timeout)
        self._http = http or httpx2.AsyncClient(timeout=self._timeout, trust_env=False)
        self._auth_headers = auth_headers
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff
        self._item_tags_enabled = item_tags_enabled
        self._sleep = sleep

    # --- lifecycle ---------------------------------------------------------

    @property
    def http(self) -> httpx2.AsyncClient:
        """The HTTP client requests are sent with."""
        return self._http

    @property
    def item_tags_enabled(self) -> bool:
        """Whether the item tag methods may be used."""
        return self._item_tags_enabled

    async def aclose(self) -> None:
        """Close the HTTP client, unless it was passed in."""
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> Self:
        """Return the client."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the client."""
        await self.aclose()

    # --- status ------------------------------------------------------------

    async def status(self) -> ServerStatus:
        """Return the versions EHRbase reports at ``GET /rest/status``."""
        response = await self._request("GET", _STATUS, headers={"Accept": _JSON}, read_only=True)
        body = self._json_object(response)
        try:
            return ServerStatus(
                **{name: body[name] for name in ServerStatus.model_fields if name in body}
            )
        except _SHAPE_ERRORS:
            raise self._unexpected(response, "a server status") from None

    # --- EHR ---------------------------------------------------------------

    async def create_ehr(
        self,
        *,
        ehr_id: UUID | None = None,
        subject_id: str | None = None,
        subject_namespace: str | None = None,
        subject_id_scheme: str = "ehr-strata",
    ) -> Ehr:
        """Create an EHR, optionally with a given ID and an external subject.

        With ``subject_id`` and ``subject_namespace`` the EHR_STATUS gets a
        ``PARTY_SELF`` subject whose ``external_ref`` is a ``PARTY_REF`` of type
        ``PERSON`` with a ``GENERIC_ID``; :meth:`get_ehr_by_subject` finds the
        EHR again by that pair. Subject IDs must be synthetic.

        Raises:
            ConflictError: the EHR ID exists, or the subject has an EHR already.
            ValueError: only one of ``subject_id`` and ``subject_namespace`` is given.
        """
        if (subject_id is None) != (subject_namespace is None):
            raise ValueError("subject_id and subject_namespace must be given together")
        status: dict[str, Any] | None = None
        if subject_id is not None:
            status = {
                "_type": "EHR_STATUS",
                "archetype_node_id": "openEHR-EHR-EHR_STATUS.generic.v1",
                "name": {"_type": "DV_TEXT", "value": "EHR Status"},
                "subject": {
                    "_type": "PARTY_SELF",
                    "external_ref": {
                        "_type": "PARTY_REF",
                        "namespace": subject_namespace,
                        "type": "PERSON",
                        "id": {
                            "_type": "GENERIC_ID",
                            "value": subject_id,
                            "scheme": subject_id_scheme,
                        },
                    },
                },
                "is_queryable": True,
                "is_modifiable": True,
            }
        headers = {"Accept": _JSON, "Prefer": _prefer(True)}
        if ehr_id is None:
            response = await self._request("POST", _EHR, headers=headers, json=status)
        else:
            response = await self._request(
                "PUT", _EHR_BY_ID, {"ehr_id": ehr_id}, headers=headers, json=status
            )
        return self._ehr(response)

    async def get_ehr(self, ehr_id: UUID) -> Ehr:
        """Return the EHR with this ID.

        Raises:
            NotFoundError: there is no such EHR.
        """
        response = await self._request(
            "GET", _EHR_BY_ID, {"ehr_id": ehr_id}, headers={"Accept": _JSON}, read_only=True
        )
        return self._ehr(response)

    async def get_ehr_by_subject(self, subject_id: str, subject_namespace: str) -> Ehr:
        """Return the EHR whose subject has this external ID and namespace.

        EHRbase needs both parameters; with ``subject_id`` alone it answers 400.

        Raises:
            NotFoundError: no EHR has this subject.
        """
        response = await self._request(
            "GET",
            _EHR,
            params=[("subject_id", subject_id), ("subject_namespace", subject_namespace)],
            headers={"Accept": _JSON},
            read_only=True,
        )
        return self._ehr(response)

    # --- templates ---------------------------------------------------------

    async def upload_template(self, opt_xml: str | bytes) -> str:
        """Upload an operational template (OPT 1.4, XML) and return its template ID.

        EHRbase accepts ADL 1.4 templates only and has no endpoint in the
        openEHR API to replace or remove one.

        Raises:
            ConflictError: a template with this ID is on the server already.
            ValidationError: the document is not an operational template.
        """
        content = opt_xml.encode("utf-8") if isinstance(opt_xml, str) else opt_xml
        response = await self._request(
            "POST",
            _TEMPLATES,
            # The endpoint produces XML only: asking for JSON is answered with 406.
            headers={"Content-Type": _XML, "Accept": _XML, "Prefer": _prefer(False)},
            content=content,
        )
        return self._etag(response)

    async def list_templates(self) -> tuple[TemplateSummary, ...]:
        """Return a summary of every template on the server."""
        response = await self._request("GET", _TEMPLATES, headers={"Accept": _JSON}, read_only=True)
        body = self._json(response)
        try:
            return tuple(
                TemplateSummary(
                    template_id=entry["template_id"],
                    concept=entry["concept"],
                    archetype_id=entry["archetype_id"],
                    created_timestamp=parse_datetime(entry["created_timestamp"]),
                )
                for entry in body
            )
        except _SHAPE_ERRORS:
            raise self._unexpected(response, "a template list") from None

    async def get_template_opt(self, template_id: str) -> str:
        """Return the operational template as the XML document that was uploaded.

        Raises:
            NotFoundError: there is no such template.
        """
        response = await self._request(
            "GET",
            _TEMPLATE,
            {"template_id": template_id},
            headers={"Accept": _XML},
            read_only=True,
        )
        return response.text

    async def get_web_template(self, template_id: str) -> dict[str, Any]:
        """Return the web template: the template as a tree with FLAT IDs and AQL paths.

        Raises:
            NotFoundError: there is no such template.
        """
        response = await self._request(
            "GET",
            _TEMPLATE,
            {"template_id": template_id},
            headers={"Accept": _WEB_TEMPLATE},
            read_only=True,
        )
        return self._json_object(response)

    async def get_template_example(
        self, template_id: str, *, format: CompositionFormat = CompositionFormat.CANONICAL
    ) -> dict[str, Any]:
        """Return an example composition for the template, generated by EHRbase.

        Useful as a starting point for payloads, so that paths are not written
        by hand. The values are EHRbase's placeholders. A FLAT example is not
        always accepted back as it is: for a template without an archetyped
        ``other_context`` EHRbase 2.40.0 writes the event context under keys
        that it rejects on input.

        Raises:
            NotFoundError: there is no such template.
        """
        response = await self._request(
            "GET",
            _TEMPLATE_EXAMPLE,
            {"template_id": template_id},
            headers={"Accept": format.value},
            read_only=True,
        )
        return self._json_object(response)

    # --- compositions --------------------------------------------------------

    async def create_composition(
        self,
        ehr_id: UUID,
        composition: Mapping[str, Any],
        *,
        format: CompositionFormat = CompositionFormat.CANONICAL,
        template_id: str | None = None,
        return_body: bool = False,
    ) -> CompositionVersion:
        """Store a new composition and return its version UID.

        EHRbase assigns the UID. A UID inside a canonical composition is
        accepted only as ``<uuid>::<this server's system id>::1``.

        Args:
            ehr_id: the EHR to write to.
            composition: canonical JSON, or FLAT key-value pairs.
            format: the representation of ``composition`` and of the returned body.
            template_id: required for FLAT, which does not name its template.
            return_body: ask the server for the stored representation.

        Raises:
            ValidationError: the composition is malformed (400) or breaks the
                template (422).
            NotFoundError: there is no such EHR.
            ValueError: FLAT without ``template_id``.
        """
        response = await self._request(
            "POST",
            _COMPOSITIONS,
            {"ehr_id": ehr_id},
            params=self._template_param(format, template_id),
            headers=self._composition_headers(format, return_body),
            json=composition,
        )
        return self._composition(response, ehr_id, format)

    async def update_composition(
        self,
        ehr_id: UUID,
        preceding_version_uid: str,
        composition: Mapping[str, Any],
        *,
        format: CompositionFormat = CompositionFormat.CANONICAL,
        template_id: str | None = None,
        return_body: bool = False,
    ) -> CompositionVersion:
        """Store a new version of a composition.

        ``preceding_version_uid`` is the version the caller last read. It is
        sent as ``If-Match``; the write is refused unless it is the latest.

        Raises:
            PreconditionFailedError: ``preceding_version_uid`` is not the
                latest version (someone else wrote, or it was deleted).
            ValidationError: the composition is malformed or breaks the template.
            NotFoundError: there is no such EHR or composition.
            ValueError: ``preceding_version_uid`` is not a version UID, or FLAT
                without ``template_id``.
        """
        preceding = VersionUid.parse(preceding_version_uid)
        response = await self._request(
            "PUT",
            _COMPOSITION,
            # EHRbase takes the versioned object ID here, not the version UID.
            {"ehr_id": ehr_id, "uid": preceding.object_id},
            params=self._template_param(format, template_id),
            headers={
                **self._composition_headers(format, return_body),
                "If-Match": _if_match(preceding_version_uid),
            },
            json=composition,
        )
        return self._composition(response, ehr_id, format)

    async def get_composition(
        self,
        ehr_id: UUID,
        uid: str | UUID,
        *,
        format: CompositionFormat = CompositionFormat.CANONICAL,
        at_time: datetime | None = None,
    ) -> CompositionVersion:
        """Read a composition.

        Args:
            ehr_id: the EHR the composition belongs to.
            uid: a version UID for exactly that version, or a versioned object
                ID for the latest version.
            format: the representation to return.
            at_time: with a versioned object ID, the version that was current
                at this instant instead of the latest.

        Raises:
            CompositionDeletedError: the requested version is the deletion of
                the composition (EHRbase answers 204).
            NotFoundError: there is no such EHR, composition or version, or the
                composition did not exist yet at ``at_time``.
            ValueError: ``at_time`` is naive or is combined with a version UID.
        """
        params: list[tuple[str, str]] = []
        if at_time is not None:
            params.append(("version_at_time", _at_time(at_time)))
            if not isinstance(uid, UUID) and "::" in uid:
                raise ValueError("at_time needs a versioned object ID, not a version UID")
        response = await self._request(
            "GET",
            _COMPOSITION,
            {"ehr_id": ehr_id, "uid": uid},
            params=params,
            headers={"Accept": format.value},
            read_only=True,
        )
        if response.status_code == 204:
            raise CompositionDeletedError(
                f"GET {_COMPOSITION} -> 204: the composition has been deleted",
                status=204,
                method="GET",
                path_template=_COMPOSITION,
                url=safe_url(response.request.url),
            )
        return self._composition(response, ehr_id, format)

    async def delete_composition(self, ehr_id: UUID, preceding_version_uid: str) -> None:
        """Delete a composition, naming the version the caller last read.

        The deletion becomes a new version in the revision history. Earlier
        versions stay readable by their version UID.

        Raises:
            ConflictError: ``preceding_version_uid`` is not the latest version
                (409 here, where an update answers 412).
            NotFoundError: there is no such EHR or composition, or it is
                deleted already.
            UnsupportedError: a versioned object ID was given instead of a
                version UID; EHRbase answers 501.
        """
        await self._request(
            "DELETE", _COMPOSITION, {"ehr_id": ehr_id, "uid": preceding_version_uid}
        )

    async def get_revision_history(
        self, ehr_id: UUID, versioned_object_id: UUID | str
    ) -> tuple[RevisionHistoryItem, ...]:
        """Return every version of a composition, oldest first, deletion included.

        Raises:
            NotFoundError: there is no such EHR or composition.
        """
        response = await self._request(
            "GET",
            _REVISION_HISTORY,
            {"ehr_id": ehr_id, "uid": _versioned_object_id(versioned_object_id)},
            headers={"Accept": _JSON},
            read_only=True,
        )
        body = self._json(response)
        try:
            items = body["items"] if isinstance(body, dict) else body
            history = []
            for item in items:
                audit = item["audits"][0]
                change_type = audit["change_type"]
                history.append(
                    RevisionHistoryItem(
                        version_uid=item["version_id"]["value"],
                        time_committed=parse_datetime(audit["time_committed"]["value"]),
                        change_type=change_type["value"],
                        change_type_code=change_type["defining_code"]["code_string"],
                        system_id=audit["system_id"],
                        committer_name=(audit.get("committer") or {}).get("name"),
                    )
                )
        except _SHAPE_ERRORS:
            raise self._unexpected(response, "a revision history") from None
        return tuple(history)

    async def get_version(self, ehr_id: UUID, version_uid: str) -> Version:
        """Read one version of a composition with its commit audit.

        Unlike :meth:`get_composition` this also answers for the version that
        is the deletion of the composition: it has an audit with change type
        ``deleted`` (code 523), names the deleted version and has no data.

        Raises:
            NotFoundError: there is no such EHR, composition or version.
            ValueError: ``version_uid`` is not a version UID.
        """
        parsed = VersionUid.parse(version_uid)
        response = await self._request(
            "GET",
            _VERSION,
            {"ehr_id": ehr_id, "uid": parsed.object_id, "version_uid": version_uid},
            headers={"Accept": _JSON},
            read_only=True,
        )
        body = self._json_object(response)
        try:
            audit = body["commit_audit"]
            change_type = audit["change_type"]
            preceding = body.get("preceding_version_uid")
            return Version(
                ehr_id=ehr_id,
                uid=body["uid"]["value"],
                preceding_version_uid=preceding["value"] if preceding else None,
                contribution_id=UUID(body["contribution"]["id"]["value"]),
                time_committed=parse_datetime(audit["time_committed"]["value"]),
                change_type=change_type["value"],
                change_type_code=change_type["defining_code"]["code_string"],
                committer_name=(audit.get("committer") or {}).get("name"),
                lifecycle_state=(body.get("lifecycle_state") or {}).get("value"),
                data=body.get("data"),
            )
        except _SHAPE_ERRORS:
            raise self._unexpected(response, "a version") from None

    # --- contributions -------------------------------------------------------

    async def create_contribution(
        self, ehr_id: UUID, contribution: Mapping[str, Any]
    ) -> Contribution:
        """Commit several versions in one contribution (``POST .../contribution``).

        ``contribution`` is the openEHR CONTRIBUTION in canonical JSON: an
        ``audit`` and a list of ``versions``, each an ORIGINAL_VERSION with its
        ``data``, ``commit_audit`` and ``lifecycle_state``. EHRbase needs
        ``system_id`` and ``committer`` in the ``audit`` and in every
        ``commit_audit``. All versions are stored or none, and all get the same
        commit time. Like every write, the request is never retried.

        Raises:
            ValidationError: the contribution or one of its versions is
                malformed or breaks its template; nothing is stored. EHRbase
                answers 400 for both, where the composition endpoint answers
                422 for a broken template constraint.
            NotFoundError: there is no such EHR.
        """
        response = await self._request(
            "POST",
            _CONTRIBUTIONS,
            {"ehr_id": ehr_id},
            headers=self._json_write_headers(True),
            json=contribution,
        )
        body = self._json_object(response)
        try:
            return Contribution(
                ehr_id=ehr_id,
                uid=UUID(body["uid"]["value"]),
                version_uids=tuple(version["id"]["value"] for version in body["versions"]),
            )
        except _SHAPE_ERRORS:
            raise self._unexpected(response, "a contribution") from None

    # --- AQL -----------------------------------------------------------------

    async def query(
        self,
        q: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        offset: int | None = None,
        fetch: int | None = None,
    ) -> AqlResult:
        """Run an AQL query (``POST /query/aql``) and return the result set.

        Pass values as ``parameters`` (``$name`` in the query), never by
        building them into the query text. EHRbase's AQL sees only the latest
        version of each composition; deleted compositions do not appear.

        Args:
            q: the AQL text.
            parameters: values for the ``$name`` placeholders.
            offset: rows to skip; needs ``fetch``.
            fetch: maximum number of rows. EHRbase rejects ``fetch`` on a query
                that has its own ``LIMIT``.

        Raises:
            ValidationError: EHRbase cannot parse the query or does not
                implement a feature it uses (400), or rejects the paging (422).
            ValueError: ``offset`` without ``fetch``, or a number out of range.
        """
        if offset is not None and offset < 0:
            raise ValueError("offset must not be negative")
        if fetch is not None and fetch < 1:
            raise ValueError("fetch must be at least 1")
        if offset is not None and fetch is None:
            raise ValueError("offset needs fetch")
        body: dict[str, Any] = {"q": q}
        if parameters:
            body["query_parameters"] = dict(parameters)
        if offset is not None:
            body["offset"] = offset
        if fetch is not None:
            body["fetch"] = fetch
        response = await self._request(
            "POST",
            _AQL,
            headers={"Accept": _JSON, "Content-Type": _JSON},
            json=body,
            read_only=True,
        )
        result = self._json_object(response)
        try:
            meta = result.get("meta") or {}
            return AqlResult(
                columns=tuple(
                    AqlColumn(name=column["name"], path=column.get("path"))
                    for column in result["columns"]
                ),
                rows=tuple(tuple(row) for row in result["rows"]),
                executed_aql=meta.get("_executed_aql"),
                offset=meta.get("offset"),
                fetch=meta.get("fetch"),
            )
        except _SHAPE_ERRORS:
            raise self._unexpected(response, "an AQL result set") from None

    async def query_pages(
        self,
        q: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        page_size: int = 1000,
    ) -> AsyncIterator[AqlResult]:
        """Run an AQL query page by page with ``offset`` and ``fetch``.

        Yields the first page even when it is empty, then further pages while
        they have rows. The query needs an ``ORDER BY`` for the pages to be
        consistent and must not have its own ``LIMIT``. Rows committed while
        paging can shift the pages; callers that need a stable view filter on a
        commit-time bound.

        Raises:
            ValueError: ``page_size`` is below 1.
        """
        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        offset = 0
        while True:
            page = await self.query(q, parameters, offset=offset, fetch=page_size)
            if offset == 0 or page.rows:
                yield page
            if len(page.rows) < page_size:
                return
            offset += page_size

    async def query_all(
        self,
        q: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        page_size: int = 1000,
    ) -> AqlResult:
        """Run an AQL query with paging and return all rows as one result set.

        The same conditions as for :meth:`query_pages` apply.
        """
        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        pages = [page async for page in self.query_pages(q, parameters, page_size=page_size)]
        return AqlResult(
            columns=pages[0].columns,
            rows=tuple(row for page in pages for row in page.rows),
            executed_aql=pages[0].executed_aql,
        )

    # --- directory -------------------------------------------------------------

    async def create_directory(
        self, ehr_id: UUID, folder: Mapping[str, Any], *, return_body: bool = False
    ) -> Directory:
        """Create the directory (root FOLDER) of an EHR.

        Raises:
            ConflictError: the EHR has a directory already.
            NotFoundError: there is no such EHR.
        """
        response = await self._request(
            "POST",
            _DIRECTORY,
            {"ehr_id": ehr_id},
            headers=self._json_write_headers(return_body),
            json=folder,
        )
        return self._directory(response, ehr_id)

    async def update_directory(
        self,
        ehr_id: UUID,
        preceding_version_uid: str,
        folder: Mapping[str, Any],
        *,
        return_body: bool = False,
    ) -> Directory:
        """Replace the directory of an EHR with a new version.

        Raises:
            PreconditionFailedError: ``preceding_version_uid`` is not the latest version.
            NotFoundError: there is no such EHR or it has no directory.
        """
        response = await self._request(
            "PUT",
            _DIRECTORY,
            {"ehr_id": ehr_id},
            headers={
                **self._json_write_headers(return_body),
                "If-Match": _if_match(preceding_version_uid),
            },
            json=folder,
        )
        return self._directory(response, ehr_id)

    async def get_directory(
        self, ehr_id: UUID, *, path: str | None = None, at_time: datetime | None = None
    ) -> Directory:
        """Read the directory of an EHR, or one sub-folder of it.

        Args:
            ehr_id: the EHR.
            path: names of nested folders joined by ``/``; the root if omitted.
            at_time: the version that was current at this instant.

        Raises:
            NotFoundError: there is no such EHR, it has no directory, or the
                path does not exist.
            ValueError: ``at_time`` is naive.
        """
        params: list[tuple[str, str]] = []
        if path is not None:
            params.append(("path", path))
        if at_time is not None:
            params.append(("version_at_time", _at_time(at_time)))
        response = await self._request(
            "GET",
            _DIRECTORY,
            {"ehr_id": ehr_id},
            params=params,
            headers={"Accept": _JSON},
            read_only=True,
        )
        return self._directory(response, ehr_id)

    # --- composition tags (experimental) -----------------------------------------

    async def get_composition_tags(
        self,
        ehr_id: UUID,
        composition_uid: str | UUID,
        *,
        keys: Iterable[str] = (),
        ids: Iterable[UUID] = (),
    ) -> tuple[ItemTag, ...]:
        """Return the tags of a composition, optionally only some keys or IDs.

        Tags belong to the versioned composition, not to one version. EHRbase
        does not check that the composition exists: an unknown one has no tags.

        Raises:
            ItemTagsDisabledError: tags are switched off in the client or the server.
            NotFoundError: there is no such EHR.
        """
        params = [("keys", key) for key in keys] + [("ids", str(tag_id)) for tag_id in ids]
        response = await self._tag_request(
            "GET", ehr_id, composition_uid, params=params, headers={"Accept": _JSON}
        )
        return self._tags(response)

    async def put_composition_tags(
        self, ehr_id: UUID, composition_uid: str | UUID, tags: Sequence[ItemTag]
    ) -> tuple[ItemTag, ...]:
        """Create or change tags on a composition and return them as stored.

        A tag with an ``id`` is changed; one without is created, even when its
        key is in use (keys are not unique).

        Raises:
            ItemTagsDisabledError: tags are switched off in the client or the server.
            ValidationError: a key or value is not acceptable to EHRbase.
            NotFoundError: there is no such EHR.
            ValueError: ``tags`` is empty.
        """
        self._require_item_tags()
        if not tags:
            raise ValueError("at least one tag is needed")
        response = await self._tag_request(
            "PUT",
            ehr_id,
            composition_uid,
            headers={"Accept": _JSON, "Content-Type": _JSON, "Prefer": _prefer(True)},
            json=[tag.to_request() for tag in tags],
        )
        return self._tags(response)

    async def delete_composition_tags(
        self, ehr_id: UUID, composition_uid: str | UUID, tag_ids: Sequence[UUID]
    ) -> None:
        """Remove tags from a composition by their IDs.

        Raises:
            ItemTagsDisabledError: tags are switched off in the client or the server.
            NotFoundError: there is no such EHR.
            ValueError: ``tag_ids`` is empty.
        """
        self._require_item_tags()
        if not tag_ids:
            raise ValueError("at least one tag ID is needed")
        await self._tag_request(
            "DELETE",
            ehr_id,
            composition_uid,
            headers={"Accept": _JSON, "Content-Type": _JSON},
            json=[str(tag_id) for tag_id in tag_ids],
        )

    def _require_item_tags(self) -> None:
        if not self._item_tags_enabled:
            raise ItemTagsDisabledError()

    async def _tag_request(
        self,
        method: str,
        ehr_id: UUID,
        composition_uid: str | UUID,
        *,
        params: Sequence[tuple[str, str]] = (),
        headers: Mapping[str, str],
        json: Any = None,
    ) -> httpx2.Response:
        self._require_item_tags()
        try:
            return await self._request(
                method,
                _COMPOSITION_TAGS,
                {"ehr_id": ehr_id, "uid": _versioned_object_id(composition_uid)},
                params=params,
                headers=headers,
                json=json,
                read_only=method == "GET",
            )
        except NotFoundError as exc:
            if not exc.server_message.startswith(UNMAPPED_PATH_MESSAGE):
                raise
            raise ItemTagsDisabledError(
                f"{method} {_COMPOSITION_TAGS} -> 404: the server has no item tag endpoints. "
                "Start EHRbase with ehrbase.rest.experimental.tags.enabled=true, or switch "
                "openehr.item_tags_enabled off.",
                status=exc.status,
                method=method,
                path_template=_COMPOSITION_TAGS,
                url=exc.url,
                server_error=exc.server_error,
                server_message=exc.server_message,
            ) from None

    # --- requests ----------------------------------------------------------------

    async def _request(
        self,
        method: str,
        template: str,
        path_params: Mapping[str, object] | None = None,
        *,
        params: Sequence[tuple[str, str]] = (),
        headers: Mapping[str, str] | None = None,
        json: Any = None,
        content: bytes | None = None,
        read_only: bool = False,
    ) -> httpx2.Response:
        """Send one request and return its answer if the status is a success.

        ``template`` is the path with ``{name}`` placeholders. It is what gets
        logged; the filled-in path does not. ``read_only`` allows retries.
        """
        path = template.format(
            **{
                # ":" is kept so that version UIDs travel as "<uuid>::<system>::<n>".
                name: quote(str(value), safe=":")
                for name, value in (path_params or {}).items()
            }
        )
        url = httpx2.URL(self._base_url + path)
        if params:
            url = url.copy_merge_params(list(params))
        request_headers = dict(headers or {})
        attempts = self._max_retries + 1 if read_only else 1

        for attempt in range(attempts):
            last_attempt = attempt == attempts - 1
            if self._auth_headers is not None:
                provided = self._auth_headers()
                if inspect.isawaitable(provided):
                    provided = await provided
                request_headers.update(provided)
            started = time.perf_counter()
            try:
                response = await self._http.request(
                    method,
                    url,
                    headers=request_headers,
                    json=json,
                    content=content,
                    # Per request, so that it also holds for an injected client.
                    timeout=self._timeout,
                )
            except httpx2.HTTPError as exc:
                elapsed_ms = (time.perf_counter() - started) * 1000
                reason = type(exc).__name__
                logger.warning("%s %s -> %s in %.1f ms", method, template, reason, elapsed_ms)
                if isinstance(exc, httpx2.TransportError) and not last_attempt:
                    await self._sleep(self._retry_backoff * 2**attempt)
                    continue
                # The exception of the HTTP library can hold the full URL, so it
                # is neither quoted nor chained: only its class name is kept.
                raise TransportError(
                    f"{method} {template} failed: {reason}",
                    method=method,
                    path_template=template,
                    url=safe_url(url),
                ) from None

            elapsed_ms = (time.perf_counter() - started) * 1000
            status = response.status_code
            logger.log(
                logging.WARNING if status >= 500 else logging.DEBUG,
                "%s %s -> %d in %.1f ms",
                method,
                template,
                status,
                elapsed_ms,
            )
            if status in _RETRY_STATUSES and not last_attempt:
                await self._sleep(self._retry_backoff * 2**attempt)
                continue
            if not 200 <= status < 300:
                raise error_from_response(template, response)
            response.extensions["path_template"] = template
            return response
        raise AssertionError("unreachable: the last attempt returns or raises")

    # --- answers -------------------------------------------------------------------

    @staticmethod
    def _protocol_error(response: httpx2.Response, problem: str) -> ProtocolError:
        """Build the error for a success that cannot be used.

        The text names the path template; nothing of the answer is quoted.
        """
        method = response.request.method
        template = response.extensions["path_template"]
        return ProtocolError(
            f"{method} {template} -> {response.status_code}: {problem}",
            status=response.status_code,
            method=method,
            path_template=template,
            url=safe_url(response.request.url),
        )

    def _unexpected(self, response: httpx2.Response, expected: str) -> ProtocolError:
        return self._protocol_error(response, f"the answer is not {expected}")

    def _json(self, response: httpx2.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            raise self._unexpected(response, "JSON") from None

    def _json_object(self, response: httpx2.Response) -> dict[str, Any]:
        body = self._json(response)
        if not isinstance(body, dict):
            raise self._unexpected(response, "a JSON object")
        return body

    def _etag(self, response: httpx2.Response) -> str:
        etag = response.headers.get("ETag", "").strip()
        if etag.startswith("W/"):
            etag = etag[2:]
        etag = etag.strip('"')
        if not etag:
            raise self._protocol_error(response, "the answer has no ETag header")
        return etag

    def _body_or_none(self, response: httpx2.Response) -> dict[str, Any] | None:
        if response.status_code == 204 or not response.content:
            return None
        return self._json_object(response)

    def _ehr(self, response: httpx2.Response) -> Ehr:
        body = self._json_object(response)
        try:
            return Ehr(
                ehr_id=UUID(body["ehr_id"]["value"]),
                system_id=body["system_id"]["value"],
                ehr_status_uid=body["ehr_status"]["id"]["value"],
                time_created=parse_datetime(body["time_created"]["value"]),
            )
        except _SHAPE_ERRORS:
            raise self._unexpected(response, "an EHR") from None

    def _composition(
        self, response: httpx2.Response, ehr_id: UUID, format: CompositionFormat
    ) -> CompositionVersion:
        uid = self._etag(response)
        body = self._body_or_none(response)
        try:
            return CompositionVersion(ehr_id=ehr_id, uid=uid, format=format, body=body)
        except pydantic.ValidationError:
            raise self._unexpected(response, "a composition with a version UID") from None

    def _directory(self, response: httpx2.Response, ehr_id: UUID) -> Directory:
        return Directory(ehr_id=ehr_id, uid=self._etag(response), body=self._body_or_none(response))

    def _tags(self, response: httpx2.Response) -> tuple[ItemTag, ...]:
        body = self._json(response)
        try:
            return tuple(
                ItemTag(
                    id=entry["id"],
                    key=entry["key"],
                    value=entry.get("value"),
                    target=entry.get("target"),
                    target_path=entry.get("target_path"),
                    owner_id=entry.get("owner_id"),
                    target_type=entry.get("target_type"),
                )
                for entry in body
            )
        except _SHAPE_ERRORS:
            raise self._unexpected(response, "a list of item tags") from None

    @staticmethod
    def _composition_headers(format: CompositionFormat, return_body: bool) -> dict[str, str]:
        return {
            "Content-Type": format.value,
            "Accept": format.value,
            "Prefer": _prefer(return_body),
        }

    @staticmethod
    def _json_write_headers(return_body: bool) -> dict[str, str]:
        return {"Content-Type": _JSON, "Accept": _JSON, "Prefer": _prefer(return_body)}

    @staticmethod
    def _template_param(
        format: CompositionFormat, template_id: str | None
    ) -> list[tuple[str, str]]:
        if format is CompositionFormat.FLAT and template_id is None:
            # Without it EHRbase 2.40.0 answers 500, not a client error.
            raise ValueError(
                "a FLAT composition needs template_id: FLAT does not name its template"
            )
        return [("templateId", template_id)] if template_id is not None else []


__all__ = ["AuthHeaderProvider", "OpenEhrClient"]
