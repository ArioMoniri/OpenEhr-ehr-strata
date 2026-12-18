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
  unless `include_past` is set, and `include_past` is refused together with
  `vector`: ADR-0013 says past records are never entry points for semantic
  search. They are reached through edges (`neighbours` into Tier 0 returns
  both bands) or by a text or filter query.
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
- **Each row holds the whole record.** `record jsonb NOT NULL` is the
  `CanonicalRecord` as JSON. ADR-0013 has retier recompute membership without
  re-reading the CDR, and `assign()` reads fields no column holds (`rm_type`,
  `composition_category`, `subject_is_relative`, `qualifiers`,
  `composition_start`); the link sources read `links`, `folder_paths` and
  `relationship`. A check constraint requires the JSON to name the same
  `record_id`, `composition_uid` and `entry_path` as the columns. Numbers in
  it are JSON numbers; the filterable copy remains the `quantities` table.
  The JSON has the shape of the contract at the time it was written: a
  change to `CanonicalRecord` (pull request 69 adds a required
  `contained_archetypes`) makes older rows unreadable as records, and the
  answer is a rebuild, which is always possible because the index is derived.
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
- **Full-text search** is a generated `tsvector` column and a GIN index.
  The text search configuration is an argument of `init` (default
  `english`), is recorded in `meta.fts_config` and is fixed like the
  dimension: `init` with another one raises `IndexConfigMismatchError`.
  Queries must use the configuration in `meta`.
- **An edge is everything but its weight.** The primary key of both edge
  tables includes `evidence` (jsonb compares by value, so key order and
  spacing do not matter). Two records that share two codes have two edges.
  `replace_edges` refuses the same edge twice in one call.
- **One edge row per pair of tiers.** A source in tiers {0, 1} with a
  destination in {1} gives rows (0, 1) and (1, 1). `neighbours` returns one
  `EdgeHit` per edge and destination row, however many tiers the source is
  in; a destination in two tiers is reached in each.
- **No dangling edges.** `replace_edges` refuses an edge with an end that is
  stored in no tier, and changes nothing. The schema cannot express this as
  a foreign key, because the referenced table depends on the tier column.
  What it does enforce: a trigger on each `records` table deletes the edge
  rows stored for a row at that tier when the row is deleted. So a record
  that moves from Tier 1 to Tier 2 leaves no ID and no evidence behind in
  `public.edges`, whatever the store does. The edges return at the new tiers
  with the next `replace_edges`. The two ends of an edge may be in different
  EHRs (families are separate EHRs, ADR-0012).
- **Rule names do not cross into lower tiers.** `rules_fired` lists every
  rule that fired, including the one that assigned Tier 2. If a record is in
  Tier 2, its rows in Tier 0 and Tier 1 are stored with an empty
  `rules_fired`; the Tier 2 row keeps the whole trace. This is an obligation
  of the store, tested by the conformance suite; the schema does not enforce
  it, because a row cannot see another schema's rows without a trigger that
  would itself cross the boundary. With the rule file as merged a record that
  matches a Tier 2 rule is in Tier 2 only, so the case does not arise today.
- **Roles are groups without login.** The migrations create `strata_writer`,
  `strata_reader` and `strata_reader_t2` as `NOLOGIN`; a deployment creates
  login roles with passwords from its environment and makes each a member of
  one group. Passwords therefore never appear in a migration.
  `strata_reader_t2` is a member of `strata_reader`. Privileges are granted
  table by table, with no default privileges, so a table added later is
  closed until its migration grants it. The writer has row privileges in
  every tier and no DDL. In `meta` it may update only `rules_version`,
  `as_of` and `ingestion_watermark`.
- **Existing roles are checked, not trusted.** Roles outlive a database. A
  `strata_reader` that someone gave a login, a special attribute or a
  membership (`strata_reader_t2`, `strata_writer`, `pg_read_all_data`) would
  read Tier 2 whatever this database grants. `0002_roles.sql` leaves an
  existing role as it is, and `check_roles.sql`, run at every `init`, raises
  `MigrationError` unless all three are plain groups whose only membership is
  `strata_reader_t2` in `strata_reader`.
- **New functions are closed.** `ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON
  FUNCTIONS FROM PUBLIC`, and the same for the trigger functions. A
  `SECURITY DEFINER` function added later cannot be called by a reader until
  a migration grants it. The default applies to functions created by the
  role that ran `init`, which is the role that runs migrations. pgvector's
  own functions stay public: search needs them and they read no table.
  `drop_all` restores the default.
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

