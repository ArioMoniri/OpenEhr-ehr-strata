"""Acceptance tests for the openEHR REST client (issue 4), against a real EHRbase.

Criterion 1: create and get EHR, upload and fetch a template (OPT and web
    template), create, update, get and delete a composition (canonical JSON and
    FLAT), run AQL, read and write the directory, read revision history.
Criterion 2: HTTP errors map to typed exceptions carrying status and EHRbase's message.
Criterion 3: composition tags on the experimental endpoint, behind a client flag.
Criterion 4: no test mocks the REST API. Every test here talks to the EHRbase
    started by ``make up`` and fails, through the ``stack`` fixture, when it is
    not running.

Every test creates its own EHR, so the tests are independent of each other and
of whatever the server already holds. All content is synthetic: the payloads
come from EHRbase's example endpoint for a test template that models nothing
clinical, with the free text replaced by an obviously synthetic marker.

Several tests pin what EHRbase 2.40.0 really answers where that differs from
what one would expect (a deleted composition is ``204``, not ``404``; the FLAT
example is not accepted back unchanged; AQL filters on
``commit_audit/time_committed`` but not on its ``/value``). They are meant to
fail on an EHRbase upgrade that changes the behaviour the design relies on.
"""

from __future__ import annotations

import copy
import logging
import os
import traceback
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.openehr import (
    AqlResult,
    CompositionDeletedError,
    CompositionFormat,
    ConflictError,
    Ehr,
    ItemTag,
    ItemTagsDisabledError,
    NotFoundError,
    OpenEhrClient,
    OpenEhrError,
    PreconditionFailedError,
    ServerError,
    UnsupportedError,
    ValidationError,
)

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

EHRBASE_VERSION = "2.40.0"
TEMPLATE_ID = "minimal_observation.en.v1"
TEMPLATE_FILE = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
# compose.yaml passes this to EHRbase as its system ID.
SYSTEM_ID = os.environ.get("EHRBASE_NODENAME", "local.ehrbase.org")

# openEHR terminology, group "audit change type".
CREATION, MODIFICATION, DELETED = "249", "251", "523"

# The archetype of the only ENTRY in the test template, as the web template names it.
OBSERVATION = "openEHR-EHR-OBSERVATION.minimal.v1"

# EVENT_CONTEXT keys that EHRbase 2.40.0 writes into FLAT output for this
# template but refuses to read back ("Could not consume Parts"), see
# test_the_flat_example_is_not_accepted_back_unchanged.
FLAT_CONTEXT_KEYS_NOT_READ_BACK = (
    "minimal/start_time",
    "minimal/setting|",
    "minimal/_end_time",
    "minimal/_health_care_facility|",
)


# --- fixtures and payload builders --------------------------------------------


@pytest.fixture
def ehrbase_url(stack: Any) -> str:
    """Base URL of the running EHRbase; ``stack`` fails the test when it is down."""
    return str(stack.ehrbase_url)


@pytest.fixture
async def client(ehrbase_url: str) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(ehrbase_url, item_tags_enabled=True) as openehr:
        yield openehr


@pytest.fixture
def opt_xml(repo_root: Path) -> str:
    return (repo_root / TEMPLATE_FILE).read_text(encoding="utf-8")


@pytest.fixture
async def template_id(client: OpenEhrClient, opt_xml: str) -> str:
    """Make sure the test template is on the server; it may be there already."""
    try:
        uploaded = await client.upload_template(opt_xml)
    except ConflictError:
        return TEMPLATE_ID
    assert uploaded == TEMPLATE_ID
    return uploaded


@pytest.fixture
async def ehr(client: OpenEhrClient) -> Ehr:
    return await client.create_ehr()


def _marker(label: str) -> str:
    return f"SYNTHETIC-{label}-{uuid.uuid4().hex}"


def _text_values(node: Any) -> list[dict[str, Any]]:
    """Return every DV_TEXT held by an ELEMENT below ``node``."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        value = node.get("value")
        is_element = node.get("_type") == "ELEMENT" and isinstance(value, dict)
        if is_element and value.get("_type") == "DV_TEXT":
            found.append(value)
        for child in node.values():
            found.extend(_text_values(child))
    elif isinstance(node, list):
        for child in node:
            found.extend(_text_values(child))
    return found


def _text_of(composition: dict[str, Any]) -> str:
    (text,) = _text_values(composition)
    return str(text["value"])


async def _canonical(client: OpenEhrClient, text: str) -> dict[str, Any]:
    """Build a canonical composition from the server's own example."""
    composition = await client.get_template_example(TEMPLATE_ID)
    assert composition["_type"] == "COMPOSITION"
    composition["composer"] = {"_type": "PARTY_IDENTIFIED", "name": "Synthetic Test Clinician"}
    composition["context"]["health_care_facility"]["name"] = "Synthetic Test Facility"
    (element_text,) = _text_values(composition)
    element_text["value"] = text
    return composition


def _flat_text_key(flat: dict[str, Any]) -> str:
    (key,) = [key for key in flat if key.endswith("/text")]
    return key


async def _flat(client: OpenEhrClient, text: str) -> dict[str, Any]:
    """Build a FLAT composition from the server's own example."""
    example = await client.get_template_example(TEMPLATE_ID, format=CompositionFormat.FLAT)
    flat = {
        key: value
        for key, value in example.items()
        if not key.startswith(FLAT_CONTEXT_KEYS_NOT_READ_BACK)
    }
    assert "minimal/composer|name" in flat
    flat["minimal/composer|name"] = "Synthetic Test Clinician"
    flat[_flat_text_key(flat)] = text
    return flat


def _shown(error: BaseException) -> str:
    """Everything a log or a console would show of an exception."""
    return "\n".join([str(error), repr(error), *traceback.format_exception(error)])


def _coded(value: str, code: str) -> dict[str, Any]:
    return {
        "_type": "DV_CODED_TEXT",
        "value": value,
        "defining_code": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "openehr"},
            "code_string": code,
        },
    }


def _contribution(compositions: list[dict[str, Any]]) -> dict[str, Any]:
    """A CONTRIBUTION that creates the given compositions in one commit."""
    audit = {
        "_type": "AUDIT_DETAILS",
        "system_id": SYSTEM_ID,
        "change_type": _coded("creation", CREATION),
        "committer": {"_type": "PARTY_IDENTIFIED", "name": "Synthetic Test Committer"},
    }
    return {
        "_type": "CONTRIBUTION",
        "versions": [
            {
                "_type": "ORIGINAL_VERSION",
                "commit_audit": audit,
                "lifecycle_state": _coded("complete", "532"),
                "data": composition,
            }
            for composition in compositions
        ],
        "audit": audit,
    }


def _now() -> datetime:
    return datetime.now(tz=UTC)


# --- status -------------------------------------------------------------------


