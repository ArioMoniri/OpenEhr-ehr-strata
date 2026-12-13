"""Request building, retries and guards of the openEHR client (no services).

These tests look at what the client sends and how it reacts to transport-level
events, using httpx2's ``MockTransport`` as a recording sink. They say nothing
about how EHRbase behaves: no assertion here depends on a canned answer being
what a real server would send. Every endpoint is exercised against a real
EHRbase in ``tests/integration/test_openehr_client.py``.
"""

from __future__ import annotations

import json
import logging
import traceback
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import httpx2
import pytest

from ehr_strata.openehr import (
    AuthError,
    CompositionFormat,
    ItemTag,
    ItemTagsDisabledError,
    NotFoundError,
    OpenEhrClient,
    ProtocolError,
    ServerError,
    TransportError,
    ValidationError,
    VersionUid,
)

pytestmark = pytest.mark.anyio

BASE = "http://ehrbase.test/ehrbase"
API = "/ehrbase/rest/openehr/v1"
EHR_ID = UUID("f1d74609-26b1-4f4b-8f33-0652b48dbf02")
OBJECT_ID = UUID("13639306-5962-422b-b177-951619c6ed0a")
UID_1 = f"{OBJECT_ID}::local.ehrbase.org::1"
UID_2 = f"{OBJECT_ID}::local.ehrbase.org::2"
FLAT = "application/openehr.wt.flat.schema+json"

