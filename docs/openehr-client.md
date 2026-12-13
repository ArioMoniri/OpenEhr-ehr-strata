# The openEHR client (`ehr_strata.openehr`)

A thin, typed, async client for the openEHR REST endpoints listed in
`docs/SPEC.md` section 7. It builds requests, checks answers and maps failures
to typed errors. It holds no clinical logic and does not interpret composition
content: compositions, folders and web templates stay the JSON documents
EHRbase returned.

```python
from ehr_strata.openehr import CompositionFormat, OpenEhrClient, PreconditionFailedError

async with OpenEhrClient("http://127.0.0.1:8080/ehrbase") as client:
    ehr = await client.create_ehr()
    stored = await client.create_composition(ehr.ehr_id, composition)
    try:
        stored = await client.update_composition(ehr.ehr_id, stored.uid, changed)
    except PreconditionFailedError:
        ...  # someone else wrote a newer version
    rows = await client.query_all(
        "SELECT c/uid/value AS uid FROM EHR e CONTAINS COMPOSITION c "
        "WHERE e/ehr_id/value = $ehr_id ORDER BY c/uid/value",
        {"ehr_id": str(ehr.ehr_id)},
    )
```

`base_url` is EHRbase's root including its context path (`/ehrbase`). An
`httpx2.AsyncClient` can be passed in (`http=`); it is then used as configured
and not closed. `auth_headers=` is a function, plain or async, that returns the
authentication headers for each request.

## Methods and endpoints

Paths are relative to `<base_url>/rest/openehr/v1` unless they start with
`/rest`. Every row was exercised against EHRbase 2.40.0 by
`tests/integration/test_openehr_client.py`.

| Method | Request | Success |
|---|---|---|
| `status` | `GET /rest/status` (`Accept: application/json`) | 200 |
| `create_ehr` | `POST /ehr`, or `PUT /ehr/{ehr_id}` with a given ID; optional EHR_STATUS body | 201 |
| `get_ehr` | `GET /ehr/{ehr_id}` | 200 |
| `get_ehr_by_subject` | `GET /ehr?subject_id=&subject_namespace=` | 200 |
| `upload_template` | `POST /definition/template/adl1.4` (`application/xml`) | 201, template ID in `ETag` |
| `list_templates` | `GET /definition/template/adl1.4` | 200 |
| `get_template_opt` | `GET /definition/template/adl1.4/{id}` (`Accept: application/xml`) | 200 |
| `get_web_template` | same path, `Accept: application/openehr.wt+json` | 200 |
| `get_template_example` | `GET /definition/template/adl1.4/{id}/example` | 200 |
| `create_composition` | `POST /ehr/{ehr_id}/composition` | 204, or 201 with `Prefer: return=representation`; version UID in `ETag` |
| `update_composition` | `PUT /ehr/{ehr_id}/composition/{versioned_object_id}` with `If-Match: "<preceding version UID>"` | 204 or 200 |
| `get_composition` | `GET /ehr/{ehr_id}/composition/{version UID or versioned object ID}[?version_at_time=]` | 200 |
| `delete_composition` | `DELETE /ehr/{ehr_id}/composition/{preceding version UID}` | 204 |
| `get_revision_history` | `GET /ehr/{ehr_id}/versioned_composition/{id}/revision_history` | 200 |
| `query`, `query_pages`, `query_all` | `POST /query/aql` with `q`, `query_parameters`, `offset`, `fetch` | 200 |
| `create_directory` | `POST /ehr/{ehr_id}/directory` | 204 or 201 |
| `update_directory` | `PUT /ehr/{ehr_id}/directory` with `If-Match` | 204 or 200 |
| `get_directory` | `GET /ehr/{ehr_id}/directory[?path=&version_at_time=]` | 200 |
| `get_composition_tags`, `put_composition_tags`, `delete_composition_tags` | `GET`, `PUT`, `DELETE /rest/experimental/tags/ehr/{ehr_id}/composition/{versioned_object_id}/item_tag` | 200, 200, 204 |

Compositions are read and written as canonical JSON (`application/json`) or in
the FLAT format (`application/openehr.wt.flat.schema+json`), chosen with
`format=CompositionFormat.CANONICAL` or `.FLAT`. A FLAT write needs
`template_id`, sent as the `templateId` query parameter.

