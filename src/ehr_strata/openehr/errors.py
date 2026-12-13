"""Typed errors of the openEHR client.

Every failure the client reports is an :class:`OpenEhrError`.

The text of an error (``str()``, ``repr()`` and therefore a traceback) holds
the request method, the path *template*, the status and the standard phrase of
that status, and nothing else: ``GET /rest/openehr/v1/ehr/{ehr_id} -> 404 Not
Found``. It is safe to log.

The attributes ``url``, ``server_error`` and ``server_message`` are not. The
URL holds the EHR ID and the composition UID; the message is EHRbase's own
text and quotes identifiers and values from the rejected request, so both can
hold patient-related values. They are there for the caller to act on and must
never be written to a log, a metric label or a message shown to a user. This
package never logs them.
"""

from __future__ import annotations

import html
import json
import re
from http import HTTPStatus

import httpx2

_XML_ERROR = re.compile(r"<error>(.*?)</error>", re.DOTALL)
_XML_MESSAGE = re.compile(r"<message>(.*?)</message>", re.DOTALL)

# Spring's answer for a path that no controller is mapped to.
UNMAPPED_PATH_MESSAGE = "No resource found at path"


class OpenEhrError(Exception):
    """Base class of every error raised by :mod:`ehr_strata.openehr`.

    Attributes:
        status: HTTP status of the answer, or ``None`` when there was none.
        method: HTTP method of the request, or ``None`` when nothing was sent.
        path_template: the path of the request with its placeholders, e.g.
            ``/rest/openehr/v1/ehr/{ehr_id}``, or ``None`` when nothing was sent.
        url: URL of the request without query string, fragment and credentials.
            It holds identifiers (EHR ID, composition UID): never log it.
        server_error: the ``error`` field of EHRbase's answer, e.g. ``"Not Found"``.
            Server text: never log it.
        server_message: the ``message`` field of EHRbase's answer, or ``""``.
            It can quote identifiers and values of the request: never log it.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        method: str | None = None,
        path_template: str | None = None,
        url: str | None = None,
        server_error: str = "",
        server_message: str = "",
    ) -> None:
        """Create the error; ``message`` is what ``str()`` returns.

        ``message`` must not hold a URL, an identifier or server text.
        """
        super().__init__(message)
        self.status = status
        self.method = method
        self.path_template = path_template
        self.url = url
        self.server_error = server_error
        self.server_message = server_message


class TransportError(OpenEhrError):
    """No usable answer arrived: connection refused, timeout, broken transfer."""


class ProtocolError(OpenEhrError):
    """The server answered with success but not in the form the API promises."""


class ValidationError(OpenEhrError):
    """The server refused the request content (400 or 422).

    EHRbase uses 400 for content it cannot read (malformed JSON, an RM object
    with a missing mandatory attribute, an AQL query it cannot parse or does
    not implement) and 422 for content that is readable but breaks a rule
    (template constraints, an unknown template, an invalid item tag).
    """


class AuthError(OpenEhrError):
    """The request was not authenticated or not permitted (401 or 403)."""


class NotFoundError(OpenEhrError):
    """The addressed EHR, composition, template or folder does not exist (404)."""


class CompositionDeletedError(NotFoundError):
    """The composition exists but the requested version is its deletion.

    EHRbase answers ``204 No Content`` in this case, so ``status`` is 204 and
    there is no server message. Versions before the deletion stay readable by
    their version UID.
    """


class ConflictError(OpenEhrError):
    """The request conflicts with the state of the resource (409).

    Raised for a second EHR for the same subject, a template or directory that
    exists already, and a delete whose preceding version is not the latest.
    """


class PreconditionFailedError(ConflictError):
    """``If-Match`` did not name the latest version (412): a lost-update guard."""


class UnsupportedError(OpenEhrError):
    """The server does not offer the operation or representation.

    Covers 405, 406, 415 and 501, e.g. the ADL2 endpoints and deletion by
    versioned object ID, both ``501 Not Implemented`` in EHRbase.
    """


class ItemTagsDisabledError(UnsupportedError):
    """Item tags were used although they are switched off.

    Raised without sending anything when the client was created without
    ``item_tags_enabled`` (setting ``openehr.item_tags_enabled``), and with
    status 404 when the client flag is on but the server has no tag endpoints.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        status: int | None = None,
        method: str | None = None,
        path_template: str | None = None,
        url: str | None = None,
        server_error: str = "",
        server_message: str = "",
    ) -> None:
        """Create the error with an explanation of both switches."""
        super().__init__(
            message
            or (
                "Item tags are disabled in this client. They are an experimental EHRbase "
                "feature: set openehr.item_tags_enabled (OpenEhrClient(item_tags_enabled=True)) "
                "and start EHRbase with ehrbase.rest.experimental.tags.enabled=true."
            ),
            status=status,
            method=method,
            path_template=path_template,
            url=url,
            server_error=server_error,
            server_message=server_message,
        )