### Limits of the isolation
- **Existence is not hidden.** Tier 2 lives in the same database, so a
  reader can see that schema `tier2` and its tables exist, and catalogue
  statistics (`pg_class.reltuples`, `pg_stat_user_tables`, relation sizes)
  tell it roughly how many rows they hold. It cannot read a row, a record ID
  or a rule name. Hiding existence would take a separate database for Tier 2,
  at the cost of the single transaction ADR-0003 chose PostgreSQL for.
  Invariant I4 asks for physical separation and a read scope, not for hiding
  that hereditary data exists; this is recorded as a limitation.
- **The writer reads everything.** Nothing in the database stops a service
  from using the writer's DSN for reads. Giving the API only reader DSNs is
  deployment configuration (one DSN per role, SPEC section 9).
- **The checks run at `init`.** A role altered afterwards is caught at the
  next `init`, not at once.

### Left to later issues
`IndexStore` has the six methods of the spec and no more. Three things the
schema supports have no method yet:

- writing `meta.rules_version`, `as_of` and `ingestion_watermark` (#22, used
  by ingestion #23 and retier #25);
- reading a record by `record_id`, with the tiers it is in as far as the
  caller's scope shows them, for `GET /v1/provenance/{record_id}` and
  `ContextItem.tiers` (#22; needed by #44 and #37);
- enumerating the stored records of an EHR, or of the whole index, for
  retier (#22; needed by #25).

Each is an addition to the contract and needs this ADR amended.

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
- **A hash of the evidence as a key column.** `jsonb::text` is not immutable,
  so it cannot feed a generated column, and a 64-bit `jsonb_hash_extended`
  can collide. The value itself in the key is exact.
- **Merging the evidence of parallel edges into one row.** Rejected:
  `evidence` is a flat string map, and two edges that both say `code` would
  need a second shape.
- **Storing dangling edges, or dropping them silently.** Rejected: an edge to
  nothing cannot be followed, and dropping it without a word hides a bug in
  a link source.
- **Per-tier `rules_fired` from the rule file.** The assignment does not say
  which rule assigned which tier, so the store cannot split the list.
  Emptying it below Tier 2 needs no knowledge of the rules.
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
  already passes against the in-memory reference store beside it. Three
  things it must know:
  - a membership that is kept is updated in place (`INSERT ... ON CONFLICT DO
    UPDATE`), never deleted and inserted again, or the trigger removes its
    edges;
  - the Tier 0 HNSW index is partial, and the planner uses it only if the
    query says `band = 'current'` as a literal in the SQL text, not as a
    bound parameter;
  - `hnsw.iterative_scan` is unknown to a session until pgvector is loaded.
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

## Amendment (issue #22): the asyncpg store

`ehr_strata.index.store.PostgresIndexStore` implements the protocol on this
schema and passes the conformance suite. What it settled:

- **The scope comes from the database.** When the store opens it asks the
  server whether its role may use schema `tier2` and select from its four
  tables (`has_schema_privilege`, `has_table_privilege`). There is no
  constructor flag. Should the store get the scope wrong anyway, the database
  refuses, and the refusal (`InsufficientPrivilegeError`) is raised as
  `TierAccessError` when Tier 2 was being read. Without the scope the store
  reads only `public.edges`. Writing (`upsert`, `replace_edges`,
  `delete_composition`) and `fingerprint` need every tier and raise
  `TierAccessError` without the scope; a role with the scope but without
  write privileges gets a `PermissionError` from the database.
- **The three needs listed under "Left to later issues" are met outside the
  protocol**, as methods of the concrete class: `meta()` (reads
  `public.meta`), `update_meta(rules_version=, as_of=, ingestion_watermark=)`
  (the only columns the writer may change; a value left at `KEEP` is not
  touched), `get_record(record_id)` and `iter_records(ehr_id=, tier=)`. The
  last two return a `StoredRecord`: the `CanonicalRecord`, the embedded text,
  the vector as stored and a `Hit` per tier the caller may see, which is what
  retier needs to upsert again without the CDR or the embedder. The
  `IndexStore` protocol is unchanged. Making these part of the contract, so
  that another implementation must offer them, is still a contract change
  for a later ADR.
- **Hits are built from the stored JSON.** Codes, quantities, entry time and
  provenance come from `record`; band, text, `rules_fired` and `as_of` from
  the columns. The child tables are there for filtering.
- **Ordering.** A vector query orders by `distance, record_id`; the planner
  runs the HNSW index scan and an incremental sort on `record_id` for ties
  (checked with `EXPLAIN` in the integration tests). As everywhere with HNSW,
  results on a large table are approximate.
- **Lexical search has the meaning of the reference.** A question is words,
  never operators. The store splits the query into `[a-z0-9]+` after
  `str.lower()`, as `MemoryIndexStore` does, and joins the words with AND
  through `plainto_tsquery(meta.fts_config, ...)`. The stored text is split
  the same way on the server, `regexp_replace(lower(text COLLATE
  pg_unicode_fast), '[^a-z0-9]+', ' ', 'g')`, before `to_tsvector`. A query
  with no word matches nothing. Rank is `ts_rank_cd`. The generated `fts`
  column splits differently: the default parser keeps "mmol/L", "7.5",
  "type-2" and "e.coli" as single tokens. So the store does not use that
  column or its GIN index. The match is computed per row and bounded by
  `ehr_id`. Using an index again needs a migration with a generated column
  that splits the same way.

  The review of pull request 75 found these divergences with
  `websearch_to_tsquery` on the `fts` column. The texts were "metformin 500
  mg", "insulin glargine", "HbA1c 7.5 mmol/L", "type-2 diabetes",
  "non-smoker" and "e.coli infection":

  | query | websearch on `fts` | reference | now |
  |---|---|---|---|
  | `metformin or insulin` | 2 | 0 | 0 |
  | `-metformin` | 5 | 1 | 1 |
  | `mmol`, `l`, `7`, `2`, `coli` | 0 each | 1 each | 1 each |

  `test_lexical_search_selects_what_the_reference_selects` compares 36
  queries with the reference on a `simple` index, including operator
  characters, units, decimals, hyphens and dotted words. All select the same
  records.

  What still differs:
  - **Order.** The reference gives every match the same rank and orders by
    `record_id`. The store orders by `ts_rank_cd`, then `record_id`. The sets
    are the same.
  - **`english`.** Words are stemmed, so "infections" finds "infection" and
    "smokers" finds "smoker"; the reference finds neither. Stop words are
    dropped, so "the" finds nothing and "the insulin" finds "insulin
    glargine". `test_english_lexical_search_as_it_behaves` pins this.
  - **Words the parser still splits.** After the split, PostgreSQL's parser
    reads some `[a-z0-9]+` words as scientific notation. "3e3e3" becomes
    "3e3" and "e3", so a query "e3" finds it, which the reference does not.
    Words longer than 2,047 characters are not indexed.
  - **"7.5" is two words.** As in the reference, a query "7.5" finds any
    text that has the words "7" and "5", in any order. Decimals, units and
    phrases are not matched as such. Numeric lab values are meant to be
    found by a `QuantityPredicate`, not by text.

  Lexical-query semantics are not written down in the contract; only the
  reference store defines them. Pinning them in `TierQuery` is a contract
  change for a later ADR.
- **Fingerprint.** SHA-256 over what the index was built with and every row
  of the records, codes, quantities and both edge tables, read from one
  repeatable-read snapshot in key order with the `C` collation and hashed as
  it streams.
- **Vectors** are checked against the storage type before the database
  sees them. Each component is rounded to a 4-byte float (`vector`) or a
  2-byte float (`halfvec`, at most 65504). A component out of range, or a
  vector that would be all zeros once rounded, raises `ValueError`.
- **Child rows** are upserted by `(record_id, ordinal)` and the ordinals
  beyond the new length deleted, so a kept membership is never deleted and
  inserted again. `replace_edges` locks the rows of both ends `FOR SHARE`
  until it commits, so no end can leave a tier between the check and the
  insert.

## Amendment (issue #94): the store refuses tiers outside the set and unstorable strings

Found while implementing #33, measured on the real database before the
change. `PostgresIndexStore` picked a schema with `TIER_SCHEMAS[tier]` and
checked the scope with `tier == 2` only:

| input | `strata_reader` | `strata_reader_t2`, `strata_writer` |
|---|---|---|
| `search`, `tier=-1` | `PermissionError` from the database (it read `tier2`) | pydantic `ValidationError` when `tier2` rows match, `[]` when none do |
| `neighbours`, `to_tier=-1` | `TierAccessError` from the database | `[]` (`dst_tier = -1` matches no edge) |
| `tier=-2`, `-3` | `tier1`, `tier0` read: `ValidationError` on a row, `[]` without | the same |
| `tier=3` | `IndexError` | the same |
| `True`, `False` | read as Tier 1 and Tier 0, the hits labelled with that tier | the same |
| `1.0`, `"1"`, `None` | `TypeError` | the same |
| NUL in a filter value or record ID | `asyncpg.CharacterNotInRepertoireError` | the same |
| lone surrogate in either | `asyncpg.DataError` | the same |

No role read Tier 2 rows it had no grant for: the database refused. But the
application check was bypassed, the refusal was the wrong exception, and for
a role with the scope the kind of failure for `-1` told whether matching Tier
2 rows exist. The in-memory reference store read `True`, `False`, `1.0` and
`2.0` as tiers 1, 0, 1 and 2 and answered the others with `KeyError`.

What the store does now, and what every `IndexStore` implementation must do
(the conformance suite checks it for both):

- **A tier is one of the ints 0, 1 and 2.** Every method that takes a tier
  (`search`, `neighbours`, and on the asyncpg store `search_sql` and
  `iter_records`, where `None` still means every tier) raises `ValueError`
  for anything else before any SQL is built or any connection is used. The
  type is compared exactly, so `True`, `False`, `1.0` and `2.0` are refused
  although they compare equal to a tier. The answer is the same whatever is
  stored and whatever the scope, so it says nothing about Tier 2.
- **Tier 2 without the scope is `TierAccessError` on every route.** The
  scope is checked right after the tier and before anything else in the
  request, so no filter, text, edge type or record ID turns the answer into a
  `ValueError`, a pydantic error or the database's `PermissionError`.
  `search_sql` reads nothing and does not check the scope; it checks the rest.
- **Strings the index cannot hold are `ValueError`.** PostgreSQL text holds
  neither NUL nor a lone surrogate, so no stored value can match one. The
  store refuses, before the database is reached: any compared string of a
  filter, as `ehr_strata.retrieval.filters.compared_fields` lists them (the
  store calls `check_filters`, so the field list is one and the error is
  `FilterValueError`); the record IDs and edge types `neighbours` sends; the
  record ID `get_record` looks up. The words of a lexical query are not
  checked: the store sends only the `[a-z0-9]+` words of `q.text`, which can
  hold neither. `display` and `path` of a filter's code are not compared and
  not checked.
- **Valid input is unchanged.** The checks add no SQL; the statements for a
  valid tier and storable strings are byte-identical to the earlier ones
  (the tests that pin them pass unchanged).

`ehr_strata.retrieval.filters` keeps its own check, which reports a bad value
earlier and with the filter's position in the request. The bullet "The store
does not check" in ADR-0022 described the state before this amendment.
`ehr_strata.index` now imports `ehr_strata.retrieval.filters`, which imports
only `ehr_strata.contracts`, so there is no import cycle.

## Amendment (issue #101): write paths refuse strings the index cannot hold

The same strings are refused on the write paths, before any connection is
used, in both the PostgreSQL and the in-memory store: a record ID or text
that holds NUL or a lone surrogate in `upsert`, a `versioned_object_id` in
`delete_composition`, and `rules_version` in `update_meta` raise `ValueError`.
A record ID in `neighbours` that is not a string raises `TypeError`, so the
two stores no longer depend on the driver for the answer. The conformance
suite checks every case.

## Amendment (issue #31): reading the stored edges

`PostgresIndexStore.iter_edges(ehr_id=None, edge_types=None, batch_size=1000)`
yields `StoredEdge(ehr_id, edge, src_tier, dst_tier)`, one per row of
`public.edges` and then `tier2.edges`, in primary-key order (text compared
with `COLLATE "C"`), paged by keyset, each page in a repeatable-read
snapshot. It needs every tier (`TierAccessError` without the Tier 2 scope),
like `fingerprint`, because the link builder compares all rows of an EHR; an
empty `edge_types` yields nothing. It is not part of the `IndexStore`
Protocol of SPEC section 7, which is unchanged: it is a method of the asyncpg
store and of the test store, as `iter_records` is. The link builder needs it
to write an EHR's edges only when they differ, so that an idle cycle writes
nothing, and to find rows missing for a tier a record newly joined.

Its arguments are checked before the pool is touched, in this order: the
scope first (a reader gets `TierAccessError` without a connection being
taken), then `check_edge_query`, which raises `ValueError` for a
`batch_size` that is not an int of at least 1, an `ehr_id` that is not a
UUID (rather than asyncpg's `DataError`), `edge_types` given as a bare
string or bytes, and an edge type that is not a string or could not be
stored (a NUL). The in-memory test store makes the same checks in the same
order, and the store conformance suite tests both.

## Status
Proposed.