## Errors

Every error is an `OpenEhrError` with `status`, `method`, `url` (without query
string and credentials), `server_error` and `server_message` (the `error` and
`message` fields of EHRbase's answer, read from JSON or XML).

| Exception | When |
|---|---|
| `ValidationError` | 400 (unreadable content, AQL that cannot be parsed or is not implemented) and 422 (template constraints, unknown template, invalid tag) |
| `AuthError` | 401, 403 |
| `NotFoundError` | 404 |
| `CompositionDeletedError` (a `NotFoundError`) | the requested composition version is a deletion; EHRbase answers 204 |
| `ConflictError` | 409: duplicate EHR ID or subject, existing template or directory, delete from a stale version |
| `PreconditionFailedError` (a `ConflictError`) | 412: update with a stale `If-Match` |
| `UnsupportedError` | 405, 406, 415, 501 |
| `ItemTagsDisabledError` (an `UnsupportedError`) | item tags used while switched off |
| `ServerError` | other 5xx |
| `TransportError` | no answer: connection refused, timeout |
| `ProtocolError` | a success answer that lacks what the API promises (no `ETag`, not JSON) |

## Retries

Requests that only read (every `GET` and the AQL `POST`) are repeated up to
`max_retries` times (default 2) after a transport failure or a 502, 503 or
504, waiting `retry_backoff` seconds, doubled each time. Requests that write
are never repeated.

## Logging

Logger `ehr_strata.openehr`, one record per HTTP attempt:
`POST /rest/openehr/v1/ehr/{ehr_id}/composition -> 201 in 41.3 ms`. That is the
method, the path template, the status and the duration; `DEBUG` below 500,
`WARNING` for 5xx and transport failures. Request and response bodies are
patient data and are never logged, and neither are query strings, identifiers,
headers or server messages.

The HTTP library logs by itself: logger `httpx2` writes the full URL of every
request at `INFO`, which includes EHR IDs and the `subject_id` query parameter.
A service that uses this client should keep that logger at `WARNING`.

## Item tags

ITEM_TAG is experimental in EHRbase and off by default there. The client has
its own switch, `OpenEhrClient(item_tags_enabled=True)`, which the setting
`openehr.item_tags_enabled` will drive. With the switch off the three tag
methods raise `ItemTagsDisabledError` and send nothing. With the switch on and
a server without the endpoints (`ehrbase.rest.experimental.tags.enabled` not
set) they raise the same error with status 404. The Compose stack enables the
endpoints.

## What EHRbase 2.40.0 really does

Checked against the running server on 2026-12-13 and pinned by the integration
tests, so that an EHRbase upgrade that changes any of it fails the build.

**EHR**
- The EHR resource has `ehr_id.value` at the top level; `ehr_status` is an
  `OBJECT_REF` to the status version, not the status itself.
- `GET /ehr?subject_id=` needs `subject_namespace` as well; without it: 400.
- `Last-Modified` is a placeholder (`Fri, 02 Jan 1970 10:12:04 GMT`) on every
  resource. The client ignores it; commit times come from the revision history
  or AQL.

**Templates**
- A second upload of the same template ID is 409. Nothing in the openEHR API
  replaces or removes a template.
- The upload endpoint produces XML only (`Accept: application/json` is 406).
  Error bodies follow the `Accept` header: JSON, or XML
  (`<HashMap><error>..</error><message>..</message></HashMap>`).
- `GET /definition/template/adl2` is 501.

**Compositions**
- The version UID of a write is in the `ETag` header, quoted. `Location` on
  create holds the versioned object ID only.
- `PUT` takes the versioned object ID in the path; a version UID there is 404.
  `If-Match` is required (400 without) and accepted with or without quotes.
- Stale `If-Match` on update: 412. Stale preceding version on delete: 409.
  Delete by versioned object ID instead of version UID: 501.
- A deleted composition: `GET` by versioned object ID, or by the version UID
  of the deletion, is **204 No Content**, not 404. Versions before the
  deletion stay readable by their version UID. A second delete is 404; an
  update after deletion is 412.
- The deletion is a version of its own: after create, update, delete the
  revision history has versions 1 (creation, 249), 2 (modification, 251) and
  3 (deleted, 523), each with its `time_committed`. The `ETag` of the `DELETE`
  answer, however, repeats the preceding version UID, so `delete_composition`
  returns nothing.
- `version_at_time` before the first commit is 404; at or after the deletion
  it is 204.
- A UID inside a posted composition is accepted only as
  `<uuid>::<system id of this server>::1` (otherwise 422).
- Validation failures are 422 with the offending path in the message;
  unreadable content is 400.
- **Template validation does not catch a wrong data value type.** The test
  template constrains its one element to `DV_TEXT`; a composition carrying a
  `DV_QUANTITY`, `DV_COUNT` or `DV_BOOLEAN` there is stored (201) and read
  back as sent. Wrong codes, missing mandatory attributes, unknown nodes and
  broken invariants are rejected. Committing to EHRbase is therefore not a
  complete check of builder output (ADR-0004); seen with this template and
  the default configuration of the image, other settings not tried.
- FLAT: without `templateId` a FLAT `POST` is **500**, not a client error
  (the client refuses it before sending). For the test template, whose
  context has no archetyped `other_context`, FLAT output (the example endpoint
  and stored compositions) carries `…/start_time`, `…/setting|*`,
  `…/_end_time` and `…/_health_care_facility|name`, which the server rejects
  on input with 400 "Could not consume Parts". Those keys have to be left out,
  or the `ctx/` shortcuts used. Whether this also happens with templates that
  have an `other_context` is not verified.

**AQL**
- Only the latest version of each live composition is visible. A deleted
  composition disappears; `VERSION v[ALL_VERSIONS]` is 400.
- `FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c` can select
  `v/uid/value`, `v/commit_audit/time_committed` (a `DV_DATE_TIME` object),
  `v/commit_audit/time_committed/value`,
  `v/commit_audit/change_type/defining_code/code_string` and
  `v/contribution/id/value`.
- **`WHERE` and `ORDER BY` work on `v/commit_audit/time_committed` but not on
  `v/commit_audit/time_committed/value`** (400 "Not implemented: WHERE:
  VERSION path … is not supported"). `ORDER BY` also needs the path in the
  `SELECT` list. The query in ADR-0008 is written with `/value` and has to
  drop it:

  ```
  SELECT e/ehr_id/value, v/uid/value, v/commit_audit/time_committed,
         v/commit_audit/change_type/defining_code/code_string
  FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c
  WHERE v/commit_audit/time_committed > $watermark
  ORDER BY v/commit_audit/time_committed
  ```

  `>` and `>=` compare at microsecond resolution; a parameter with a numeric
  UTC offset is understood.
- Paging: `offset` needs `fetch` (422 otherwise), and `fetch` on a query with
  its own `LIMIT` is 422. A column without `AS` is named `#<position>`.
- A query that uses `$name` without passing the parameter is 400 with the
  message "Not implemented: Only primitive operands are supported".
- RM `links`: `SELECT o/links` and `o/links/target/value` work for an ENTRY
  and for the composition. One link comes back as one object per row, an
  entry without links as `null`. This is an observation; the flattener reads
  links from canonical JSON (ADR-0002) and nothing is built on the AQL form.

**RM links**
- `links` on an ENTRY and on the COMPOSITION survive create, read and update
  in canonical JSON. EHRbase drops `"_type": "LINK"` from each link on output.

**Directory**
- One directory per EHR: a second `POST` is 409. No directory yet: 404.
- `GET …/directory?path=` returns the sub-folder; its `ETag` is the folder's
  plain UID, not a version UID.

**Item tags**
- A tag belongs to the versioned composition, not to a version.
- A tag sent without its `id` is always created, even when the key exists;
  keys are not unique. A tag sent with its `id` is changed in place.
- The server does not check that the composition exists: tags can be written
  to and read from an unknown composition UID. An unknown EHR is 404.
- The endpoints exist only under `/rest/experimental/tags` (ADR-0002);
  `/rest/openehr/v1/ehr/{ehr_id}/composition/{uid}/item_tag` is 404.