async def test_status_reports_the_pinned_ehrbase(client: OpenEhrClient) -> None:
    status = await client.status()
    assert status.ehrbase_version == EHRBASE_VERSION
    assert status.postgres_version.startswith("PostgreSQL 16.")


# --- criterion 1: EHR ---------------------------------------------------------


async def test_create_an_ehr_and_get_it(client: OpenEhrClient) -> None:
    before = _now()
    created = await client.create_ehr()

    assert isinstance(created.ehr_id, uuid.UUID)
    assert created.system_id == SYSTEM_ID
    # In the EHR resource, ehr_status is a reference to the status version.
    assert created.ehr_status_uid.endswith(f"::{SYSTEM_ID}::1")
    assert created.time_created.utcoffset() is not None
    assert abs((created.time_created - before).total_seconds()) < 300

    assert await client.get_ehr(created.ehr_id) == created


async def test_create_an_ehr_with_a_subject_and_find_it_by_subject(client: OpenEhrClient) -> None:
    subject_id, namespace = _marker("subject"), "strata-test"
    created = await client.create_ehr(subject_id=subject_id, subject_namespace=namespace)

    found = await client.get_ehr_by_subject(subject_id, namespace)
    assert found == created

    with pytest.raises(ConflictError) as duplicate:
        await client.create_ehr(subject_id=subject_id, subject_namespace=namespace)
    assert duplicate.value.status == 409
    assert not isinstance(duplicate.value, PreconditionFailedError)
    assert "already used by a different EHR" in duplicate.value.server_message

    unknown_subject = _marker("nobody")
    with pytest.raises(NotFoundError) as missing:
        await client.get_ehr_by_subject(unknown_subject, namespace)
    assert missing.value.status == 404
    assert "No EHR with supplied subject parameters found" in missing.value.server_message
    # The subject ID travels in the query string and is kept out of the error.
    assert "?" not in missing.value.url
    assert subject_id not in _shown(duplicate.value)
    # The traceback shows source lines, so the generated value is looked for.
    assert unknown_subject not in _shown(missing.value)


async def test_create_an_ehr_with_a_given_id(client: OpenEhrClient) -> None:
    ehr_id = uuid.uuid4()
    created = await client.create_ehr(ehr_id=ehr_id)
    assert created.ehr_id == ehr_id

    with pytest.raises(ConflictError) as duplicate:
        await client.create_ehr(ehr_id=ehr_id)
    assert duplicate.value.status == 409
    assert not isinstance(duplicate.value, PreconditionFailedError)
    assert "already exists" in duplicate.value.server_message
    # The message quotes the EHR ID; it is an attribute, not part of the text.
    assert str(ehr_id) in duplicate.value.server_message
    assert str(ehr_id) not in _shown(duplicate.value)


async def test_an_unknown_ehr_is_a_typed_not_found(client: OpenEhrClient, ehrbase_url: str) -> None:
    ehr_id = uuid.uuid4()
    with pytest.raises(NotFoundError) as raised:
        await client.get_ehr(ehr_id)

    error = raised.value
    assert isinstance(error, OpenEhrError)
    assert error.status == 404
    assert error.server_message == f"EHR with id {ehr_id} not found"
    assert error.server_error == "Not Found"
    assert error.method == "GET"
    assert error.url == f"{ehrbase_url}/rest/openehr/v1/ehr/{ehr_id}"
    # The text names the path template, the status and the error class only:
    # identifiers and the server's message stay in the attributes.
    assert str(error) == "GET /rest/openehr/v1/ehr/{ehr_id} -> 404 Not Found"
    assert error.path_template == "/rest/openehr/v1/ehr/{ehr_id}"
    assert str(ehr_id) not in _shown(error)


# --- criterion 1: templates ---------------------------------------------------


async def test_upload_a_template_and_fetch_it_as_opt_and_as_web_template(
    client: OpenEhrClient, opt_xml: str
) -> None:
    # EHRbase has no way to remove a template through the openEHR API, so the
    # upload is proven with a copy under an ID no earlier run can have used.
    template_id = f"strata_test_{uuid.uuid4().hex}.en.v1"
    variant = opt_xml.replace(TEMPLATE_ID, template_id)
    assert variant != opt_xml

    assert await client.upload_template(variant) == template_id

    listed = {summary.template_id: summary for summary in await client.list_templates()}
    assert template_id in listed
    assert listed[template_id].archetype_id == "openEHR-EHR-COMPOSITION.minimal.v1"
    assert listed[template_id].concept == "Minimal observation"
    assert listed[template_id].created_timestamp.utcoffset() is not None

    fetched = await client.get_template_opt(template_id)
    assert fetched.lstrip().startswith("<template")
    assert f"<value>{template_id}</value>" in fetched

    web_template = await client.get_web_template(template_id)
    assert web_template["templateId"] == template_id
    assert web_template["tree"]["rmType"] == "COMPOSITION"
    paths = [child.get("aqlPath") for child in web_template["tree"]["children"]]
    assert f"/content[{OBSERVATION}]" in paths

    with pytest.raises(ConflictError) as again:
        await client.upload_template(variant)
    assert again.value.status == 409
    assert not isinstance(again.value, PreconditionFailedError)
    assert again.value.server_message == (
        f"Operational template with this template ID already exists: {template_id}"
    )


async def test_template_errors_are_typed(client: OpenEhrClient) -> None:
    unknown = f"strata_missing_{uuid.uuid4().hex}.v0"

    # EHRbase answers these in XML or JSON depending on the Accept header; the
    # message is read from either.
    with pytest.raises(NotFoundError) as no_opt:
        await client.get_template_opt(unknown)
    assert no_opt.value.status == 404
    assert no_opt.value.server_message == f"Template with template_id '{unknown}' does not exist"

    with pytest.raises(NotFoundError) as no_web_template:
        await client.get_web_template(unknown)
    assert no_web_template.value.server_message == no_opt.value.server_message

    with pytest.raises(ValidationError) as not_a_template:
        await client.upload_template("<template>not an operational template</template>")
    assert not_a_template.value.status == 400
    assert "not a template" in not_a_template.value.server_message


# --- criterion 1: compositions, canonical JSON --------------------------------