Handler = Callable[[httpx2.Request], httpx2.Response]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Recorder:
    """A transport that records requests and answers from a list, then repeats the last."""

    def __init__(self, *answers: httpx2.Response | Exception | Handler) -> None:
        self.requests: list[httpx2.Request] = []
        self._answers = list(answers) or [httpx2.Response(204)]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self._answers[min(len(self.requests), len(self._answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx2.Response):
            return answer
        return answer(request)

    @property
    def last(self) -> httpx2.Request:
        return self.requests[-1]


def _client(recorder: Recorder, **options: Any) -> OpenEhrClient:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(recorder))
    return OpenEhrClient(BASE, http=http, **options)


def _stored(uid: str = UID_1, body: object | None = None, status: int = 200) -> httpx2.Response:
    headers = {"ETag": f'"{uid}"'}
    if body is None:
        return httpx2.Response(204, headers=headers)
    return httpx2.Response(status, headers=headers, json=body)


# --- URLs and headers ---------------------------------------------------------


@pytest.mark.parametrize("base", [BASE, BASE + "/"])
async def test_urls_are_built_from_the_base_url(base: str) -> None:
    recorder = Recorder(_stored(body={"_type": "COMPOSITION"}))
    client = OpenEhrClient(base, http=httpx2.AsyncClient(transport=httpx2.MockTransport(recorder)))

    await client.get_composition(EHR_ID, UID_1)

    request = recorder.last
    assert request.method == "GET"
    # The "::" separators of a version UID are sent as they are.
    assert str(request.url) == f"{BASE}/rest/openehr/v1/ehr/{EHR_ID}/composition/{UID_1}"
    assert request.headers["Accept"] == "application/json"


async def test_path_segments_are_percent_encoded() -> None:
    recorder = Recorder(httpx2.Response(200, text="<template/>"))
    client = _client(recorder)

    await client.get_template_opt("IDCR - Vital Signs/Encounter?.v1")

    assert recorder.last.url.raw_path == (
        f"{API}/definition/template/adl1.4/IDCR%20-%20Vital%20Signs%2FEncounter%3F.v1".encode()
    )
    assert recorder.last.headers["Accept"] == "application/xml"


async def test_create_sends_canonical_json_and_asks_for_a_minimal_answer() -> None:
    recorder = Recorder(_stored())
    client = _client(recorder)
    composition = {"_type": "COMPOSITION", "name": {"_type": "DV_TEXT", "value": "x"}}

    created = await client.create_composition(EHR_ID, composition)

    request = recorder.last
    assert (request.method, request.url.path) == ("POST", f"{API}/ehr/{EHR_ID}/composition")
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["Accept"] == "application/json"
    assert request.headers["Prefer"] == "return=minimal"
    assert request.url.query == b""
    assert json.loads(request.content) == composition
    assert (created.uid, created.body) == (UID_1, None)


async def test_flat_requests_carry_the_flat_media_type_and_the_template_id() -> None:
    recorder = Recorder(_stored(body={"minimal/_uid": UID_1}, status=201))
    client = _client(recorder)

    created = await client.create_composition(
        EHR_ID,
        {"minimal/text": "x"},
        format=CompositionFormat.FLAT,
        template_id="minimal observation.en.v1",
        return_body=True,
    )

    request = recorder.last
    assert request.headers["Content-Type"] == FLAT
    assert request.headers["Accept"] == FLAT
    assert request.headers["Prefer"] == "return=representation"
    assert dict(request.url.params) == {"templateId": "minimal observation.en.v1"}
    assert created.format is CompositionFormat.FLAT
    assert created.body == {"minimal/_uid": UID_1}

    await client.get_composition(EHR_ID, OBJECT_ID, format=CompositionFormat.FLAT)
    assert recorder.last.headers["Accept"] == FLAT
    assert recorder.last.url.path == f"{API}/ehr/{EHR_ID}/composition/{OBJECT_ID}"


async def test_flat_writes_need_a_template_id_before_anything_is_sent() -> None:
    recorder = Recorder()
    client = _client(recorder)

    with pytest.raises(ValueError, match="template_id"):
        await client.create_composition(EHR_ID, {"a/b": "c"}, format=CompositionFormat.FLAT)
    with pytest.raises(ValueError, match="template_id"):
        await client.update_composition(EHR_ID, UID_1, {"a/b": "c"}, format=CompositionFormat.FLAT)
    assert recorder.requests == []


async def test_update_puts_to_the_versioned_object_with_a_quoted_if_match() -> None:
    recorder = Recorder(_stored(UID_2))
    client = _client(recorder)

    updated = await client.update_composition(EHR_ID, UID_1, {"_type": "COMPOSITION"})

    request = recorder.last
    assert (request.method, request.url.path) == (
        "PUT",
        f"{API}/ehr/{EHR_ID}/composition/{OBJECT_ID}",
    )
    assert request.headers["If-Match"] == f'"{UID_1}"'
    assert (updated.uid, updated.version) == (UID_2, 2)


async def test_update_refuses_a_preceding_uid_that_is_not_a_version_uid() -> None:
    recorder = Recorder()
    client = _client(recorder)
    with pytest.raises(ValueError, match="version UID"):
        await client.update_composition(EHR_ID, str(OBJECT_ID), {"_type": "COMPOSITION"})
    assert recorder.requests == []


async def test_delete_addresses_the_preceding_version() -> None:
    recorder = Recorder(httpx2.Response(204))
    client = _client(recorder)

    assert await client.delete_composition(EHR_ID, UID_2) is None

    assert (recorder.last.method, recorder.last.url.path) == (
        "DELETE",
        f"{API}/ehr/{EHR_ID}/composition/{UID_2}",
    )


async def test_version_at_time_is_sent_with_its_offset() -> None:
    recorder = Recorder(_stored(body={"_type": "COMPOSITION"}))
    client = _client(recorder)
    at = datetime(2026, 12, 13, 14, 19, 38, 462271, tzinfo=timezone(timedelta(hours=2)))

    await client.get_composition(EHR_ID, OBJECT_ID, at_time=at)

    # "+" must not reach the server as a space.
    assert recorder.last.url.query == b"version_at_time=2026-12-13T14%3A19%3A38.462271%2B02%3A00"

    with pytest.raises(ValueError, match="timezone"):
        await client.get_composition(EHR_ID, OBJECT_ID, at_time=datetime(2026, 12, 13))
    with pytest.raises(ValueError, match="at_time"):
        await client.get_composition(EHR_ID, UID_1, at_time=at)
    assert len(recorder.requests) == 1


async def test_aql_is_posted_with_parameters_and_paging() -> None:
    answer = {"meta": {}, "q": "q", "columns": [{"name": "#0", "path": "c/uid/value"}], "rows": []}
    recorder = Recorder(httpx2.Response(200, json=answer))
    client = _client(recorder)

    await client.query("SELECT c/uid/value FROM EHR e CONTAINS COMPOSITION c")
    assert (recorder.last.method, recorder.last.url.path) == ("POST", f"{API}/query/aql")
    assert json.loads(recorder.last.content) == {
        "q": "SELECT c/uid/value FROM EHR e CONTAINS COMPOSITION c"
    }

    await client.query("q", {"ehr_id": str(EHR_ID), "n": 3}, offset=10, fetch=5)
    assert json.loads(recorder.last.content) == {
        "q": "q",
        "query_parameters": {"ehr_id": str(EHR_ID), "n": 3},
        "offset": 10,
        "fetch": 5,
    }
    # The query never travels in the URL.
    assert recorder.last.url.query == b""


async def test_aql_paging_arguments_are_checked() -> None:
    recorder = Recorder()
    client = _client(recorder)
    with pytest.raises(ValueError, match="fetch"):
        await client.query("q", offset=5)
    with pytest.raises(ValueError, match="offset"):
        await client.query("q", offset=-1, fetch=5)
    with pytest.raises(ValueError, match="fetch"):
        await client.query("q", fetch=0)
    with pytest.raises(ValueError, match="page_size"):
        await client.query_all("q", page_size=0)
    assert recorder.requests == []


async def test_directory_update_sends_if_match() -> None:
    folder_uid = f"{OBJECT_ID}::local.ehrbase.org::1"
    recorder = Recorder(_stored(UID_2))
    client = _client(recorder)

    await client.update_directory(EHR_ID, folder_uid, {"_type": "FOLDER"})
    assert (recorder.last.method, recorder.last.url.path) == (
        "PUT",
        f"{API}/ehr/{EHR_ID}/directory",
    )
    assert recorder.last.headers["If-Match"] == f'"{folder_uid}"'

    await client.get_directory(EHR_ID, path="episodes/2026")
    assert dict(recorder.last.url.params) == {"path": "episodes/2026"}


async def test_ehr_creation_with_a_subject_builds_an_ehr_status() -> None:
    ehr = {
        "system_id": {"value": "local.ehrbase.org"},
        "ehr_id": {"value": str(EHR_ID)},
        "ehr_status": {"id": {"value": UID_1}},
        "time_created": {"value": "2026-12-13T12:18:48.688387Z"},
    }
    recorder = Recorder(httpx2.Response(201, json=ehr))
    client = _client(recorder)

    await client.create_ehr(subject_id="synthetic-1", subject_namespace="strata-test")
    assert (recorder.last.method, recorder.last.url.path) == ("POST", f"{API}/ehr")
    status = json.loads(recorder.last.content)
    assert status["_type"] == "EHR_STATUS"
    assert status["subject"]["external_ref"]["namespace"] == "strata-test"
    assert status["subject"]["external_ref"]["id"]["value"] == "synthetic-1"
    assert (status["is_queryable"], status["is_modifiable"]) == (True, True)

    await client.create_ehr()
    assert recorder.last.content == b""

    await client.create_ehr(ehr_id=EHR_ID)
    assert (recorder.last.method, recorder.last.url.path) == ("PUT", f"{API}/ehr/{EHR_ID}")

    with pytest.raises(ValueError, match="subject_namespace"):
        await client.create_ehr(subject_id="synthetic-1")

    await client.get_ehr_by_subject("synthetic 1", "strata-test")
    assert dict(recorder.last.url.params) == {
        "subject_id": "synthetic 1",
        "subject_namespace": "strata-test",
    }


# --- tags: the client flag ----------------------------------------------------


async def test_tag_methods_send_nothing_when_the_flag_is_off() -> None:
    recorder = Recorder()
    client = _client(recorder)

    with pytest.raises(ItemTagsDisabledError):
        await client.get_composition_tags(EHR_ID, UID_1)
    with pytest.raises(ItemTagsDisabledError):
        await client.put_composition_tags(EHR_ID, UID_1, [ItemTag(key="k", value="v")])
    with pytest.raises(ItemTagsDisabledError):
        await client.delete_composition_tags(EHR_ID, UID_1, [OBJECT_ID])
    assert recorder.requests == []


async def test_tag_requests_go_to_the_experimental_path() -> None:
    recorder = Recorder(httpx2.Response(200, json=[]))
    client = _client(recorder, item_tags_enabled=True)
    path = f"/ehrbase/rest/experimental/tags/ehr/{EHR_ID}/composition/{OBJECT_ID}/item_tag"

    await client.get_composition_tags(EHR_ID, UID_1, keys=["a", "b"])
    assert (recorder.last.method, recorder.last.url.path) == ("GET", path)
    assert recorder.last.url.params.multi_items() == [("keys", "a"), ("keys", "b")]

    await client.put_composition_tags(EHR_ID, OBJECT_ID, [ItemTag(key="k", value="v")])
    assert (recorder.last.method, recorder.last.url.path) == ("PUT", path)
    assert recorder.last.headers["Prefer"] == "return=representation"
    assert json.loads(recorder.last.content) == [{"key": "k", "value": "v"}]

    with pytest.raises(ValueError, match="at least one"):
        await client.put_composition_tags(EHR_ID, UID_1, [])
    with pytest.raises(ValueError, match="at least one"):
        await client.delete_composition_tags(EHR_ID, UID_1, [])


async def test_an_unmapped_tag_path_means_the_server_has_tags_switched_off() -> None:
    # Spring's answer for a path no controller is mapped to; EHRbase's own 404s
    # ("EHR with id ... not found") stay NotFoundError.
    unmapped = httpx2.Response(
        404,
        json={
            "error": "Not Found",
            "message": "No resource found at path: rest/experimental/tags/ehr/x/composition/y",
        },
    )
    client = _client(Recorder(unmapped), item_tags_enabled=True)

    with pytest.raises(ItemTagsDisabledError) as raised:
        await client.get_composition_tags(EHR_ID, UID_1)
    assert raised.value.status == 404
    assert "ehrbase.rest.experimental.tags.enabled" in str(raised.value)
    assert str(EHR_ID) not in _shown(raised.value)


# --- authentication -----------------------------------------------------------


async def test_the_auth_header_provider_is_asked_for_every_request() -> None:
    tokens = iter(["first-secret", "second-secret"])
    recorder = Recorder(_stored(body={"_type": "COMPOSITION"}))
    client = _client(recorder, auth_headers=lambda: {"Authorization": f"Bearer {next(tokens)}"})

    await client.get_composition(EHR_ID, UID_1)
    await client.get_composition(EHR_ID, UID_1)

    assert [request.headers["Authorization"] for request in recorder.requests] == [
        "Bearer first-secret",
        "Bearer second-secret",
    ]


async def test_an_async_auth_header_provider_is_awaited() -> None:
    async def provider() -> dict[str, str]:
        return {"Authorization": "Basic c3ludGhldGlj"}

    recorder = Recorder(_stored(body={"_type": "COMPOSITION"}))
    client = _client(recorder, auth_headers=provider)
    await client.get_composition(EHR_ID, UID_1)
    assert recorder.last.headers["Authorization"] == "Basic c3ludGhldGlj"


async def test_credentials_stay_out_of_errors_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    recorder = Recorder(httpx2.Response(401, json={"error": "Unauthorized", "message": "no"}))
    client = _client(recorder, auth_headers=lambda: {"Authorization": "Bearer top-secret-token"})

    with caplog.at_level(logging.DEBUG), pytest.raises(AuthError) as raised:
        await client.get_ehr(EHR_ID)

    assert recorder.last.headers["Authorization"] == "Bearer top-secret-token"
    assert "top-secret-token" not in str(raised.value)
    assert "top-secret-token" not in repr(raised.value)
    assert "top-secret-token" not in caplog.text


# --- retries ------------------------------------------------------------------


def _shown(error: BaseException) -> str:
    return "\n".join([str(error), repr(error), *traceback.format_exception(error)])


def _unavailable(status: int = 503) -> httpx2.Response:
    return httpx2.Response(status, json={"error": "Unavailable", "message": "try later"})


async def test_an_idempotent_request_is_retried_a_bounded_number_of_times() -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    recorder = Recorder(
        _unavailable(503),
        httpx2.ConnectError("connection refused"),
        _stored(body={"_type": "COMPOSITION"}),
    )
    client = _client(recorder, max_retries=2, retry_backoff=0.5, sleep=sleep)

    fetched = await client.get_composition(EHR_ID, UID_1)

    assert fetched.uid == UID_1
    assert len(recorder.requests) == 3
    assert slept == [0.5, 1.0]


async def test_retries_stop_at_the_limit_and_raise_the_last_error() -> None:
    async def sleep(seconds: float) -> None:
        return None

    recorder = Recorder(_unavailable(502))
    client = _client(recorder, max_retries=2, sleep=sleep)
    with pytest.raises(ServerError) as raised:
        await client.get_ehr(EHR_ID)
    assert raised.value.status == 502
    assert len(recorder.requests) == 3

    recorder = Recorder(httpx2.ReadTimeout("timed out"))
    client = _client(recorder, max_retries=1, sleep=sleep)
    with pytest.raises(TransportError) as failed:
        await client.get_ehr(EHR_ID)
    assert failed.value.status is None
    assert failed.value.method == "GET"
    assert failed.value.url == f"{BASE}/rest/openehr/v1/ehr/{EHR_ID}"
    assert str(failed.value) == "GET /rest/openehr/v1/ehr/{ehr_id} failed: ReadTimeout"
    # The HTTP library's exception can name the full URL: it is not chained.
    assert failed.value.__cause__ is None
    assert str(EHR_ID) not in _shown(failed.value)
    assert len(recorder.requests) == 2


async def test_a_500_and_client_errors_are_not_retried() -> None:
    for answer, expected in (
        (
            httpx2.Response(500, json={"error": "Internal Server Error", "message": "x"}),
            ServerError,
        ),
        (httpx2.Response(400, json={"error": "Bad Request", "message": "x"}), ValidationError),
    ):
        recorder = Recorder(answer)
        client = _client(recorder, max_retries=3)
        with pytest.raises(expected):
            await client.get_ehr(EHR_ID)
        assert len(recorder.requests) == 1


async def test_writes_are_never_retried() -> None:
    async def sleep(seconds: float) -> None:
        raise AssertionError("a write must not wait for a retry")

    calls: list[Callable[[OpenEhrClient], Any]] = [
        lambda client: client.create_ehr(),
        lambda client: client.upload_template("<template/>"),
        lambda client: client.create_composition(EHR_ID, {"_type": "COMPOSITION"}),
        lambda client: client.update_composition(EHR_ID, UID_1, {"_type": "COMPOSITION"}),
        lambda client: client.delete_composition(EHR_ID, UID_1),
        lambda client: client.create_directory(EHR_ID, {"_type": "FOLDER"}),
        lambda client: client.update_directory(EHR_ID, UID_1, {"_type": "FOLDER"}),
        lambda client: client.put_composition_tags(EHR_ID, UID_1, [ItemTag(key="k")]),
        lambda client: client.delete_composition_tags(EHR_ID, UID_1, [OBJECT_ID]),
    ]
    for call in calls:
        for answer in (_unavailable(503), httpx2.ConnectError("connection refused")):
            recorder = Recorder(answer)
            client = _client(recorder, max_retries=3, sleep=sleep, item_tags_enabled=True)
            with pytest.raises((ServerError, TransportError)):
                await call(client)
            assert len(recorder.requests) == 1, recorder.last.method


async def test_an_aql_query_is_read_only_and_is_retried() -> None:
    async def sleep(seconds: float) -> None:
        return None

    answer = {"columns": [{"name": "#0", "path": "e/ehr_id/value"}], "rows": [["x"]]}
    recorder = Recorder(_unavailable(504), httpx2.Response(200, json=answer))
    client = _client(recorder, max_retries=1, sleep=sleep)

    result = await client.query("SELECT e/ehr_id/value FROM EHR e")
    assert result.rows == (("x",),)
    assert [request.method for request in recorder.requests] == ["POST", "POST"]


def test_retry_settings_are_checked() -> None:
    with pytest.raises(ValueError, match="max_retries"):
        OpenEhrClient(BASE, max_retries=-1)
    with pytest.raises(ValueError, match="base_url"):
        OpenEhrClient("ehrbase.test/ehrbase")
    with pytest.raises(ValueError, match="base_url") as with_credentials:
        OpenEhrClient("ftp://user:hunter2@ehrbase.test/ehrbase?token=abc")
    assert "hunter2" not in str(with_credentials.value)
    assert "abc" not in str(with_credentials.value)
    with pytest.raises(ValueError, match="timeout"):
        OpenEhrClient(BASE, timeout=0)


def test_arguments_are_not_echoed_in_value_errors() -> None:
    with pytest.raises(ValueError, match="version UID") as raised:
        VersionUid.parse(f"{OBJECT_ID}::local.ehrbase.org")
    assert str(OBJECT_ID) not in str(raised.value)


# --- timeouts -----------------------------------------------------------------


async def test_the_timeout_applies_to_every_request_of_an_injected_client() -> None:
    recorder = Recorder(_stored(body={"_type": "COMPOSITION"}))
    # An HTTP client that would wait forever by itself.
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(recorder), timeout=None)
    client = OpenEhrClient(BASE, http=http, timeout=7.5)

    await client.get_composition(EHR_ID, UID_1)
    await client.create_composition(EHR_ID, {"_type": "COMPOSITION"})

    for request in recorder.requests:
        assert request.extensions["timeout"] == {
            "connect": 7.5,
            "read": 7.5,
            "write": 7.5,
            "pool": 7.5,
        }


