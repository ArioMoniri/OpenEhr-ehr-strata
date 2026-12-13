# ADR-0002: CDR is EHRbase 2.40.0 on PostgreSQL 16

## Decision
Pin `ehrbase/ehrbase:2.40.0` with PostgreSQL 16 as its database, initialised
with EHRbase's own `createdb.sql` (schema `ext`, extension `uuid-ossp`).

## Candidates
- **EHRbase 2.40.0** (chosen), released 2026-12-08, Apache-2.0.
- **EHRbase 2.35.1**, the version named in the project proforma
  (2026-08-20). Rejected: five releases behind. 2.40.0 fixes an AQL bug that
  omitted results when path nodes are skipped, which our ingestion queries
  would hit. 2.35.1 itself fixed folder item corruption introduced in 2.30.0.
- **Other open CDRs.** None with comparable openness and community use; the
  project brief names EHRbase.

## Evidence
- github.com/ehrbase/ehrbase `CHANGELOG.md`, `UPDATING.md`, tag v2.40.0
  (2026-12-08). Changes since 2.35.1: Spring Boot 4 (2.36.0), stricter
  `If-Match` (2.37.0), OAuth2 permission fixes (2.39.0).
- README: PostgreSQL "at least 15, 16 recommended". No statement on 17 to 19,
  so we stay on 16 for the CDR.
- The preconfigured image `ehrbase/ehrbase-v2-postgres:16.2` was last pushed
  2024-04-08. Rejected as stale; we use the official `postgres:16` image with
  the init script.
- EHRbase accepts only OPT 1.4 templates; the ADL2 endpoints return 501.

## Pins
Pins checked 2026-12-13 against Docker Hub (tag and digest of the multi-platform
image index, linux/amd64 and linux/arm64) and written into `compose.yaml`:

- `ehrbase/ehrbase:2.40.0@sha256:d2c1452b3456a3f3c8bb99db5b6b2c203388246a9b6667376033b9ed365ca732`,
  pushed 2026-12-08. 187 MB compressed, 543 MB on disk (amd64).
- `postgres:16.16-trixie@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a`,
  pushed 2026-11-26. PostgreSQL 16.16 was the newest 16.x tag on the check
  date; the Debian release is named in the tag so that a rebuild of the image
  cannot change it silently. 166 MB compressed, 667 MB on disk (amd64).
- `createdb.sql` is copied from the EHRbase repository at tag v2.40.0 (commit
  `98e5737633b947405eee54264fe44798dd7fc0df`) to
  `docker/ehrbase-db/01-createdb.sql`, unmodified apart from a provenance
  header, and recorded in `NOTICE`.

Configuration read from the v2.40.0 sources, not guessed:

- The image starts with the Spring profile `docker`
  (`docker-entrypoint.sh`); `application-docker.yml` takes the database
  connection from `DB_URL`, `DB_USER`, `DB_PASS`, `DB_USER_ADMIN` and
  `DB_PASS_ADMIN`, and sets `security.authType` to `NONE`. The Compose stack
  keeps `NONE` and binds the published port to 127.0.0.1; it is a development
  stack for synthetic data only.
- The health check is `GET /ehrbase/rest/status` (`StatusController`), which
  answers 200 without authentication. It returns XML unless the request asks
  for `application/json`. The Spring actuator health endpoint is off by
  default (`management.endpoint.health.access: none`), so it is not used.
- `createdb.sql` hard-codes the passwords of the roles `ehrbase` and
  `ehrbase_restricted`. A second init script sets them to the values Compose
  passes to both containers, so the upstream file stays unmodified.
- `ehrbase.rest.experimental.tags.enabled` is the property on
  `ItemTagController`; it is set through the environment variable
  `EHRBASE_REST_EXPERIMENTAL_TAGS_ENABLED`.

## Risks
A release five days old. Mitigation: the integration suite runs against it on
every pull request; a fallback to 2.39.x is a one-line change.

## Feature notes that shape the design
- ITEM_TAG is experimental, off by default, enabled with
  `ehrbase.rest.experimental.tags.enabled=true`, at
  `/rest/experimental/tags/...`. This path differs from the one standardised
  in openEHR REST API 1.1.0 (2026-07-19). Tags are not queryable in AQL.
  This divergence is a candidate item to raise with the EHRbase maintainers.
- AQL on FOLDER is experimental and off by default. We read folders through
  the directory endpoint instead.
- RM `links` are persisted and come back in the canonical JSON, without the
  `"_type": "LINK"` that was sent. AQL can select them: `o/links` on an entry
  and `c/links` on a composition return the links, one result row per link,
  and `o/links/target/value` returns the target. The flattener still reads
  them from the canonical JSON, which it has in hand anyway.
- A client-supplied composition UID is accepted on POST only as an
  OBJECT_VERSION_ID with version 1 and the right system ID. We let EHRbase
  assign UIDs and record them in a manifest.

Amended 2026-12-13 (issue #4 findings, verified against EHRbase 2.40.0). The
note on links above replaces "Whether AQL can query them is unverified". Added:

- A deleted composition answers `204 No Content` on GET, not 404, by its
  versioned object ID, by the version UID of the deletion and for a
  `version_at_time` at or after the deletion. Earlier versions stay readable
  by their version UID.
- PUT takes the versioned object ID in the path and the preceding version UID
  in `If-Match`. A stale `If-Match` is 412 on PUT. DELETE takes the preceding
  version UID in the path; a stale one is 409 there. DELETE by versioned
  object ID is 501.
- The FLAT media type is `application/openehr.wt.flat.schema+json`. A FLAT
  write needs `?templateId=`; without it, or with an unknown template, the
  answer is 500.
- `Last-Modified` is a placeholder (1970-01-01) on the EHR and composition
  answers. Commit times come from the commit audit.
- All of this is pinned by `tests/integration/test_openehr_client.py` and
  described in `docs/openehr-client.md`.