async def test_create_and_get_a_canonical_composition(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    text = _marker("canonical")
    created = await client.create_composition(ehr.ehr_id, await _canonical(client, text))

    assert created.ehr_id == ehr.ehr_id
    assert created.uid == f"{created.versioned_object_id}::{SYSTEM_ID}::1"
    assert created.version == 1
    assert created.format is CompositionFormat.CANONICAL
    # Without return_body the server sends 204 and no representation.
    assert created.body is None

    by_version = await client.get_composition(ehr.ehr_id, created.uid)
    assert by_version.uid == created.uid
    assert by_version.body is not None
    assert by_version.body["uid"]["value"] == created.uid
    assert by_version.body["archetype_details"]["template_id"]["value"] == template_id
    assert _text_of(by_version.body) == text

    latest = await client.get_composition(ehr.ehr_id, created.versioned_object_id)
    assert latest.uid == created.uid
    assert latest.body == by_version.body


async def test_create_can_return_the_stored_representation(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    text = _marker("representation")
    created = await client.create_composition(
        ehr.ehr_id, await _canonical(client, text), return_body=True
    )
    assert created.body is not None
    assert created.body["uid"] == {"_type": "OBJECT_VERSION_ID", "value": created.uid}
    assert _text_of(created.body) == text


async def test_update_a_composition_and_read_earlier_versions(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    first_text, second_text = _marker("v1"), _marker("v2")
    first = await client.create_composition(ehr.ehr_id, await _canonical(client, first_text))

    second = await client.update_composition(
        ehr.ehr_id, first.uid, await _canonical(client, second_text), return_body=True
    )
    assert second.versioned_object_id == first.versioned_object_id
    assert second.version == 2
    assert second.uid == f"{first.versioned_object_id}::{SYSTEM_ID}::2"
    assert second.body is not None
    assert _text_of(second.body) == second_text

    latest = await client.get_composition(ehr.ehr_id, first.versioned_object_id)
    assert latest.uid == second.uid

    # The earlier version stays readable by its version UID ...
    earlier = await client.get_composition(ehr.ehr_id, first.uid)
    assert earlier.body is not None
    assert _text_of(earlier.body) == first_text

    # ... and by time: the version that was current when the second was not yet committed.
    history = await client.get_revision_history(ehr.ehr_id, first.versioned_object_id)
    at_first_commit = await client.get_composition(
        ehr.ehr_id, first.versioned_object_id, at_time=history[0].time_committed
    )
    assert at_first_commit.uid == first.uid

    with pytest.raises(NotFoundError):
        await client.get_composition(
            ehr.ehr_id, first.versioned_object_id, at_time=datetime(2000, 1, 1, tzinfo=UTC)
        )


async def test_an_update_from_a_stale_version_is_a_typed_conflict(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    first = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("v1")))
    second = await client.update_composition(
        ehr.ehr_id, first.uid, await _canonical(client, _marker("v2"))
    )

    with pytest.raises(PreconditionFailedError) as raised:
        await client.update_composition(
            ehr.ehr_id, first.uid, await _canonical(client, _marker("lost-update"))
        )

    error = raised.value
    assert isinstance(error, ConflictError)
    assert error.status == 412
    assert error.server_message == "If-Match version_uid does not match latest version"
    assert error.method == "PUT"
    # Nothing was written.
    assert (await client.get_composition(ehr.ehr_id, first.versioned_object_id)).uid == second.uid


async def test_delete_a_composition_then_get_it(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    text = _marker("to-delete")
    created = await client.create_composition(ehr.ehr_id, await _canonical(client, text))

    await client.delete_composition(ehr.ehr_id, created.uid)

    # EHRbase answers 204 No Content, not 404, for a deleted composition. The
    # client turns that into a not-found error that says it was deleted.
    with pytest.raises(CompositionDeletedError) as raised:
        await client.get_composition(ehr.ehr_id, created.versioned_object_id)
    assert isinstance(raised.value, NotFoundError)
    assert raised.value.status == 204
    assert raised.value.server_message == ""

    # The deletion is version 2; asking for it by version UID is 204 as well.
    with pytest.raises(CompositionDeletedError):
        await client.get_composition(ehr.ehr_id, f"{created.versioned_object_id}::{SYSTEM_ID}::2")

    # The version before the deletion is still served.
    before_deletion = await client.get_composition(ehr.ehr_id, created.uid)
    assert before_deletion.body is not None
    assert _text_of(before_deletion.body) == text

    # Deleting again: there is no live composition under that UID any more.
    with pytest.raises(NotFoundError) as again:
        await client.delete_composition(ehr.ehr_id, created.uid)
    assert not isinstance(again.value, CompositionDeletedError)
    assert again.value.status == 404

    # Nor can it be brought back with an update.
    with pytest.raises(ConflictError):
        await client.update_composition(
            ehr.ehr_id, created.uid, await _canonical(client, _marker("revive"))
        )


async def test_a_delete_from_a_stale_version_is_a_typed_conflict(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    first = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("v1")))
    second = await client.update_composition(
        ehr.ehr_id, first.uid, await _canonical(client, _marker("v2"))
    )

    # A stale delete is 409, where a stale update is 412; both are ConflictError.
    with pytest.raises(ConflictError) as raised:
        await client.delete_composition(ehr.ehr_id, first.uid)
    assert raised.value.status == 409
    assert not isinstance(raised.value, PreconditionFailedError)
    assert raised.value.server_message == "If-Match version_uid does not match latest version"
    assert (await client.get_composition(ehr.ehr_id, first.versioned_object_id)).uid == second.uid


async def test_delete_needs_a_version_uid(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    created = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("x")))

    # EHRbase does not implement deletion by versioned object ID: 501.
    with pytest.raises(UnsupportedError) as raised:
        await client.delete_composition(ehr.ehr_id, str(created.versioned_object_id))
    assert raised.value.status == 501
    assert raised.value.server_error == "Not Implemented"
    assert (await client.get_composition(ehr.ehr_id, created.uid)).uid == created.uid


async def test_invalid_compositions_are_typed_validation_errors(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    valid = await _canonical(client, _marker("valid"))

    # A value the template does not allow: 422 with the offending path.
    wrong_category = copy.deepcopy(valid)
    wrong_category["category"]["defining_code"]["code_string"] = "431"
    with pytest.raises(ValidationError) as rejected:
        await client.create_composition(ehr.ehr_id, wrong_category)
    assert rejected.value.status == 422
    assert rejected.value.server_error == "Unprocessable Entity"
    assert rejected.value.server_message.startswith("/category: ")
    assert rejected.value.method == "POST"

    # A composition that is not a valid RM object at all: 400.
    with pytest.raises(ValidationError) as malformed:
        await client.create_composition(ehr.ehr_id, {"_type": "COMPOSITION"})
    assert malformed.value.status == 400
    assert malformed.value.server_message == "Composition missing mandatory attribute: name"

    # A template the server does not have: 422.
    unknown_template = copy.deepcopy(valid)
    unknown_template["archetype_details"]["template_id"]["value"] = "strata_missing.v0"
    with pytest.raises(ValidationError) as no_template:
        await client.create_composition(ehr.ehr_id, unknown_template)
    assert no_template.value.status == 422
    assert "does not exist" in no_template.value.server_message

    # An EHR the server does not have: 404.
    with pytest.raises(NotFoundError):
        await client.create_composition(uuid.uuid4(), valid)

    # None of the rejected requests stored anything.
    stored = await client.query(
        "SELECT c/uid/value FROM EHR e CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id",
        {"ehr_id": str(ehr.ehr_id)},
    )
    assert stored.rows == ()


async def test_what_ehrbase_validation_lets_through(
    client: OpenEhrClient, ehr: Ehr, template_id: str, opt_xml: str
) -> None:
    """Characterisation of EHRbase 2.40.0 in its default configuration.

    Not a contract of the client: this pins what the server does with content
    that breaks the template, because validation by committing to EHRbase
    (ADR-0004) depends on it. The template constrains the element's value to
    DV_TEXT.
    """
    assert "<rm_type_name>DV_TEXT</rm_type_name>" in opt_xml

    async def commit(value: dict[str, Any]) -> dict[str, Any]:
        composition = await _canonical(client, _marker("typed"))
        (text,) = _text_values(composition)
        text.clear()
        text.update(value)
        stored = await client.create_composition(ehr.ehr_id, composition, return_body=True)
        assert stored.body is not None
        assert _text_values(stored.body) == []
        element: dict[str, Any] = stored.body["content"][0]["data"]["events"][0]["data"]["items"][0]
        return element

    # Wrong data value types are stored, not rejected.
    for wrong_type in (
        {"_type": "DV_QUANTITY", "magnitude": 1.0, "units": "mm"},
        {"_type": "DV_COUNT", "magnitude": 3},
        {"_type": "DV_BOOLEAN", "value": True},
        {"_type": "DV_DATE_TIME", "value": "2020-01-01T00:00:00Z"},
    ):
        assert (await commit(wrong_type))["value"] == wrong_type

    # What is caught is a value that is invalid as an RM object in itself.
    with pytest.raises(ValidationError) as no_units:
        await commit({"_type": "DV_QUANTITY", "magnitude": 1.0})
    assert no_units.value.status == 422
    with pytest.raises(ValidationError) as no_such_type:
        await commit({"_type": "DV_NO_SUCH_TYPE", "value": 1})
    assert no_such_type.value.status == 400

    # Two mistakes are answered with 500 instead of a client error. One is a
    # value of the right type that the database cannot hold: a NUL character.
    with pytest.raises(ServerError) as nul_character:
        await commit({"_type": "DV_TEXT", "value": "a\u0000b"})
    assert nul_character.value.status == 500
    # The other is a FLAT composition for a template the server does not have.
    # (A FLAT write with no template ID at all is 500 too; the client refuses
    # that before sending.) No wrong data value type gave a 500 with this template.
    with pytest.raises(ServerError) as unknown_flat_template:
        await client.create_composition(
            ehr.ehr_id,
            await _flat(client, _marker("flat")),
            format=CompositionFormat.FLAT,
            template_id="strata_missing.v0",
        )
    assert unknown_flat_template.value.status == 500


async def test_error_text_does_not_carry_identifiers_or_server_messages(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    created = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("x")))
    wrong_category = await _canonical(client, _marker("y"))
    wrong_category["category"]["defining_code"]["code_string"] = "431"

    with pytest.raises(ValidationError) as rejected:
        await client.update_composition(ehr.ehr_id, created.uid, wrong_category)
    error = rejected.value
    # EHRbase echoes the offending value in its message.
    assert "found: 431" in error.server_message
    assert str(error) == (
        "PUT /rest/openehr/v1/ehr/{ehr_id}/composition/{uid} -> 422 Unprocessable Entity"
    )
    shown = _shown(error)
    assert "431" not in shown
    assert error.server_message not in shown
    assert str(ehr.ehr_id) not in shown
    assert str(created.versioned_object_id) not in shown
    # Both stay available to the caller.
    assert str(ehr.ehr_id) in (error.url or "")

    await client.delete_composition(ehr.ehr_id, created.uid)
    with pytest.raises(CompositionDeletedError) as deleted:
        await client.get_composition(ehr.ehr_id, created.versioned_object_id)
    assert str(deleted.value).startswith(
        "GET /rest/openehr/v1/ehr/{ehr_id}/composition/{uid} -> 204"
    )
    assert str(created.versioned_object_id) not in _shown(deleted.value)


async def test_a_client_supplied_uid_is_accepted_only_as_version_one(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    composition = await _canonical(client, _marker("own-uid"))

    own_uid = f"{uuid.uuid4()}::{SYSTEM_ID}::1"
    composition["uid"] = {"_type": "OBJECT_VERSION_ID", "value": own_uid}
    assert (await client.create_composition(ehr.ehr_id, composition)).uid == own_uid

    composition["uid"]["value"] = f"{uuid.uuid4()}::{SYSTEM_ID}::2"
    with pytest.raises(ValidationError) as wrong_version:
        await client.create_composition(ehr.ehr_id, composition)
    assert "Expect Version 1" in wrong_version.value.server_message

    composition["uid"]["value"] = f"{uuid.uuid4()}::other.example.org::1"
    with pytest.raises(ValidationError) as wrong_system:
        await client.create_composition(ehr.ehr_id, composition)
    assert "Mismatch of creating_system_id" in wrong_system.value.server_message


# --- criterion 1: compositions, FLAT ------------------------------------------


async def test_create_get_and_update_a_flat_composition(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    first_text, second_text = _marker("flat-v1"), _marker("flat-v2")
    flat = await _flat(client, first_text)
    text_key = _flat_text_key(flat)

    created = await client.create_composition(
        ehr.ehr_id,
        flat,
        format=CompositionFormat.FLAT,
        template_id=template_id,
        return_body=True,
    )
    assert created.format is CompositionFormat.FLAT
    assert created.version == 1
    assert created.body is not None
    assert created.body[text_key] == first_text
    assert created.body["minimal/_uid"] == created.uid

    as_flat = await client.get_composition(ehr.ehr_id, created.uid, format=CompositionFormat.FLAT)
    assert as_flat.format is CompositionFormat.FLAT
    assert as_flat.body == created.body

    # The same composition read as canonical JSON.
    as_canonical = await client.get_composition(ehr.ehr_id, created.uid)
    assert as_canonical.body is not None
    assert as_canonical.body["_type"] == "COMPOSITION"
    assert _text_of(as_canonical.body) == first_text

    flat[text_key] = second_text
    updated = await client.update_composition(
        ehr.ehr_id,
        created.uid,
        flat,
        format=CompositionFormat.FLAT,
        template_id=template_id,
        return_body=True,
    )
    assert updated.version == 2
    assert updated.body is not None
    assert updated.body[text_key] == second_text

    with pytest.raises(PreconditionFailedError):
        await client.update_composition(
            ehr.ehr_id, created.uid, flat, format=CompositionFormat.FLAT, template_id=template_id
        )

    await client.delete_composition(ehr.ehr_id, updated.uid)
    with pytest.raises(CompositionDeletedError):
        await client.get_composition(
            ehr.ehr_id, created.versioned_object_id, format=CompositionFormat.FLAT
        )


async def test_the_flat_example_is_not_accepted_back_unchanged(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    """Pin a quirk of EHRbase 2.40.0 that anything writing FLAT has to know.

    For this template the server writes the EVENT_CONTEXT attributes into FLAT
    output (the example and stored compositions alike) under keys it does not
    accept as input.
    """
    example = await client.get_template_example(template_id, format=CompositionFormat.FLAT)
    assert any(key.startswith(FLAT_CONTEXT_KEYS_NOT_READ_BACK) for key in example)

    with pytest.raises(ValidationError) as raised:
        await client.create_composition(
            ehr.ehr_id, example, format=CompositionFormat.FLAT, template_id=template_id
        )
    assert raised.value.status == 400
    assert raised.value.server_message.startswith("Could not consume Parts [")
    assert "minimal/start_time" in raised.value.server_message

    # A path the template does not have is rejected the same way.
    flat = await _flat(client, _marker("flat"))
    flat["minimal/minimal:0/no_such_element"] = "x"
    with pytest.raises(ValidationError) as unknown_path:
        await client.create_composition(
            ehr.ehr_id, flat, format=CompositionFormat.FLAT, template_id=template_id
        )
    assert "minimal/minimal:0/no_such_element" in unknown_path.value.server_message


# --- criterion 1: revision history --------------------------------------------


async def test_revision_history_lists_creation_modification_and_deletion(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    before = _now()
    first = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("v1")))
    second = await client.update_composition(
        ehr.ehr_id, first.uid, await _canonical(client, _marker("v2"))
    )
    await client.delete_composition(ehr.ehr_id, second.uid)

    history = await client.get_revision_history(ehr.ehr_id, first.versioned_object_id)

    # The deletion is a version of its own, one after the version it removed.
    assert [item.version_uid for item in history] == [
        f"{first.versioned_object_id}::{SYSTEM_ID}::{version}" for version in (1, 2, 3)
    ]
    assert [item.change_type_code for item in history] == [CREATION, MODIFICATION, DELETED]
    assert [item.change_type for item in history] == ["creation", "modification", "deleted"]
    times = [item.time_committed for item in history]
    assert all(time.utcoffset() is not None for time in times)
    assert times == sorted(times)
    assert len(set(times)) == 3
    assert abs((times[0] - before).total_seconds()) < 300
    assert {item.system_id for item in history} == {SYSTEM_ID}

    with pytest.raises(NotFoundError):
        await client.get_revision_history(ehr.ehr_id, uuid.uuid4())


# --- criterion 1: AQL ---------------------------------------------------------


async def test_aql_with_parameters_returns_rows_with_column_names(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    text = _marker("aql")
    created = await client.create_composition(ehr.ehr_id, await _canonical(client, text))

    result = await client.query(
        "SELECT c/uid/value AS uid, c/archetype_details/template_id/value, "
        "o/data[at0001]/events[at0002]/data[at0003]/items[at0004]/value/value AS text "
        f"FROM EHR e CONTAINS COMPOSITION c CONTAINS OBSERVATION o[{OBSERVATION}] "
        "WHERE e/ehr_id/value = $ehr_id",
        {"ehr_id": str(ehr.ehr_id)},
    )

    assert isinstance(result, AqlResult)
    # A column without an alias is named by its position.
    assert [column.name for column in result.columns] == ["uid", "#1", "text"]
    assert result.columns[1].path == "c/archetype_details/template_id/value"
    assert result.rows == ((created.uid, template_id, text),)
    assert result.records() == [{"uid": created.uid, "#1": template_id, "text": text}]

    nothing = await client.query(
        "SELECT c/uid/value FROM EHR e CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id",
        {"ehr_id": str(uuid.uuid4())},
    )
    assert nothing.rows == ()
    assert nothing.records() == []


async def test_aql_paging_with_offset_and_fetch(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    created = [
        (await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("p")))).uid
        for _ in range(5)
    ]
    query = (
        "SELECT c/uid/value AS uid FROM EHR e CONTAINS COMPOSITION c "
        "WHERE e/ehr_id/value = $ehr_id ORDER BY c/uid/value"
    )
    parameters = {"ehr_id": str(ehr.ehr_id)}

    page = await client.query(query, parameters, offset=1, fetch=2)
    assert [row[0] for row in page.rows] == sorted(created)[1:3]
    assert (page.offset, page.fetch) == (1, 2)

    pages = [page async for page in client.query_pages(query, parameters, page_size=2)]
    assert [len(page.rows) for page in pages] == [2, 2, 1]
    assert [row[0] for page in pages for row in page.rows] == sorted(created)

    everything = await client.query_all(query, parameters, page_size=2)
    assert [record["uid"] for record in everything.records()] == sorted(created)
    assert [column.name for column in everything.columns] == ["uid"]

    # An exact multiple of the page size ends with one empty request, not a short page.
    exact = [page async for page in client.query_pages(query, parameters, page_size=5)]
    assert [len(page.rows) for page in exact] == [5]


async def test_aql_errors_are_typed(client: OpenEhrClient) -> None:
    with pytest.raises(ValidationError) as syntax:
        await client.query("SELEKT nothing")
    assert syntax.value.status == 400
    assert syntax.value.server_message.startswith("Could not parse AQL query")
    assert syntax.value.method == "POST"

    # EHRbase rejects paging parameters on a query that has its own LIMIT.
    with pytest.raises(ValidationError) as limit_and_fetch:
        await client.query("SELECT e/ehr_id/value FROM EHR e LIMIT 1", fetch=1)
    assert limit_and_fetch.value.status == 422
    assert "LIMIT clause" in limit_and_fetch.value.server_message


async def test_aql_over_version_returns_uid_commit_time_and_change_type(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    """What change detection (ADR-0008) can read from AQL on EHRbase 2.40.0."""
    kept = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("kept")))
    changed = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("v1")))
    changed = await client.update_composition(
        ehr.ehr_id, changed.uid, await _canonical(client, _marker("v2"))
    )
    removed = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("rm")))
    await client.delete_composition(ehr.ehr_id, removed.uid)

    result = await client.query(
        "SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid, "
        "v/commit_audit/time_committed AS committed, "
        "v/commit_audit/time_committed/value AS committed_value, "
        "v/commit_audit/change_type/defining_code/code_string AS change, "
        "v/contribution/id/value AS contribution "
        "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c "
        "WHERE e/ehr_id/value = $ehr_id ORDER BY v/commit_audit/time_committed",
        {"ehr_id": str(ehr.ehr_id)},
    )
    records = result.records()

    # Only the latest version of each live composition: the deleted one is gone,
    # the updated one appears once, as version 2 with change type "modification".
    assert [(record["uid"], record["change"]) for record in records] == [
        (kept.uid, CREATION),
        (changed.uid, MODIFICATION),
    ]
    assert {record["ehr_id"] for record in records} == {str(ehr.ehr_id)}
    for record in records:
        # time_committed is selectable as an object and as its value.
        assert record["committed"] == {"_type": "DV_DATE_TIME", "value": record["committed_value"]}
        assert uuid.UUID(record["contribution"])

    # The time is the commit time of that version in the revision history.
    history = await client.get_revision_history(ehr.ehr_id, changed.versioned_object_id)
    assert history[-1].version_uid == changed.uid
    assert datetime.fromisoformat(records[1]["committed_value"]) == history[-1].time_committed


