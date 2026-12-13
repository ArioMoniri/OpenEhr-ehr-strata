# F3: Compose stack: EHRbase, its database, index database

- **GitHub issue:** #3
- **Epic:** 1. Foundations
- **Size:** M
- **Type:** implementation
- **Depends on:** #1 (F1)
- **Parallel group:** 2

## Goal
One Compose file starts EHRbase 2.40.0 with PostgreSQL 16 and a PostgreSQL 18 database with pgvector, all with health checks.

## Acceptance criteria
- [ ] `docker compose up -d --wait` returns 0 and all services report healthy.
- [ ] An integration test gets HTTP 200 from EHRbase's status endpoint and creates and reads back an EHR.
- [ ] An integration test confirms `CREATE EXTENSION vector` works and reports the pinned pgvector version.
- [ ] Every image is pinned by tag and digest; the pins and their check date are recorded in ADR-0002 and ADR-0003.

## Files owned
- `compose.yaml`
- `docker/ehrbase-db/`
- `docker/index-db/`
- `tests/integration/conftest.py`
- `tests/integration/test_stack.py`

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
