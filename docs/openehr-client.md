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
and not closed. `timeout=` (seconds, default 30) is sent with every request,
so it also holds for a passed-in client that has no timeout of its own.
`auth_headers=` is a function, plain or async, that returns the authentication
headers for each request.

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
| `get_version` | `GET /ehr/{ehr_id}/versioned_composition/{id}/version/{version UID}` | 200 |
| `create_contribution` | `POST /ehr/{ehr_id}/contribution` with `Prefer: return=representation` | 201 |
| `query`, `query_pages`, `query_all` | `POST /query/aql` with `q`, `query_parameters`, `offset`, `fetch` | 200 |
| `create_directory` | `POST /ehr/{ehr_id}/directory` | 204 or 201 |
| `update_directory` | `PUT /ehr/{ehr_id}/directory` with `If-Match` | 204 or 200 |
| `get_directory` | `GET /ehr/{ehr_id}/directory[?path=&version_at_time=]` | 200 |
| `get_composition_tags`, `put_composition_tags`, `delete_composition_tags` | `GET`, `PUT`, `DELETE /rest/experimental/tags/ehr/{ehr_id}/composition/{versioned_object_id}/item_tag` | 200, 200, 204 |

Compositions are read and written as canonical JSON (`application/json`) or in
the FLAT format (`application/openehr.wt.flat.schema+json`), chosen with
`format=CompositionFormat.CANONICAL` or `.FLAT`. A FLAT write needs
`template_id`, sent as the `templateId` query parameter.

`get_version` returns one ORIGINAL_VERSION as a typed `Version`: its commit
audit (time, change type, committer), the contribution it belongs to, the
preceding version UID and the composition as `data`. It also answers for the
version that is a deletion, which `get_composition` cannot show.
`create_contribution` commits several versions in one request. It is not in
the endpoint table of SPEC section 7 and nothing in the product uses it yet;
it exists because the change-detection tests need a commit with several
compositions. Whether the loader should use it is a decision for its issue.

Results are frozen pydantic models. Frozen is shallow: `body` and `data` are
the dictionaries the answer was parsed into and can be changed, and a result
that holds one is not hashable.

## Errors

Every error is an `OpenEhrError`. Its text (`str()`, `repr()`, and so a
traceback) is the method, the path template, the status and a fixed phrase
for the status, and nothing else:

```
GET /rest/openehr/v1/ehr/{ehr_id}/composition/{uid} -> 404 Not Found
```

