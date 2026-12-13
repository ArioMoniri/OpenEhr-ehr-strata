"""Error mapping of the openEHR client: status and body in, typed exception out.

Pure functions over hand-built ``httpx2.Response`` objects; nothing is sent.
The bodies are copies of what EHRbase 2.40.0 answered during development. That
the server really answers this way is proven in
``tests/integration/test_openehr_client.py``, not here.
"""

from __future__ import annotations

import traceback

import httpx2
import pytest

from ehr_strata.openehr import (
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
from ehr_strata.openehr.errors import error_from_response, safe_url

URL = "http://127.0.0.1:8080/ehrbase/rest/openehr/v1/ehr"
TEMPLATE = "/rest/openehr/v1/ehr/{ehr_id}"


def _response(
    status: int,
    *,
    method: str = "GET",
    url: str = URL,
    json: object | None = None,
    text: str | None = None,
    content_type: str | None = None,
) -> httpx2.Response:
    headers = {"Content-Type": content_type} if content_type else None
    request = httpx2.Request(method, url)
    if json is not None:
        return httpx2.Response(status, json=json, headers=headers, request=request)
    return httpx2.Response(status, text=text or "", headers=headers, request=request)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, ValidationError),
        (401, AuthError),
        (403, AuthError),
        (404, NotFoundError),
        (405, UnsupportedError),
        (406, UnsupportedError),
        (409, ConflictError),
        (412, PreconditionFailedError),
        (415, UnsupportedError),
        (422, ValidationError),
        (500, ServerError),
        (501, UnsupportedError),
        (502, ServerError),
        (503, ServerError),
        (504, ServerError),
    ],
)
def test_each_status_maps_to_its_exception_type(status: int, expected: type[OpenEhrError]) -> None:
    error = error_from_response(TEMPLATE, _response(status, json={"error": "E", "message": "m"}))
    assert type(error) is expected
    assert error.status == status
    assert error.server_error == "E"
    assert error.server_message == "m"


@pytest.mark.parametrize("status", [402, 418, 429, 300, 302])
def test_an_unmapped_status_is_the_base_error(status: int) -> None:
    error = error_from_response(TEMPLATE, _response(status, json={"error": "E", "message": "m"}))
    assert type(error) is OpenEhrError
    assert error.status == status


def test_the_hierarchy_lets_callers_catch_broad_or_narrow() -> None:
    for narrow in (
        AuthError,
        ConflictError,
        NotFoundError,
        ProtocolError,
        ServerError,
        TransportError,
        UnsupportedError,
        ValidationError,
    ):
        assert issubclass(narrow, OpenEhrError)
    # A stale If-Match is 412 on update and 409 on delete: one except clause for both.
    assert issubclass(PreconditionFailedError, ConflictError)
    # "Deleted" is a kind of "not there".
    assert issubclass(CompositionDeletedError, NotFoundError)
    assert issubclass(ItemTagsDisabledError, UnsupportedError)
    assert issubclass(OpenEhrError, Exception)


def test_error_carries_method_url_status_and_the_server_message() -> None:
    error = error_from_response(
        TEMPLATE,
        _response(
            404,
            method="GET",
            url=URL + "/6f73d840-417d-49b3-bb6c-3754529aef6a",
            json={
                "error": "Not Found",
                "message": "EHR with id 6f73d840-417d-49b3-bb6c-3754529aef6a not found",
            },
        ),
    )
    assert error.method == "GET"
    assert error.url == URL + "/6f73d840-417d-49b3-bb6c-3754529aef6a"
    assert error.status == 404
    assert error.server_error == "Not Found"
    assert error.server_message == "EHR with id 6f73d840-417d-49b3-bb6c-3754529aef6a not found"
    assert error.path_template == TEMPLATE
    # The text has the path template, the status and the error class. The URL
    # and the message can hold identifiers and echoed values: attributes only.
    assert str(error) == f"GET {TEMPLATE} -> 404 Not Found"
    shown = "\n".join([str(error), repr(error), *traceback.format_exception(error)])
    assert "6f73d840" not in shown
    assert "EHR with id" not in shown


