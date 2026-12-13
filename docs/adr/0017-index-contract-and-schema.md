# ADR-0017: Index store contract and schema

## Problem
SPEC section 7 gives `IndexStore` six methods whose signatures name
`TierQuery`, `Hit` and `EdgeHit` without defining them, and a
`StructuredFilter` whose `QuantityPredicate` is described in a comment. SPEC
section 8 and ADR-0003 summarise the schema but leave open how the embedding
dimension is fixed, where an edge that touches Tier 2 is stored, how a record
in several tiers is stored, and what the three roles are. Issue #20 had to
settle these before the store (#22), the links (#27) and retrieval (#32, #33)
build on them.

## Decision

### Models the spec left undefined
- **`TierQuery(ehr_id, vector, text, filters, k, include_past)`.** One search
  in one tier of one EHR. `vector` and `text` are mutually exclusive: a hybrid
  search is two queries fused by the retriever, so the store never has to
  decide how to combine two scores. With neither, the query is a pure filter.
  Order: cosine distance ascending; lexical rank descending; otherwise
  `entry_time` newest first with undated records last; ties by `record_id`.
  `filters` combine with AND. In Tier 0 a search sees only the `current` band
  unless `include_past` is set (ADR-0013).
- **`Hit`.** What `ContextItem` needs from one tier: `record_id`, `tier`,
  `band`, `text`, `codes`, `quantities`, `entry_time`, `rules_fired`, `as_of`,
  `provenance` (required), `distance`, `rank`. It names the tier searched, not
  the set of tiers: a reader without the Tier 2 scope cannot know whether the
  record is also in Tier 2, and must not.
- **`EdgeHit(edge, hit)`.** An edge that was followed and the destination
  record in the tier asked for.
- **`QuantityPredicate(name, code, operator, magnitude, magnitude_to, units)`.**
  `name` or `code` is required. Operators `<`, `<=`, `=`, `>=`, `>`,
  `between` (both bounds included, `magnitude_to` only then).
- Two errors: `IndexDimensionError` (a `ValueError`) and `TierAccessError`
  (a `PermissionError`). A store without the Tier 2 scope raises the second
  whenever Tier 2 is named. It never returns an empty list instead, so "not
  allowed" cannot be mistaken for "nothing there".

### What a filter means
`QuantityPredicate.matches(quantity)` and `StructuredFilter.matches(record)`
are pure functions in the contract. They are the reference: a translation into
SQL (#33) must select exactly the rows for which they return true, and a
property test can compare the two.

- Magnitudes are compared as floats, and only when the `units` strings are
  identical. There is no unit conversion.
- A code is identified by `terminology` and `code`. `display` and `path` are
  not compared. `StructuredFilter.code` matches a code among `record.codes`
  or the code of one of its quantities.
- `time_from` is inclusive, `time_to` exclusive. A record without
  `entry_time` matches no filter that sets either.
- An empty filter matches everything.

### Where `Edge` and `StructuredFilter` live
Both are in `ehr_strata.contracts.index`, because `IndexStore` cannot be
written without them and #20 merges before #27 and #32. `Edge` already
enforces what #27 asks for (a source, non-empty evidence, a finite weight).
#27 adds `LinkSource` in `contracts/links.py` and #32 the request and result
models in `contracts/retrieval.py`; both import these rather than define them
again.

### Schema
- **One row per tier membership.** A record in tiers {0, 1} has a row in
  `tier0.records` and one in `tier1.records`, each with its own child rows.
  Nothing joins across tier schemas, and Tier 2 shares no table with the
  others. `band` is `current` or `past` in `tier0` and must be null in the
  other two; a check constraint in each says so.
- **One model and one dimension per index.** `init(connection, model_id=,
  dim=)` creates the embedding column as `vector(dim)`, so the database
  refuses a vector of another length, and writes both values to
  `public.meta`. `init` on an existing index with another model or dimension
  raises `IndexConfigMismatchError`; the way to change either is `drop_all`,
  `init`, rebuild, which is what ADR-0003 already said. From 2,001 to 4,000
  dimensions the column is `halfvec`, the only type pgvector can still index
  with HNSW there; above 4,000 `init` refuses. `meta.embedding_type` tells
  the store which type to cast a query vector to.
- **The dimension reaches the SQL as a setting.** The migration files stay
  plain SQL: `0001_tiers.sql` reads `strata.embedding_model_id` and
  `strata.embedding_dim` with `current_setting`, and the runner sets them
  with `set_config` for the transaction. No SQL text is assembled in Python.
- **A zero vector is refused** by a check constraint: its cosine distance to
  anything is NaN, which sorts unpredictably.
- **Provenance columns are `NOT NULL`** in every tier, and `composition_uid`
  is checked against the same OBJECT_VERSION_ID pattern as the contract.
  `versioned_object_id` is generated from it and indexed, for
  `delete_composition`.
- **`ordinal` in `codes` and `quantities`.** The primary key is
  `(record_id, ordinal)`. A path was not a safe key, because nothing yet
  guarantees that two values of one entry have different paths, and the
  ordinal also returns the tuples in their order.
- **`code_display` and `code_path` in `quantities`**, beside the
  `terminology` and `code` the spec lists, so that a `Quantity` read back from
  the index equals the one that was stored.
- **Edges that touch Tier 2 live in `tier2.edges`**, whichever end it is. The
  spec said "whose destination is in Tier 2"; an edge from a Tier 2 record to
  a Tier 1 record would otherwise put a Tier 2 record ID and its evidence in
  a table every reader can see. Check constraints enforce both halves:
  `public.edges` accepts only tiers 0 and 1, `tier2.edges` requires a 2.
  Both tables have an `ehr_id` column, which `replace_edges(ehr_id, ...)`
  needs.
- **Full-text search** is a generated `tsvector` column with the `english`
  configuration and a GIN index. Changing the configuration is a new
  migration and a rebuild.
- **Roles are groups without login.** The migrations create `strata_writer`,
  `strata_reader` and `strata_reader_t2` as `NOLOGIN`; a deployment creates
  login roles with passwords from its environment and makes each a member of
  one group. Passwords therefore never appear in a migration.
  `strata_reader_t2` is a member of `strata_reader`. Privileges are granted
  table by table, with no default privileges, so a table added later is
  closed until its migration grants it. The writer has row privileges in
  every tier and no DDL.
- **Migrations.** Numbered files, each applied once, with its sha256 recorded
  in `public.schema_migrations`. `init` runs every pending migration in one
  transaction under an advisory lock, refuses an applied file that was edited
  afterwards, and refuses a database newer than the code. `drop_all` removes
  the tier schemas and the three `public` tables; it leaves the pgvector
  extension and the roles, which belong to the server and hold no data.

### No new dependency
No pgvector helper package is needed. A vector is passed to the server in
pgvector's text form (`'[1,2,3]'`) and cast to the column type; #22 may
register an asyncpg codec for it. asyncpg ships no type information, so its
import carries a `type: ignore` and a connection is typed `Any`.

## Alternatives
- **One table per (tier, model).** Would let two models share a database.
  Rejected: ADR-0003 fixes one model per index build, the bake-off (#39) can
  use one database per model, and every query would have to pick a table.
- **An untyped `vector` column with a check on `vector_dims`.** Rejected: an
  HNSW index needs a typed column or a cast expression.
- **Placeholders in the SQL files filled in by Python.** Rejected: the files
  would no longer run in psql, and the runner would build SQL from strings.
- **Roles with login and passwords created by the migrations.** Rejected: a
  password would have to be in a file or pass through SQL text.
- **`ALTER DEFAULT PRIVILEGES` for the readers.** Rejected for Tier 2 safety:
  an explicit grant per table means a mistake leaves a table closed, not open.
- **Edge types in a lookup table.** Rejected: the set is a contract
  (`EdgeType`); a unit test keeps the check constraint and the type in step.
- **A code reference type without `path` for filters.** Would be cleaner than
  `Coded`, whose `path` and `display` a filter ignores. Not done: SPEC section
  7 types the field as `Coded`. Raised for #32.

## Evidence
Read from the index database of the Compose stack on 2026-12-13
(`pgvector/pgvector:1.0.0-pg18-trixie`, PostgreSQL 18.7, `extversion` 1.0.0):

- `CREATE INDEX ... USING hnsw` succeeds on `vector(2000)` and `halfvec(4000)`
  and fails on `vector(2001)` ("column cannot have more than 2000 dimensions
  for hnsw index") and `halfvec(4001)` ("more than 4000"). This agrees with
  ADR-0003.
- `SHOW hnsw.iterative_scan` gives `strict_order` once the extension is
  loaded, so iterative scans are on by default, as ADR-0003 says. The
  setting is unknown to a session that has not yet used pgvector.
- A partial HNSW index (`WHERE band = 'current'`) is accepted.
- A typed column refuses another length ("expected 3 dimensions, not 2"), and
  pgvector refuses NaN in a vector. The cosine distance to a zero vector is
  NaN.
- `SET ROLE` to a role without privileges gives "permission denied", and a
  role without `USAGE` on a schema gets "permission denied for schema".

`tests/integration/test_index_schema.py` repeats the first, second and third
of these on every run, so a pgvector upgrade that changes them fails a test.

## Consequences
- #22 implements `IndexStore` on this schema and runs the conformance suite
  in `tests/support/index_store_suite.py` by subclassing it; the suite
  already passes against the in-memory reference store beside it.
- #27 and #32 import `Edge`, `EdgeType`, `StructuredFilter` and
  `QuantityPredicate` from `ehr_strata.contracts`.
- #33 translates filters to SQL and checks the translation against
  `matches`.
- #52 (one-command start) or the service configuration must create login
  roles and grant them the group roles; SPEC section 9 already expects one
  DSN per role.
- The flat-vector baseline (#35) searches the three `records` tables and
  merges. Nothing here copies Tier 2 anywhere; `index.merge_tier2` would need
  a migration of its own.
- A new edge type or a change of the full-text configuration is a new
  migration.

## Status
Proposed.