The text can be logged. The attributes carry the rest: `status`, `method`,
`path_template`, `url` (without query string and credentials),
`server_error` and `server_message` (the `error` and `message` fields of
EHRbase's answer, read from JSON or XML). **`url`, `server_error` and
`server_message` must never be logged.** The URL holds the EHR ID and the
composition UID, and EHRbase's message quotes identifiers and values from
the rejected request, so both can hold patient-related values. They are for
the caller to act on. Errors are not chained to the exception of the HTTP
library or of the parser, whose texts hold the URL or parts of the answer,
and a `ValueError` for a bad argument does not repeat the argument.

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

What a service that uses this client has to do:

- Set the logger `httpx2` to `WARNING`. At `INFO` it writes the full URL of
  every request, with EHR IDs and the `subject_id` query parameter.
- Keep the loggers under `httpcore2` above `DEBUG`. At `DEBUG` they write the
  response headers; `ETag` and `Location` hold version UIDs and EHR IDs.
- Log an error as `str(exc)` or with its traceback, which hold what is
  described under Errors, and never its `url`, `server_error` or
  `server_message`.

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
- `GET /definition/template/adl1.4/{id}` returns the web template for
  `Accept: application/openehr.wt+json` and also for
  `Accept: application/json`; the OPT comes with `Accept: application/xml`.
  The client asks for the web template with the specific media type.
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
  template constrains its one element to `DV_TEXT`. What EHRbase did with
  other values there, with the default configuration of the image
  (`ehrbase.validation.*` all `true`, external terminology validation off):

  | Value put where the template wants a `DV_TEXT` | Answer |
  |---|---|
  | `DV_QUANTITY` with units, `DV_COUNT`, `DV_BOOLEAN`, `DV_DATE_TIME`, `DV_DATE`, `DV_TIME`, `DV_DURATION`, `DV_IDENTIFIER`, `DV_URI`, `DV_EHR_URI`, `DV_ORDINAL`, `DV_SCALE`, `DV_PARSABLE`, `DV_PARAGRAPH`, `DV_INTERVAL`, `DV_PROPORTION` (type 0), `DV_MULTIMEDIA` with a URI | stored (201 or 204), read back as sent |
  | `DV_CODED_TEXT` with an unknown terminology or an unknown code | stored |
  | `DV_QUANTITY` without units, `DV_ORDINAL` without symbol, `DV_CODED_TEXT` without code, `DV_PROPORTION` that breaks its own type, `DV_INTERVAL` with lower above upper, `DV_TEXT` with value `null` | 422 |
  | unknown `_type`, a value that is not a data value (`CLUSTER`, a string, a list), a number or date that cannot be parsed | 400 |
  | `DV_TEXT` whose value has a NUL character | **500** |

  So EHRbase rejects a value that is invalid as an RM object in itself and
  does not compare its type with the template. Committing to EHRbase is not a
  complete check of builder output (ADR-0004). The first, third and last row
  are pinned by `test_what_ehrbase_validation_lets_through` for one or more
  of their values; the rest was probed once on 2026-12-13 and is indicative.
  All of it is for this one template. No wrong data value type was answered
  with 500 here; templates edited by hand to carry other constraints were
  not tried in this issue.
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
  `SELECT` list. The query of ADR-0008:

  ```
  SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid,
         v/commit_audit/time_committed AS committed,
         v/commit_audit/change_type/defining_code/code_string AS change_type
  FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c
  WHERE v/commit_audit/time_committed >= $from
  ORDER BY v/commit_audit/time_committed ASC, v/uid/value ASC
  ```

  `>`, `>=` and `=` compare at microsecond resolution; a parameter with
  microseconds and a numeric UTC offset is understood.
- **`time_committed` is the time the request started, not the time of the
  commit.** EHRbase reads the clock once per HTTP request. A contribution of
  400 compositions got a commit time 0.65 s earlier than a single composition
  that was committed and read while the contribution was still running; a
  reader with a strict `>` on the commit time of that single composition then
  got none of the 400. A change reader therefore re-reads an overlap that is
  longer than the longest write (ADR-0008).
- **Ties.** All versions stored by one contribution have the same
  `time_committed`, to the microsecond. An order by commit time alone is not
  total; `v/uid/value` is the tie-breaker.
- **Keyset paging works.** `… AND (v/commit_audit/time_committed > $t OR
  (v/commit_audit/time_committed = $t AND v/uid/value > $uid))` with the
  `ORDER BY` above and `fetch` returned every row exactly once, with a page
  size that cut through a tie.
- The `value` of a returned `time_committed` has a fraction of varying length
  (trailing zeros are dropped) and ends in `Z`. Parse it; the strings do not
  sort.
- Paging: `offset` needs `fetch` (422 otherwise), and `fetch` on a query with
  its own `LIMIT` is 422. A column without `AS` is named `#<position>`.
- A query that uses `$name` without passing the parameter is 400 with the
  message "Not implemented: Only primitive operands are supported".
- **Rows of repeated siblings come back in heap order, not document
  order.** The SQL EHRbase generates has no `ORDER BY`; repeated siblings tie
  on the index it reads (`comp_data_path_idx (vo_id, parent_num,
  entity_concept)`), so their rows come back in `ctid` order. A composition
  whose rows were partly written into space freed by earlier deletes or
  updates (once VACUUM has recorded it) returns them out of document order,
  in the same wrong order on every query. Canonical JSON from `GET`, and
  `SELECT c`, is in document order. Measured: in the review of #23, 1 of 100
  and 1 of 300 fresh compositions with eight same-named siblings after
  mixed-size creates, deletes and a VACUUM, and 2 of 4,979 compositions in
  the database; for issue 95, 4 of 100 twice after 200 mixed-size creates and
  100 deletes with autovacuum only, and 0, 0 and 1 of 150 in runs that waited
  for autovacuum first. Do not pick an AQL row by position; resolve the
  flattener's `#<n>` in canonical JSON (`resolve_entry`, ADR-0021 amendment).
- **`ORDER BY` does not restore document order.** No RM attribute holds a
  sibling's position, and ordering by name, time or `uid` keeps the heap
  order of the ties. `ORDER BY o` on a `CONTAINS` variable is 400.
  `ORDER BY c/content[<archetype ID>,'<name>']` is accepted and sorts by
  EHRbase's internal node index as a string (`c0.`, `c1.`, `c10.`, `c11.`,
  `c2.`, ...): document order for at most ten entries in `content`, not
  beyond (pinned by `test_flatten_roundtrip.py`).