def test_the_query_string_and_credentials_never_reach_the_error() -> None:
    error = error_from_response(
        TEMPLATE,
        _response(
            404,
            url="http://user:hunter2@example.org:8080/ehrbase/rest/openehr/v1/ehr"
            "?subject_id=secret-subject&subject_namespace=ns#fragment",
            json={"error": "Not Found", "message": "No EHR with supplied subject parameters found"},
        ),
    )
    assert error.url == "http://example.org:8080/ehrbase/rest/openehr/v1/ehr"
    assert str(error) == f"GET {TEMPLATE} -> 404 Not Found"
    for secret in ("secret-subject", "hunter2", "user", "subject_id", "fragment"):
        assert secret not in str(error)
        assert secret not in repr(error)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://h/p?q=1", "http://h/p"),
        ("https://u:p@h:8443/a/b::c::1?x=y", "https://h:8443/a/b::c::1"),
        ("http://h/p", "http://h/p"),
        ("http://[::1]:8080/p?x", "http://[::1]:8080/p"),
    ],
)
def test_safe_url(url: str, expected: str) -> None:
    assert safe_url(httpx2.URL(url)) == expected


def test_an_xml_error_body_is_read_too() -> None:
    # What EHRbase sends when the request asked for application/xml.
    body = (
        "<?xml version='1.0' encoding='UTF-8'?><HashMap><error>Not Found</error>"
        "<message>Template with template_id 'x &amp; y' does not exist</message></HashMap>"
    )
    error = error_from_response(TEMPLATE, _response(404, text=body, content_type="application/xml"))
    assert isinstance(error, NotFoundError)
    assert error.server_error == "Not Found"
    assert error.server_message == "Template with template_id 'x & y' does not exist"


def test_a_spring_default_error_body_has_no_message() -> None:
    # 415 comes from Spring, not from EHRbase's own handler.
    error = error_from_response(
        TEMPLATE,
        _response(
            415,
            method="POST",
            json={
                "timestamp": "2026-12-13T12:20:18.347+00:00",
                "status": 415,
                "error": "Unsupported Media Type",
                "path": "/ehrbase/rest/openehr/v1/ehr/x/composition",
            },
        ),
    )
    assert isinstance(error, UnsupportedError)
    assert error.server_error == "Unsupported Media Type"
    assert error.server_message == ""
    assert str(error) == f"POST {TEMPLATE} -> 415 Unsupported Media Type"


@pytest.mark.parametrize(
    ("text", "content_type"),
    [
        ("", None),
        ("<html>Bad Gateway</html>", "text/html"),
        ("{not json", "application/json"),
        ('["a list"]', "application/json"),
        ('{"error": 5, "message": null}', "application/json"),
    ],
)
def test_an_unreadable_body_still_gives_a_typed_error(text: str, content_type: str | None) -> None:
    error = error_from_response(TEMPLATE, _response(502, text=text, content_type=content_type))
    assert isinstance(error, ServerError)
    assert error.status == 502
    assert error.server_message == ""
    # The reason phrase stands in for the missing error name; the body is not echoed.
    assert str(error) == f"GET {TEMPLATE} -> 502 Bad Gateway"


def test_the_error_name_in_the_text_is_a_status_phrase_not_server_text() -> None:
    # An "error" field that is not the phrase of the status is not trusted.
    error = error_from_response(
        TEMPLATE,
        _response(404, json={"error": "EHR 6f73d840 of Jane Doe", "message": "m"}),
    )
    assert error.server_error == "EHR 6f73d840 of Jane Doe"
    assert str(error) == f"GET {TEMPLATE} -> 404 Not Found"


def test_the_status_phrase_does_not_depend_on_the_python_version() -> None:
    # http.HTTPStatus(422).phrase is "Unprocessable Entity" up to Python 3.12
    # and "Unprocessable Content" from 3.13 on.
    error = error_from_response(TEMPLATE, _response(422, method="PUT", json={"error": "x"}))
    assert str(error) == f"PUT {TEMPLATE} -> 422 Unprocessable Entity"
    unknown = error_from_response(TEMPLATE, _response(599))
    assert str(unknown) == f"GET {TEMPLATE} -> 599"


def test_an_error_without_a_request_has_no_status() -> None:
    error = ItemTagsDisabledError()
    assert error.status is None
    assert error.method is None
    assert error.url is None
    assert "openehr.item_tags_enabled" in str(error)
    assert "ehrbase.rest.experimental.tags.enabled" in str(error)