async def test_the_default_timeout_is_thirty_seconds() -> None:
    recorder = Recorder(_stored(body={"_type": "COMPOSITION"}))
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(recorder), timeout=None)
    await OpenEhrClient(BASE, http=http).get_composition(EHR_ID, UID_1)
    assert recorder.last.extensions["timeout"]["read"] == 30.0


async def test_a_version_is_read_from_the_versioned_composition() -> None:
    recorder = Recorder(httpx2.Response(404, json={"error": "Not Found", "message": "m"}))
    client = _client(recorder)
    with pytest.raises(NotFoundError):
        await client.get_version(EHR_ID, UID_2)
    assert (recorder.last.method, recorder.last.url.path) == (
        "GET",
        f"{API}/ehr/{EHR_ID}/versioned_composition/{OBJECT_ID}/version/{UID_2}",
    )
    with pytest.raises(ValueError, match="version UID"):
        await client.get_version(EHR_ID, str(OBJECT_ID))


async def test_a_contribution_is_a_write() -> None:
    recorder = Recorder(_unavailable(503))
    client = _client(recorder, max_retries=3)
    with pytest.raises(ServerError):
        await client.create_contribution(EHR_ID, {"_type": "CONTRIBUTION", "versions": []})
    assert len(recorder.requests) == 1
    assert (recorder.last.method, recorder.last.url.path) == (
        "POST",
        f"{API}/ehr/{EHR_ID}/contribution",
    )
    assert recorder.last.headers["Prefer"] == "return=representation"