async def test_aql_can_filter_on_commit_time_but_not_on_its_value_path(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    """The watermark query of ADR-0008, in the form EHRbase 2.40.0 accepts."""
    first = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("a")))
    second = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("b")))
    history = await client.get_revision_history(ehr.ehr_id, first.versioned_object_id)
    watermark = history[0].time_committed.isoformat()
    parameters = {"ehr_id": str(ehr.ehr_id), "watermark": watermark}
    select = (
        "SELECT v/uid/value, v/commit_audit/time_committed "
        "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id "
    )

    after = await client.query(
        select + "AND v/commit_audit/time_committed > $watermark "
        "ORDER BY v/commit_audit/time_committed",
        parameters,
    )
    assert [row[0] for row in after.rows] == [second.uid]

    from_watermark = await client.query(
        select + "AND v/commit_audit/time_committed >= $watermark "
        "ORDER BY v/commit_audit/time_committed",
        parameters,
    )
    assert [row[0] for row in from_watermark.rows] == [first.uid, second.uid]

    # The form written in ADR-0008, with /value, is refused in WHERE and in ORDER BY.
    with pytest.raises(ValidationError) as where_value:
        await client.query(
            select + "AND v/commit_audit/time_committed/value > $watermark", parameters
        )
    assert where_value.value.status == 400
    assert where_value.value.server_message == (
        "Not implemented: WHERE: VERSION path v/commit_audit/time_committed/value is not supported"
    )
    with pytest.raises(ValidationError) as order_value:
        await client.query(
            "SELECT v/uid/value, v/commit_audit/time_committed/value "
            "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c "
            "WHERE e/ehr_id/value = $ehr_id ORDER BY v/commit_audit/time_committed/value",
            {"ehr_id": str(ehr.ehr_id)},
        )
    assert "ORDER_BY: VERSION path" in order_value.value.server_message

    # History is not reachable from AQL at all.
    with pytest.raises(ValidationError) as all_versions:
        await client.query(
            "SELECT v/uid/value FROM EHR e CONTAINS VERSION v[ALL_VERSIONS] "
            "CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id",
            {"ehr_id": str(ehr.ehr_id)},
        )
    assert "LATEST_VERSION" in all_versions.value.server_message