class ServerError(OpenEhrError):
    """The server failed (5xx other than 501)."""


_BY_STATUS: dict[int, type[OpenEhrError]] = {
    400: ValidationError,
    401: AuthError,
    403: AuthError,
    404: NotFoundError,
    405: UnsupportedError,
    406: UnsupportedError,
    409: ConflictError,
    412: PreconditionFailedError,
    415: UnsupportedError,
    422: ValidationError,
    501: UnsupportedError,
}


def safe_url(url: httpx2.URL) -> str:
    """Return ``url`` without query string, fragment, user name and password.

    Query strings can hold identifiers (``subject_id``) and a URL can hold
    credentials; neither belongs in an exception message or a log line.
    """
    return f"{url.scheme}://{url.netloc.decode('ascii')}{url.path}"


def read_error_body(response: httpx2.Response) -> tuple[str, str]:
    """Return the ``error`` and ``message`` fields of an error answer.

    EHRbase writes them as JSON, or as XML when the request asked for XML.
    Anything else (an empty body, a proxy's HTML page) gives two empty strings.
    """
    text = response.text
    if not text.strip():
        return "", ""
    content_type = response.headers.get("Content-Type", "")
    if "xml" in content_type or text.lstrip().startswith("<"):
        error = _XML_ERROR.search(text)
        message = _XML_MESSAGE.search(text)
        return (
            html.unescape(error.group(1)) if error else "",
            html.unescape(message.group(1)) if message else "",
        )
    try:
        body = json.loads(text)
    except ValueError:
        return "", ""
    if not isinstance(body, dict):
        return "", ""
    error_field, message_field = body.get("error"), body.get("message")
    return (
        error_field if isinstance(error_field, str) else "",
        message_field if isinstance(message_field, str) else "",
    )


# Fixed here because the standard library renamed some phrases between Python
# versions (422 is "Unprocessable Entity" up to 3.12 and "Unprocessable Content"
# after), and the text of an error must not depend on the interpreter.
_PHRASES: dict[int, str] = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    406: "Not Acceptable",
    409: "Conflict",
    412: "Precondition Failed",
    413: "Content Too Large",
    415: "Unsupported Media Type",
    422: "Unprocessable Entity",
    500: "Internal Server Error",
    501: "Not Implemented",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}


def status_phrase(status: int) -> str:
    """Return the reason phrase of an HTTP status, or ``""`` for an unknown one."""
    phrase = _PHRASES.get(status)
    if phrase is not None:
        return phrase
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return ""


def describe(method: str, path_template: str, status: int) -> str:
    """Return the one-line text of an HTTP error.

    Built from the method, the path template and the status only. The phrase
    is the standard one of the status, not the ``error`` field of the answer,
    which is server text like the message.
    """
    return f"{method} {path_template} -> {status} {status_phrase(status)}".rstrip()


def error_from_response(path_template: str, response: httpx2.Response) -> OpenEhrError:
    """Build the typed error for an HTTP answer that is not a success.

    The class follows the status. The text is :func:`describe`; the URL without
    its query string and EHRbase's ``error`` and ``message`` are attached as
    attributes only. The raw body is never copied into the error.
    """
    status = response.status_code
    error_class = _BY_STATUS.get(status)
    if error_class is None:
        error_class = ServerError if status >= 500 else OpenEhrError
    server_error, server_message = read_error_body(response)
    method = response.request.method
    return error_class(
        describe(method, path_template, status),
        status=status,
        method=method,
        path_template=path_template,
        url=safe_url(response.request.url),
        server_error=server_error,
        server_message=server_message,
    )