# --- answers the client cannot use --------------------------------------------


async def test_a_success_without_the_expected_parts_is_a_protocol_error() -> None:
    # No ETag on a stored composition.
    client = _client(Recorder(httpx2.Response(204)))
    with pytest.raises(ProtocolError, match="ETag") as no_etag:
        await client.create_composition(EHR_ID, {"_type": "COMPOSITION"})
    assert str(no_etag.value).startswith("POST /rest/openehr/v1/ehr/{ehr_id}/composition -> 204")

    # An ETag that is not a version UID: neither it nor the EHR ID is shown.
    bad_etag = httpx2.Response(204, headers={"ETag": '"leaked-identifier-123"'})
    client = _client(Recorder(bad_etag))
    with pytest.raises(ProtocolError) as not_a_uid:
        await client.create_composition(EHR_ID, {"_type": "COMPOSITION"})
    assert "leaked-identifier-123" not in _shown(not_a_uid.value)
    assert str(EHR_ID) not in _shown(not_a_uid.value)

    # A body that is not JSON where JSON was asked for.
    client = _client(Recorder(httpx2.Response(200, text="<html/>", headers={"ETag": f'"{UID_1}"'})))
    with pytest.raises(ProtocolError, match="JSON") as raised:
        await client.get_composition(EHR_ID, UID_1)
    assert raised.value.status == 200
    assert "<html/>" not in str(raised.value)

    # JSON of the wrong shape.
    client = _client(Recorder(httpx2.Response(200, json={"ehr_id": "not an object"})))
    with pytest.raises(ProtocolError) as wrong_shape:
        await client.get_ehr(EHR_ID)
    assert "not an object" not in _shown(wrong_shape.value)
    assert str(EHR_ID) not in _shown(wrong_shape.value)


# --- the HTTP client it runs on -----------------------------------------------


async def test_an_injected_http_client_is_left_open() -> None:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(Recorder()))
    async with OpenEhrClient(BASE, http=http):
        pass
    assert not http.is_closed
    await http.aclose()


async def test_its_own_http_client_is_closed_and_does_not_read_proxy_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    client = OpenEhrClient(BASE, timeout=7.5)
    http = client.http
    assert http.timeout == httpx2.Timeout(7.5)
    # The CDR is reached directly; a proxy from the environment is not picked up.
    assert http.trust_env is False
    await client.aclose()
    assert http.is_closed