async def test_a_version_can_be_read_with_its_commit_audit(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    text = _marker("versioned")
    created = await client.create_composition(ehr.ehr_id, await _canonical(client, text))
    await client.delete_composition(ehr.ehr_id, created.uid)
    history = await client.get_revision_history(ehr.ehr_id, created.versioned_object_id)

    first = await client.get_version(ehr.ehr_id, created.uid)
    assert first.uid == created.uid
    assert first.preceding_version_uid is None
    assert (first.change_type, first.change_type_code) == ("creation", CREATION)
    assert first.time_committed == history[0].time_committed
    assert first.system_id == SYSTEM_ID
    assert isinstance(first.contribution_id, uuid.UUID)
    assert first.lifecycle_state == "complete"
    assert first.data is not None
    assert _text_of(first.data) == text

    # The deletion is a version too: it has an audit and a predecessor, and no data.
    deletion_uid = f"{created.versioned_object_id}::{SYSTEM_ID}::2"
    deletion = await client.get_version(ehr.ehr_id, deletion_uid)
    assert deletion.uid == deletion_uid
    assert deletion.preceding_version_uid == created.uid
    assert (deletion.change_type, deletion.change_type_code) == ("deleted", DELETED)
    assert deletion.time_committed == history[1].time_committed
    assert deletion.contribution_id != first.contribution_id
    assert deletion.data is None

    with pytest.raises(NotFoundError) as missing:
        await client.get_version(ehr.ehr_id, f"{created.versioned_object_id}::{SYSTEM_ID}::9")
    assert missing.value.status == 404


async def test_change_detection_facts(client: OpenEhrClient, ehr: Ehr, template_id: str) -> None:
    """What the change detector (ADR-0008) relies on, on EHRbase 2.40.0.

    (i) commit time can be filtered and ordered on, as ``time_committed``, not
    as ``time_committed/value`` (also in
    test_aql_can_filter_on_commit_time_but_not_on_its_value_path);
    (ii) the versions of one contribution share one commit time;
    (iii) keyset paging on (commit time, version UID) returns every row once,
    ties included.
    """
    single = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("s")))
    contribution = await client.create_contribution(
        ehr.ehr_id, _contribution([await _canonical(client, _marker("c")) for _ in range(5)])
    )
    later = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("l")))
    assert len(contribution.version_uids) == 5
    expected = {single.uid, later.uid, *contribution.version_uids}
    assert len(expected) == 7

    select = (
        "SELECT v/uid/value AS uid, v/commit_audit/time_committed AS committed, "
        "v/contribution/id/value AS contribution "
        "FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id "
    )
    order = "ORDER BY v/commit_audit/time_committed ASC, v/uid/value ASC"

    # (ii) one contribution, one commit time, to the microsecond.
    everything = (await client.query(select + order, {"ehr_id": str(ehr.ehr_id)})).records()
    in_contribution = [
        record for record in everything if record["contribution"] == str(contribution.uid)
    ]
    assert {record["uid"] for record in in_contribution} == set(contribution.version_uids)
    assert len({record["committed"]["value"] for record in in_contribution}) == 1

    # The order is (commit time, version UID), compared as instants, not as text.
    keys = [(datetime.fromisoformat(r["committed"]["value"]), r["uid"]) for r in everything]
    assert keys == sorted(keys)
    ordered = [uid for _, uid in keys]
    assert (ordered[0], ordered[-1]) == (single.uid, later.uid)

    # (iii) keyset paging with a page size that cuts through the tie.
    keyset = (
        select + "AND (v/commit_audit/time_committed > $after_time "
        "OR (v/commit_audit/time_committed = $after_time AND v/uid/value > $after_uid)) " + order
    )
    after_time = datetime(2000, 1, 1, tzinfo=UTC)
    after_uid = f"00000000-0000-0000-0000-000000000000::{SYSTEM_ID}::1"
    seen: list[str] = []
    for _ in range(10):
        page = await client.query(
            keyset,
            {
                "ehr_id": str(ehr.ehr_id),
                "after_time": after_time.isoformat(timespec="microseconds"),
                "after_uid": after_uid,
            },
            fetch=2,
        )
        if not page.rows:
            break
        seen.extend(record["uid"] for record in page.records())
        last = page.records()[-1]
        after_time = datetime.fromisoformat(last["committed"]["value"])
        after_uid = last["uid"]
    assert seen == ordered
    assert len(seen) == len(set(seen)) == 7


