# ADR-0003: Index store and schema

## Decision
A separate PostgreSQL 18 database with pgvector 1.0.0. One schema per tier
(`tier0`, `tier1`, `tier2`), each with its own `records` table and its own
HNSW index. Structured child tables for codes and quantities. An edge table.
Tier 2 is owned by a separate database role. Lexical search uses PostgreSQL
full-text search to start with. Access through asyncpg with plain SQL and
numbered migration files.

## Candidates
- **PostgreSQL + pgvector** (chosen). One store holds vectors, edges and
  numeric columns, so a structured filter, an edge join and a vector search
  run in one query and one transaction. PostgreSQL licence.
- **Qdrant 1.20.3** (Apache-2.0). Mature, good filtering. Rejected: a second
  service plus a relational store for edges and numeric comparisons.
- **pgvectorscale 0.9.1** (pre-1.0), **LanceDB 0.42.1** (pre-1.0). Rejected on
  maturity for a project whose scale (well under a million vectors) does not
  need them.
- **VectorChord 1.1.1, ParadeDB pg_search 0.28.0.** Rejected: AGPLv3.

## Evidence
- pgvector `CHANGELOG.md`: 1.0.0 released 2026-12-08. Iterative index scans
  are on by default for HNSW, which is what filtered search needs. 0.8.2
  (2026-02-25) fixed CVE-2026-3172, a buffer overflow in parallel HNSW build
  affecting 0.6.0 to 0.8.1; 0.8.3 to 0.8.7 fixed further corruption and
  overflow bugs.
- HNSW index limits: 2,000 dimensions for `vector`, 4,000 for `halfvec`.
  Models above 2,000 dimensions must be truncated (Matryoshka) or stored as
  `halfvec`.
- PostgreSQL 19 was released 2026-11-19 (search result only). Rejected for
  now: under a month old. Images exist for pg15 to pg19.
- pg_textsearch 1.6.1 (2026-12-04, PostgreSQL licence) gives BM25 inside
  Postgres. Not adopted yet because it needs a custom image; it is measured in
  the retrieval bake-off against built-in full-text search.

## Pins
Pins checked 2026-12-13 against Docker Hub (tag and digest of the multi-platform
image index, linux/amd64 and linux/arm64) and written into `compose.yaml`:

- `pgvector/pgvector:1.0.0-pg18-trixie@sha256:63e9cea029fb69c2afb405eadc3e39e40d0619028d7745d203c04fd3352d3f2d`,
  pushed 2026-12-08. It contains PostgreSQL 18.7 and reports `extversion`
  1.0.0. `1.0.0-pg18` is the same digest on the check date; a
  `1.0.0-pg18-bookworm` variant also exists. The Debian release is named in
  the tag so that a rebuild of the image cannot change it silently. 174 MB
  compressed, 690 MB on disk (amd64).
- `asyncpg==0.32.0` (2026-10-06, Apache-2.0, PyPI).

PostgreSQL 18 images keep their data below `/var/lib/postgresql/18`, so the
volume is mounted at `/var/lib/postgresql`, not at `/var/lib/postgresql/data`
as for PostgreSQL 16.

## Risks and fallback
pgvector 1.0.0 is five days old. Fallback: 0.8.7 on the same PostgreSQL major
with `hnsw.iterative_scan` set explicitly. The rebuild command makes switching
cheap because the index holds nothing that is not derivable.

## Schema rules
- Numbers are `double precision` with UCUM units in a separate column. Filters
  compare magnitudes only between rows with the same units.
- The embedding dimension is fixed per index build and recorded in `meta`.
  Changing the model means a rebuild.
- The flat-vector baseline queries the three tier indexes and merges results;
  Tier 2 is never copied into a shared index unless `index.merge_tier2` is on.
- psycopg 3 is LGPL-3.0, so the driver is asyncpg (Apache-2.0); see ADR-0010.