- **Whole compositions and entry archetypes (issue 36, checked 2026-12-13).**
  `SELECT e/ehr_id/value AS ehr_id, c/uid/value AS uid,
  v/commit_audit/time_committed AS committed, c AS composition FROM EHR e
  CONTAINS VERSION v CONTAINS COMPOSITION c WHERE e/ehr_id/value = $ehr_id
  ORDER BY v/commit_audit/time_committed ASC, c/uid/value ASC` works with
  `offset` and `fetch`; `ehr_id` is the EHR ID as a lower-case string, the
  same in every row, also with `SELECT DISTINCT` and with paging (rows of
  `fetch` 2 put together equal the unpaged result); the `c` of each row is
  the same canonical JSON as `GET` of that version (document order
  included). `CONTAINS ENTRY en` (the abstract class) matches entries of
  any entry class, and `WHERE en/archetype_node_id = $archetype_id` takes
  the archetype ID as a parameter. Without `DISTINCT` such a query gives a
  row per matching entry, the composition repeated; `SELECT DISTINCT`, with
  `c` in the list, the `ORDER BY` above and `fetch` of 1, gives each
  composition once. Query text over several lines is accepted. Pinned by
  `tests/integration/test_flat_aql.py`. `WHERE … EXISTS` is 400 "Not
  implemented: WHERE: EXISTS operator is not supported" (probed once).
  An entry inside a SECTION was not tried: the repository has no template
  with sections that accepts content.
- **Which `archetype_node_id` values AQL takes (issue 36, checked
  2026-12-13).** EHRbase checks a value compared with `…/archetype_node_id`
  (here the `$archetype_id` parameter) before it runs the query, and
  answers 400 for one it does not take, whether or not any EHR exists. It
  takes a value that starts with `at` or `id`, whatever follows (`at`,
  `at0001x`, `at é`, `idx`, `id-`). It takes `openEHR-EHR-<type>.<rest>`
  when `<type>`, up to the first dot, is an RM type it knows, whatever
  `<rest>` is (spaces, quotes, `é`, a trailing space, tab or newline, an
  empty concept, `.v1.0.0`, `.vx`). Every other value is 400: "Invalid
  archetype_node_id" for any other start (`foo`, `a b`, `xé`, `AT0001`,
  `ID1`, a leading space, `OBSERVATION.minimal.v1`, `x' OR '1'='1`,
  `openehr-EHR-…`, `openEHR-DEMOGRAPHIC-PERSON.x.v1`,
  `openEHR-EHR.minimal.v1`); "Archetype id is not valid" for
  `openEHR-EHR-OBSERVATION` with no dot; "Archetype id for
  unsupported/unknown RM type" for a type it does not know (`FOO`,
  `observation`, `OBSERVATIONx`, `OBSERVATION-x`, and the abstract or
  demographic classes `ENTRY`, `CARE_ENTRY`, `EVENT`, `PERSON`, `PARTY`,
  `ITEM_STRUCTURE`, `VERSION`, ...). The types it knows were found by
  sending every class of the openEHR RM: the list is
  `ehr_strata.retrieval.aql_library.RM_TYPES`, the accepted and refused
  values `tests/support/archetype_values.py`, both checked against EHRbase
  by `tests/integration/test_flat_aql.py`. The empty string is also 400.
- RM `links`: `SELECT o/links` and `o/links/target/value` work for an ENTRY
  and for the composition. Each link is a row of its own: an entry with two
  links gives two rows, an entry without links one row with `null`. This is
  an observation; the flattener reads links from canonical JSON (ADR-0002)
  and nothing is built on the AQL form.
- **`CONTAINS FOLDER` is refused**: `SELECT f/uid/value FROM EHR e CONTAINS
  FOLDER f` is 400 "Not implemented: CONTAINS FOLDER is an experimental
  feature and currently disabled" (`ValidationError`, the text in
  `server_message`). So no AQL query sees the directory or its versions, and
  a change of the directory alone makes no composition change; the link
  builder's `same_folder` edges are repaired only by an index rebuild
  (ADR-0020 amendment for #31). Pinned by
  `test_ehrbase_refuses_contains_folder_in_aql` in
  `tests/integration/test_link_builder.py`.

**Versions and contributions**
- `GET …/versioned_composition/{id}/version/{version UID}` returns an
  `ORIGINAL_VERSION` with `uid`, `contribution`, `commit_audit`,
  `lifecycle_state` and `data`. For a deletion it has
  `preceding_version_uid` and change type 523 and no `data`. An unknown
  version is 404.
- `POST /ehr/{ehr_id}/contribution` needs `system_id` and `committer` in the
  `audit` and in every `commit_audit` (400 without). The contribution ID is
  in the answer body with `Prefer: return=representation`. A contribution
  with one composition that breaks its template is refused as a whole and
  stores nothing. The answer is 400, where the composition endpoint answers
  422 for the same content.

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