async def test_a_contribution_is_refused_as_a_whole(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    valid = await _canonical(client, _marker("ok"))
    invalid = copy.deepcopy(valid)
    invalid["category"]["defining_code"]["code_string"] = "431"

    with pytest.raises(ValidationError) as refused:
        await client.create_contribution(ehr.ehr_id, _contribution([valid, invalid]))
    # 400 here, where the composition endpoint answers 422 for the same content.
    assert refused.value.status == 400

    stored = await client.query(
        "SELECT c/uid/value FROM EHR e CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id",
        {"ehr_id": str(ehr.ehr_id)},
    )
    assert stored.rows == ()


# --- criterion 1: RM links (findings the flattener and link builder depend on)


async def test_rm_links_on_an_entry_survive_a_canonical_round_trip(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    target = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("t")))
    entry_link = {
        "_type": "LINK",
        "meaning": {"_type": "DV_TEXT", "value": "synthetic test link"},
        "type": {"_type": "DV_TEXT", "value": "issue"},
        "target": {"_type": "DV_EHR_URI", "value": f"ehr://{ehr.ehr_id}/{target.uid}"},
    }
    composition_link = copy.deepcopy(entry_link)
    composition_link["meaning"]["value"] = "synthetic composition link"
    composition = await _canonical(client, _marker("source"))
    composition["content"][0]["links"] = [entry_link]
    composition["links"] = [composition_link]

    created = await client.create_composition(ehr.ehr_id, composition)
    stored = (await client.get_composition(ehr.ehr_id, created.uid)).body
    assert stored is not None

    # EHRbase returns the links unchanged, except that it drops "_type": "LINK".
    without_type = {key: value for key, value in entry_link.items() if key != "_type"}
    assert stored["content"][0]["links"] == [without_type]
    assert stored["links"][0]["meaning"]["value"] == "synthetic composition link"

    # They survive an update that sends the stored representation back.
    updated = await client.update_composition(ehr.ehr_id, created.uid, stored, return_body=True)
    assert updated.body is not None
    assert updated.body["content"][0]["links"] == [without_type]

    # Finding, not a contract we build on: AQL can select links on 2.40.0. A
    # link comes back as one object per row, and an entry without links as null.
    selected = await client.query(
        "SELECT c/uid/value, o/links, o/links/target/value "
        "FROM EHR e CONTAINS COMPOSITION c CONTAINS OBSERVATION o "
        "WHERE e/ehr_id/value = $ehr_id ORDER BY c/uid/value",
        {"ehr_id": str(ehr.ehr_id)},
    )
    by_uid = {row[0]: row[1:] for row in selected.rows}
    assert by_uid[updated.uid] == (without_type, entry_link["target"]["value"])
    assert by_uid[target.uid] == (None, None)


