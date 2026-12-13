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
- RM `links` are persisted. Whether AQL can query them is unverified, so the
  flattener reads them from the canonical JSON.
- A client-supplied composition UID is accepted on POST only as an
  OBJECT_VERSION_ID with version 1 and the right system ID. We let EHRbase
  assign UIDs and record them in a manifest.