async def test_aql_returns_one_row_for_each_link_of_an_entry(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    """Finding (iv): selecting ``links`` multiplies rows; nothing is built on it."""
    target = await client.create_composition(ehr.ehr_id, await _canonical(client, _marker("t")))

    def link(meaning: str) -> dict[str, Any]:
        return {
            "_type": "LINK",
            "meaning": {"_type": "DV_TEXT", "value": meaning},
            "type": {"_type": "DV_TEXT", "value": "issue"},
            "target": {"_type": "DV_EHR_URI", "value": f"ehr://{ehr.ehr_id}/{target.uid}"},
        }

    composition = await _canonical(client, _marker("two-links"))
    composition["content"][0]["links"] = [link("synthetic first"), link("synthetic second")]
    created = await client.create_composition(ehr.ehr_id, composition, return_body=True)
    assert created.body is not None
    assert len(created.body["content"][0]["links"]) == 2

    selected = await client.query(
        "SELECT o/links/meaning/value FROM EHR e CONTAINS COMPOSITION c "
        "CONTAINS OBSERVATION o WHERE e/ehr_id/value = $ehr_id AND c/uid/value = $uid",
        {"ehr_id": str(ehr.ehr_id), "uid": created.uid},
    )
    # One entry, two links: two rows, one link each.
    assert sorted(row[0] for row in selected.rows) == ["synthetic first", "synthetic second"]


# --- criterion 1: directory ---------------------------------------------------


def _folder(name: str, *, items: list[uuid.UUID] | None = None, **extra: Any) -> dict[str, Any]:
    folder: dict[str, Any] = {
        "_type": "FOLDER",
        "archetype_node_id": "openEHR-EHR-FOLDER.generic.v1",
        "name": {"_type": "DV_TEXT", "value": name},
        **extra,
    }
    if items:
        folder["items"] = [
            {
                "_type": "OBJECT_REF",
                "namespace": "local",
                "type": "VERSIONED_COMPOSITION",
                "id": {"_type": "HIER_OBJECT_ID", "value": str(item)},
            }
            for item in items
        ]
    return folder


async def test_create_read_and_update_the_directory(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    composition = await client.create_composition(
        ehr.ehr_id, await _canonical(client, _marker("filed"))
    )

    with pytest.raises(NotFoundError) as empty:
        await client.get_directory(ehr.ehr_id)
    assert empty.value.status == 404
    assert "does not exist" in empty.value.server_message

    root = _folder("root", folders=[_folder("episodes", items=[composition.versioned_object_id])])
    created = await client.create_directory(ehr.ehr_id, root)
    assert created.ehr_id == ehr.ehr_id
    assert created.uid.endswith(f"::{SYSTEM_ID}::1")
    assert created.body is None

    read = await client.get_directory(ehr.ehr_id)
    assert read.uid == created.uid
    assert read.body is not None
    assert read.body["name"]["value"] == "root"
    (episodes,) = read.body["folders"]
    assert episodes["name"]["value"] == "episodes"
    assert [item["id"]["value"] for item in episodes["items"]] == [
        str(composition.versioned_object_id)
    ]

    sub_folder = await client.get_directory(ehr.ehr_id, path="episodes")
    assert sub_folder.body is not None
    assert sub_folder.body["name"]["value"] == "episodes"

    root["folders"].append(_folder("family"))
    updated = await client.update_directory(ehr.ehr_id, created.uid, root, return_body=True)
    assert updated.uid == created.uid.removesuffix("::1") + "::2"
    assert updated.body is not None
    assert [folder["name"]["value"] for folder in updated.body["folders"]] == [
        "episodes",
        "family",
    ]
    assert (await client.get_directory(ehr.ehr_id)).uid == updated.uid

    with pytest.raises(PreconditionFailedError) as stale:
        await client.update_directory(ehr.ehr_id, created.uid, root)
    assert stale.value.status == 412

    with pytest.raises(ConflictError) as second_directory:
        await client.create_directory(ehr.ehr_id, root)
    assert second_directory.value.status == 409
    assert not isinstance(second_directory.value, PreconditionFailedError)
    assert "already contains a directory" in second_directory.value.server_message

    with pytest.raises(NotFoundError):
        await client.get_directory(ehr.ehr_id, path="no-such-folder")


# --- criterion 3: composition tags --------------------------------------------


async def test_write_read_and_delete_composition_tags(
    client: OpenEhrClient, ehr: Ehr, template_id: str
) -> None:
    composition = await client.create_composition(
        ehr.ehr_id, await _canonical(client, _marker("tagged"))
    )
    assert await client.get_composition_tags(ehr.ehr_id, composition.uid) == ()

    written = await client.put_composition_tags(
        ehr.ehr_id,
        composition.uid,
        [
            ItemTag(key="strata-test-tier", value="1"),
            ItemTag(
                key="strata-test-note", value="synthetic", target_path=f"/content[{OBSERVATION}]"
            ),
        ],
    )
    assert [(tag.key, tag.value, tag.target_path) for tag in written] == [
        ("strata-test-tier", "1", None),
        ("strata-test-note", "synthetic", f"/content[{OBSERVATION}]"),
    ]
    assert all(isinstance(tag.id, uuid.UUID) for tag in written)
    # A tag belongs to the versioned composition and to the EHR.
    assert {tag.target for tag in written} == {composition.versioned_object_id}
    assert {tag.owner_id for tag in written} == {ehr.ehr_id}
    assert {tag.target_type for tag in written} == {"COMPOSITION"}

    read = await client.get_composition_tags(ehr.ehr_id, composition.uid)
    assert sorted(read, key=lambda tag: tag.key) == sorted(written, key=lambda tag: tag.key)

    by_key = await client.get_composition_tags(
        ehr.ehr_id, composition.uid, keys=["strata-test-tier"]
    )
    assert by_key == (written[0],)
    assert written[1].id is not None
    by_id = await client.get_composition_tags(ehr.ehr_id, composition.uid, ids=[written[1].id])
    assert by_id == (written[1],)

    # Sending a tag back with its ID changes it in place.
    (changed,) = await client.put_composition_tags(
        ehr.ehr_id, composition.uid, [written[0].model_copy(update={"value": "0"})]
    )
    assert (changed.id, changed.value) == (written[0].id, "0")
    assert len(await client.get_composition_tags(ehr.ehr_id, composition.uid)) == 2

    assert written[0].id is not None
    await client.delete_composition_tags(ehr.ehr_id, composition.uid, [written[0].id])
    assert await client.get_composition_tags(ehr.ehr_id, composition.uid) == (written[1],)

    with pytest.raises(ValidationError) as invalid_key:
        await client.put_composition_tags(
            ehr.ehr_id, composition.uid, [ItemTag(key="not a valid key", value="x")]
        )
    assert invalid_key.value.status == 422
    assert "invalid characters" in invalid_key.value.server_message

    with pytest.raises(NotFoundError):
        await client.get_composition_tags(uuid.uuid4(), composition.uid)


async def test_tag_methods_raise_a_clear_error_when_the_flag_is_off(
    client: OpenEhrClient, ehrbase_url: str, ehr: Ehr, template_id: str
) -> None:
    composition = await client.create_composition(
        ehr.ehr_id, await _canonical(client, _marker("untagged"))
    )

    # item_tags_enabled is off unless asked for.
    async with OpenEhrClient(ehrbase_url) as without_tags:
        with pytest.raises(ItemTagsDisabledError) as on_write:
            await without_tags.put_composition_tags(
                ehr.ehr_id, composition.uid, [ItemTag(key="strata-test", value="x")]
            )
        with pytest.raises(ItemTagsDisabledError) as on_read:
            await without_tags.get_composition_tags(ehr.ehr_id, composition.uid)
        with pytest.raises(ItemTagsDisabledError) as on_delete:
            await without_tags.delete_composition_tags(ehr.ehr_id, composition.uid, [uuid.uuid4()])
        # Everything else works without the flag.
        assert (await without_tags.get_composition(ehr.ehr_id, composition.uid)).uid == (
            composition.uid
        )

    for raised in (on_write, on_read, on_delete):
        assert isinstance(raised.value, UnsupportedError)
        assert raised.value.status is None
        assert "openehr.item_tags_enabled" in str(raised.value)
    # The write was refused before any request: the server holds no tag.
    assert await client.get_composition_tags(ehr.ehr_id, composition.uid) == ()


# --- logging ------------------------------------------------------------------


async def test_requests_are_logged_without_payloads_or_identifiers(
    client: OpenEhrClient, ehr: Ehr, template_id: str, caplog: pytest.LogCaptureFixture
) -> None:
    text = _marker("must-not-be-logged")
    with caplog.at_level(logging.DEBUG, logger="ehr_strata.openehr"):
        created = await client.create_composition(
            ehr.ehr_id, await _canonical(client, text), return_body=True
        )
        await client.get_composition(ehr.ehr_id, created.uid)
        await client.query(
            "SELECT c/uid/value FROM EHR e CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id",
            {"ehr_id": str(ehr.ehr_id)},
        )
        with pytest.raises(ValidationError):
            await client.create_composition(ehr.ehr_id, {"_type": "COMPOSITION", "note": text})

    records = [record for record in caplog.records if record.name.startswith("ehr_strata.openehr")]
    messages = [record.getMessage() for record in records]
    assert any(
        message.startswith("POST /rest/openehr/v1/ehr/{ehr_id}/composition -> 201 in ")
        for message in messages
    ), messages
    assert any(
        message.startswith("GET /rest/openehr/v1/ehr/{ehr_id}/composition/{uid} -> 200 in ")
        for message in messages
    ), messages
    assert any(
        message.startswith("POST /rest/openehr/v1/query/aql -> 200 in ") for message in messages
    ), messages
    assert any(
        message.startswith("POST /rest/openehr/v1/ehr/{ehr_id}/composition -> 400 in ")
        for message in messages
    ), messages

    # Method, path template, status and duration only: no body, no AQL text, no
    # server message, no EHR or composition identifier.
    everything = "\n".join(
        [*messages, *(repr(record.args) for record in records), *(str(vars(r)) for r in records)]
    )
    assert text not in everything
    assert "SYNTHETIC" not in everything
    assert "SELECT" not in everything
    assert "mandatory attribute" not in everything
    assert str(ehr.ehr_id) not in everything
    assert str(created.versioned_object_id) not in everything
