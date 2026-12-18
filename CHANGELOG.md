# Changelog

All notable changes to this project are recorded here. The format follows
Keep a Changelog; the project has not made a release yet.

## Unreleased

### Fixed
- Index store write paths refuse strings PostgreSQL cannot hold (#101): `upsert`
  checks the record ID and text, `delete_composition` the composition ID and
  `update_meta` the rules version, raising `ValueError` before a connection is
  used; `neighbours` raises `TypeError` for a record ID that is not a string. The
  PostgreSQL and in-memory stores agree, and the conformance suite covers both.

### Added
- README and `docs/presentation/RESULTS.md`: pilot-3 result, the linking design gap it found, and updated limits and next steps.
- Pilot protocol order (#143, ADR-0023 amendment): a protocol is merged to
  main in its own pull request before its run, and the test checks strict
  ancestry on main; pilot-3, squash-merged with its protocol in #139, proves
  its order from `docs/eval/PILOT_PROVENANCE_3.json` and `refs/pull/139/head`.
- Question templates version 2 and the second pilot (#138): the question
  generator reads project-template facts and adds chronic problems, resolved
  problems, current and long-term medications, family history of a condition
  and variant results; protocol `docs/eval/PILOT_PROTOCOL_3.md` (pilot-3) and
  its results on ci50-v2, `docs/eval/PILOT_RESULTS_3.md`. The ci50 question set
  of pilot-2 is unchanged.
- Cohort recipes on the project template (#125, towards #14, ADR-0012 amendment):
  `cohorts/ci50-v2.yaml` and `cohorts/eval500-v2.yaml` build every patient
  with real entries only (no filler); each carrier gets a variant result in
  their own EHR with the catalogue name at at0101, the proband
  `EVALUATION.family_history` entries about affected relatives, and the link
  builder gives `condition_to_variant` and `patient_to_relative` edges. The
  drift check compares qualifier date-times in one form.
- `docs/presentation/RESULTS.md`: slide-ready results for the fellowship presentation.
- Project composition template `ehr_strata.project_summary.v0` (#134,
  ADR-0026): generated reproducibly from twelve current archetypes of the CKM
  mirror at `1801d13` by `scripts/build_project_template.py`, written to
  `third_party/ckm/templates/` (CC BY-SA 4.0); EHRbase 2.40.0 accepts it; the
  builder `build_project_summary` commits one entry of each type, and tier
  model 0.4 puts each in Tier 0, 1 or 2 with no filler. `CompositionDraft`
  writes elements with a choice of types, instruction narratives and
  activity action patterns.
- README: pilot result and its limitations.
- Evaluation smoke run (#50): `make eval-smoke` and the workflow
  `.github/workflows/eval-smoke.yml` build ci50, run every arm and ablation of
  the pilot protocol with the harness and fail if a mode errors or
  `results.csv` or a run file fails its schema; no score threshold; the
  measured duration goes to the job summary. Pilot results in
  `docs/eval/PILOT_RESULTS.md`.
- Evaluation harness `ehr_strata.eval.harness` and pilot protocol
  `docs/eval/PILOT_PROTOCOL.md` (#49): one call or command runs every arm and
  the three tiered ablations over a question set, stores per-question run
  files, scores them against the ground truth read only after retrieval and
  writes `results.csv`; refuses a dirty tree, an uncommitted protocol and a
  pilot on the evaluation split. `tier2_included` records the scope, not
  the ablation, and `no_tier2` is scored on the full relevant set
  (ADR-0023 amendment).
- Question generator `ehr_strata.eval.questions` and templates
  `eval/question_templates.yaml` (#47): ten ward-style question types whose
  relevant entries come from the cohort plan and manifest, never from a run;
  development and evaluation splits by family or patient, a 30-question
  rating subset, filler entries never relevant.
- Cohort recipes `cohorts/ci50.yaml` and `cohorts/eval500.yaml` and
  `strata cohort build` (#14): families go through the loader plan, so
  relatives get deterministic EHR IDs (#127).
- Cohort loader and manifest (#13): idempotent, resumable load of a cohort
  plan into EHRbase with deterministic EHR and composition IDs, event
  compositions filed into one episode FOLDER each, and a manifest of generator
  IDs, EHR IDs, composition UIDs, episodes and filler entries whose
  `eval_view()` is the evaluation's `Manifest` (ADR-0025).
- Hereditary generator (#12): seeded synthetic families with Mendelian
  genotypes from the variant catalogue, family history entries about relatives
  in the proband's EHR, relative links with disclosure flags and the ground
  truth. No variant results are written: the IPS draft template has no
  genomic variant archetype (deferred to #125, ADR-0012 amendment).
- Dropped the two SECTION-rooted CKM IPS templates (1013.26.1363,
  1013.26.1365) from the template set, the upload, the builder registry and
  the attribution; the IPS draft is the only template (#121, ADR-0024).
- Rule file 0.4: `EVALUATION.adverse_reaction_risk.v1` of the IPS draft is a
  known archetype and Tier 1, so one committed IPS composition reaches Tiers
  0, 1 and 2; its problems cannot reach Tier 1, as the template has no course
  label or episodicity (#120).
- README: tier model 0.3 in the status, test counts refreshed.
- `ehr_strata.eval.metrics`: recall@k, precision@k, graded nDCG@k, MRR,
  type 7 latency percentiles and a seeded percentile bootstrap, scored into
  `ResultRow` values as `docs/eval/FORMATS.md` defines them (#48).
- Composition builders (`ehr_strata.data.builders`): canonical JSON for the IPS
  draft template from plain values, every path, name and allowed value read
  from the web template, checked before anything is sent; `PARTY_RELATED`
  subjects; the two SECTION templates refused with the reason (#8).
- README: current status, verified results on `main`, measured search
  performance, and the known limits and performance work still needed.
- Rule file 0.3: Tier 1 by entry archetypes and qualifiers, not by the
  `persistent` composition category; long-term medication from
  `CLUSTER.therapeutic_direction.v1` at0066; `T1-PERSISTENT` replaced; the
  index must be rebuilt (#111).
- Phase 0 planning documents: specification, fourteen decision records, test
  strategy, Definition of Done, backlog of 59 issues with a dependency graph,
  and the December 2026 state-of-the-art evidence file.
- Apache-2.0 licence, NOTICE and data source register.
- Repository skeleton: `ehr_strata` package (version 0.0.1), `pyproject.toml`
  with every dependency pinned exactly, `uv.lock`, a Makefile with `setup`,
  `lint`, `typecheck`, `test` and `format`, pre-commit hooks, `.gitignore` and
  a README (#1).
- `scripts/check_skips.py`, run by `make lint`: fails on a `skip`, `skipif` or
  `xfail` whose reason does not name an issue (#1).
- GitHub Actions workflow running lint, type check, unit tests on Python 3.12
  to 3.14 and the licence check on every pull request and push to `main`;
  `scripts/check_licences.py` and `config/licence_allowlist.toml` behind
  `make licences`, enforcing ADR-0010 on the installed dependencies (#2).
- Contracts of SPEC section 7 for records and tiers in `ehr_strata.contracts`:
  `Provenance`, `Coded`, `Quantity`, `RmLink`, `CanonicalRecord`, `OverrideRef`
  and `TierAssignment`, plus the JSON Schema of the tier rule file
  (`rules/tier_model.schema.json`), `validate_rule_document` and
  `combine_bands`. Adds `jsonschema` 4.26.0. Decisions are in ADR-0015 (#7).
- Compose stack (`compose.yaml`, `make up`, `make down`, `make test-int`):
  EHRbase 2.40.0 on PostgreSQL 16.16 and an index database on PostgreSQL 18
  with pgvector 1.0.0, all pinned by tag and digest, all with health checks;
  integration tests for the stack; one `.env` file drives both Compose and
  the tests. Pinned `httpx2` 2.18.1 and `asyncpg` 0.32.0 (runtime) and `anyio`
  4.16.0 and `pyyaml` 6.0.4 (tests) (#3).
- Variant catalogue: 43 variant definitions selected from ClinVar by
  `config/variant_selection.toml` (`data/variant_catalogue.csv`) and, for each
  condition of a disease variant, its mode of inheritance from GenCC
  (`data/variant_conditions.csv`, 170 rows). Typed loaders
  `ehr_strata.data.variants.load_catalogue` and `load_conditions`, the build
  script `scripts/build_variant_catalogue.py`, and a provenance record with
  the checksum of every source line and record. `make verify-catalogue
  CLINVAR=<file> GENCC=<file>` checks the committed files against the
  downloaded sources (new pytest marker `source_data`, excluded from
  `make test`) (#11).
- Licence decisions recorded: pathspec approved as a development-only
  MPL-2.0 exception (ADR-0010); ClinVar fields kept verbatim with an OMIM
  notice, and NCBI's general data-usage policy verified; the ClinVar-specific
  page could not be read (ADR-0012) (#67).
- Rules engine in `ehr_strata.tiers`: `load_rules` reads a YAML rule file into
  an immutable `RuleSet`, and `assign` maps a record, a rule set and `as_of`
  to a `TierAssignment` without reading a clock. `rules/tier_model.yaml`
  version 0.1 implements SPEC section 6. Overrides are not applied yet. Adds
  `pyyaml` 6.0.4 as a runtime dependency. Predicate semantics and the
  qualifier keys the flattener must emit are in ADR-0016. A rule file with a
  duplicate key or a recursive alias is refused. SPEC section 6 now says that
  hereditary entries are in Tier 2 only and that the Tier 0 windows are
  settings of the rule file; section 9 no longer lists them as configuration
  (#17).
- Index store contract in `ehr_strata.contracts` (`IndexStore`, `Edge`,
  `StructuredFilter`, `QuantityPredicate`, `TierQuery`, `Hit`, `EdgeHit`) and
  the index schema as numbered SQL migrations in
  `ehr_strata.index.migrations` with `init` and `drop_all`: one schema and
  one HNSW index per tier, the whole record in every row, numeric
  quantities, provenance `NOT NULL`, and the
  roles `strata_writer`, `strata_reader` and `strata_reader_t2`, of which only
  the last can read `tier2`. A conformance suite for `IndexStore`
  implementations is in `tests/support`. Decisions are in ADR-0017 (#20).
- `CanonicalRecord.contained_archetypes`: the archetype IDs of the archetyped
  nodes inside an entry, sorted and distinct. The rule vocabulary gains the
  `contains_archetype` predicate and a top-level `known_archetypes` list, the
  one list that `unknown_archetype` and the composition rules read; the
  `contains:` qualifier convention is withdrawn. Loading a rule file now
  refuses an archetype pattern the list does not cover, a Tier 2 rule that
  assigns another tier, and a Tier 0 or 1 rule that does not exclude every
  Tier 2 condition, so a record a Tier 2 rule matches is in Tier 2 only for
  any rule file that loads. `rules/tier_model.yaml` is now version 0.2: it
  uses the new list and predicate and covers every version and
  specialisation of the family history archetype and the variant result
  cluster. A property test checks the implication and exclusion behind the
  Tier 2 check against what the conditions mean, over records whose
  archetype IDs sit on the edges of the patterns. Amendments to ADR-0015 and
  ADR-0016; SPEC sections 6 and 7 updated (#69).
- openEHR REST client `ehr_strata.openehr`: an async, typed `OpenEhrClient`
  for EHR, template, composition (canonical JSON and FLAT), revision history,
  single versions with their commit audit, contributions, AQL with paging,
  directory and, behind `item_tags_enabled`, the experimental composition
  tags; typed errors whose text is the method, the path template and the
  status, with the URL and EHRbase's message as attributes only; a timeout on
  every request; bounded retries for reads only; request logging without
  payloads. Tested against the EHRbase of the Compose stack. What EHRbase
  2.40.0 really answers is recorded in `docs/openehr-client.md`. Adds
  EHRbase's test template `minimal_observation` under
  `third_party/ehrbase/test-templates/`. ADR-0002 (feature notes), ADR-0004
  (validation), ADR-0008 (query, overlap, keyset paging, reconciliation), SPEC
  sections 4 and 7 and `docs/TEST_STRATEGY.md` are amended with what the
  client's tests found (#4).
- Integration workflow (`.github/workflows/integration.yml`, check
  `Integration tests`): on every pull request and push to `main` it starts
  the stack with `make up`, runs `make test-int`, prints the container state
  and logs on failure and uploads them as the artefact `compose-logs-<n>`
  (7 days), and always runs `make down`. No secret, read-only token, actions
  pinned by commit; `actions/upload-artifact` v7.0.2 is new. The runner is
  switched to Docker's containerd image store
  (`scripts/use_containerd_image_store.py`) and `scripts/pull_images.py`
  pulls every image by digest from Docker Hub, three attempts, then from
  `mirror.gcr.io`. Decisions and measurements are in ADR-0018 (#6).
- `ehr_strata.index.store.PostgresIndexStore`, the asyncpg implementation of
  `IndexStore` on the index schema: upserts in place with `INSERT ... ON
  CONFLICT DO UPDATE`, one row per tier, edges touching Tier 2 in
  `tier2.edges`, structured filters translated to parameterised SQL with
  magnitudes compared as double precision, the Tier 0 band as a literal so
  the partial HNSW index applies, and an order-independent fingerprint
  streamed from one snapshot. The Tier 2 scope is read from the database
  role's privileges, and a refusal by the database is raised as
  `TierAccessError`. Outside the protocol it adds `meta`, `update_meta`,
  `get_record` and `iter_records` for ingestion, retier and provenance. It
  passes the conformance suite in `tests/support`, run as real login roles
  in `strata_writer`, `strata_reader` and `strata_reader_t2`. Lexical
  queries are words joined with AND, never operators, and query and text
  are split into `[a-z0-9]+` as the reference store splits them. ADR-0017
  is amended with what still differs (#22).
- `ehr_strata.embed`: the record serialiser (`serialise`), the deterministic
  `HashingEmbedder` (`hashing-v1-256`) and `get_embedder`; the `Embedder`
  Protocol in `ehr_strata.contracts` with one contract suite for every
  backend. The serialised text leaves out `contained_archetypes`, like the
  other structural identifiers: the rules read them exactly, and as text they
  would only add tokens shared by every entry of the same shape (ADR-0006,
  "Serialised text"). New `model` test marker and `make test-model`; `make
  licences` checks an environment with every declared extra. The
  `Model2VecEmbedder` for `minishlab/potion-base-8M` at a pinned commit is in
  the code but inactive: its libraries are not declared, because `tqdm` is
  `MPL-2.0 AND MIT` and `numpy` names `0BSD`, `Zlib` and `CC0-1.0`, which
  ADR-0010 does not allow as it stands. Without them the registry refuses the
  backend and the model tests skip. What enabling it needs is under "Pending
  decision" in ADR-0006 (refs #21).
- Clinician overrides (`ehr_strata.tiers.overrides`): an override pins one
  entry, keyed on the composition's versioned object ID and the entry path,
  to a set of tiers, with author, time and reason. `assign` applies it last:
  its tiers and band replace the rules', `rules_fired` still names the rules
  that fired, and `override` carries the `OverrideRef`. Overrides are read
  from a YAML file under version control with `load_overrides` (safe loading,
  duplicate keys refused, every problem reported with the entry it is in);
  two overrides for the same entry are refused. An override that pins tier 2
  pins it alone, and an override never takes a record out of Tier 2
  (`OverrideConflictError`). An optional `archetype_id` guard refuses an
  override whose path now holds another kind of entry
  (`OverrideMismatchError`). Times must be ISO 8601 with an offset (numbers
  are refused) and IDs canonical UUIDs. The rule and override loaders share
  `ehr_strata.tiers._yaml`, which now also refuses a file whose aliases
  expand to more than 100,000 values, quickly; before, such a file hung both
  loaders. Decisions, including why ITEM_TAG is deferred, are in ADR-0019;
  SPEC sections 6, 7 and 9 updated (#18).
- Link source contract `ehr_strata.contracts.links`: the `LinkSource`
  Protocol of SPEC section 7, with `Edge` and `EdgeType` imported from the
  index contract; `SYMMETRIC_EDGE_TYPES`, the four edge types proposed in
  both directions, `DIRECTED_EDGE_TYPES`, the other five, and
  `HEREDITARY_EDGE_TYPES`, whose edges always have an end in Tier 2. A source is a pure function of the records it is given,
  their assignments and its own configuration; every edge names its source,
  joins two given and assigned records, carries non-blank evidence and does
  not depend on Tier 2 records unless an end is in Tier 2. The conformance
  suite `tests/support/link_source_suite.py` checks this for issues 28 to 30.
  Decisions are in ADR-0020; SPEC section 7 updated (#27).
- Retrieval contract `ehr_strata.contracts.retrieval`: `TimeWeighting`,
  `RetrievalRequest`, `ContextItem`, `LayeredContext` and the async
  `Retriever` Protocol of SPEC section 7, with `Scope`, `IndexVersion`
  (including the text search configuration), `EhrAccessError`,
  `IndexNotReadyError` and `plan_tiers`; filters, edges, provenance and
  tiers are the other contracts' own types. An item cannot be built without
  provenance, even through `model_copy`, carries the edges that reached it,
  and a result names every tier as searched, withheld or not requested, with
  no count for a withheld tier, and echoes the applied ablations. The
  conformance suite `tests/support/retriever_suite.py`, run against a
  tiered, a flat vector and a flat AQL fake, checks every retriever of
  issues 35 to 37: among others that a result without the Tier 2 scope, or
  without some EHRs, does not depend on the data it may not see, over every
  such scope (the requested EHR alone included), `max_tier`, `k_per_tier`,
  ablation and change of the time weighting or reference instant, on a
  corpus of three EHRs.
  Decisions are in ADR-0022; SPEC section 7 updated (#32).
- Link sources for composition context, FOLDER and ITEM_TAG in
  `ehr_strata.links`: `SameCompositionSource` links entries of one
  composition that are in different sets of tiers; `SameFolderSource` links
  compositions of one EHR filed in the same episode FOLDER, a direct
  sub-folder of the configured `episode_parent`, or below it;
  `folder_paths_by_composition` turns a directory read through the client into
  folder paths (names below the root joined by `/`, the form
  `get_directory(path=)` takes); `ItemTagSource` links entries of one EHR
  that carry the same tag key and value, with the tags read beforehand by
  `read_item_tags`, and with tags disabled proposes nothing and logs that
  once. All three pass the conformance suite; edge weights are configuration,
  never counts. `item_tag` edges cannot be rebuilt from the index alone. A
  folder whose name holds `/` (EHRbase accepts one) is left out of the folder
  paths with its sub-folders, so it cannot join an episode; EHRbase refuses
  sibling folders with the same name, and a test pins that. The conventions
  (folder path format, episode folders, "only across tiers", public evidence,
  literal tag target paths, the quadratic size of a group) are an amendment
  to ADR-0020 and a comment on `folder_paths` in SPEC section 7 (#29).
- `strata` command line with `strata templates upload` (standard-library
  `argparse`, no new dependency): uploads every OPT in
  `third_party/ckm/templates/` to EHRbase, idempotently; a template already
  there is compared after XML canonicalisation and reported as already present,
  a different template under the same ID is a conflict (exit status 1, nothing
  overwritten). `ehr_strata.data.templates` reads OPT 1.4 files (#5).
- `third_party/ckm/` with the CC BY-SA 4.0 licence, `ATTRIBUTION.md`, the two
  CKM IPS section templates (Problem List 1013.26.1363, Allergies and
  Intolerances 1013.26.1365) and `mirror_manifest.json`, an offline extract of
  the CKM mirror at `1801d13` written by `scripts/build_ckm_manifest.py`;
  tests check every archetype, revision and at-code of each OPT against it.
  The CKM IPS composition template is left out pending the owner's decision
  (ADR-0005 amendment) (#5).
- `docs/templates/TEMPLATE_SPEC.md`: the composition templates still to be
  built in Archetype Designer, with every archetype and path checked against
  the manifest (#5).
- CI hardening: the rules for every workflow refuse a `${{ }}` expression in
  a `run:` line unless it reads only `matrix`, `runner`, `strategy` or a
  fixed set of `github` values (`run_id`, `run_number`, `run_attempt`,
  `workflow`, `sha`, `event_name`); anything a contributor can set, such as
  `github.event.*` or `github.head_ref`, has to go through `env:`. The
  integration workflow test fixes the one command that writes to
  `compose-logs/`. `scripts/pull_images.py` gives every docker command a
  120 second time limit and has a test that an image without a digest fails
  `main()`. ADR-0018 records the limit, `docker/setup-docker-action` as a
  rejected candidate, and what the artefact of a forced failure contained
  (#74).
- Flattener (`ehr_strata.canonical.flatten`): one `CanonicalRecord` per ENTRY
  of a canonical JSON composition, whatever the SECTION nesting, read
  generically by RM class and by the `_type` of each data value, never by
  archetype or template. Entry paths are AQL paths with name predicates where
  node ids repeat and a `#<n>` ordinal where siblings also share a name
  (EHRbase 2.40.0 has no positional predicate); `record_id` is the lower-case
  hex sha256 of the versioned object ID and the entry path. Qualifier keys
  and the onset of a problem/diagnosis are read from places listed in
  `src/ehr_strata/canonical/extraction.yaml`, validated when loaded. Dates
  without offset and partial dates are completed as ADR-0015 proposed, the
  original kept as a text item. Whatever cannot be read is returned as a
  diagnostic and never raises; a property test feeds it random and damaged
  JSON. An integration test resolves every entry path by AQL on EHRbase and
  checks `record_id` from version 1 to 2. What decides Tier 2 fails closed:
  contained archetypes come from a scan of the whole entry that does not
  depend on the walk, and an entry whose subject or own archetype cannot be
  read gives no record; a property test runs damaged hereditary entries
  through the shipped tier rules. Decisions in ADR-0021, usage in
  `docs/flattener.md` (#16).
- Hereditary link sources in `ehr_strata.links.hereditary`:
  `FamilyHistoryLinkSource` (`condition_to_family_history`, a problem and a
  family history entry of the same EHR that carry the same code),
  `ConditionVariantLinkSource` (`condition_to_variant`, a problem whose MONDO
  code, or a code mapped to MONDO by a map given as data, is a GenCC condition
  of a catalogue variant's own row, the variant named by its catalogue `name`
  in the flattener's "Variant" text item (at0101) of the patient's own Tier 2
  result in the same EHR; one edge per GenCC submission row, identifiers only
  as evidence) and `RelativeLinkSource` (`patient_to_relative`, from the
  proband entries a relative link names to the relative's own Tier 2 records,
  only while every link of the pair has `disclosure_allowed` exactly `True`;
  anything malformed closes its link ID and pair, and an entry named by
  links to two relatives closes both). `RelativeLink` and
  `EntryRef` are new contracts in `ehr_strata.contracts`; the ADR-0012
  amendment records them, the variant naming convention (also referenced in
  `docs/templates/TEMPLATE_SPEC.md`) and the matching rules.
  `drug_to_variant` is not proposed: the catalogue names drugs only in
  free text (#30).
- Ingestion worker and change detection in `ehr_strata.ingest`:
  `read_changes` runs the ADR-0008 query over `VERSION` from `watermark -
  overlap` with keyset paging, `read_live_versions` lists live compositions
  for deletions, and `run_cycle` fetches, flattens, assigns, embeds and
  upserts changed compositions, removes deleted ones and records of entries
  that are gone, writes only what differs, and advances the watermark last.
  Only records whose text changed are embedded. A composition that fails at
  any step is withdrawn from every tier (fail closed), unless its stored
  records are known to be complete at the live version with current tiers,
  logged with its UID and a reason code, and retried every cycle until it is
  processed completely; one the flattener reads only in part is stored as far
  as it can be read. Before any write behind the watermark, the watermark is
  first moved back in `meta`, so a crash never leaves a composition withdrawn
  and outside the next window. Within a composition, writes that narrow a
  record's tiers come first (or the composition is withdrawn first when there
  are several), so a crash never leaves an old copy in a tier the new version
  excludes. The ADR-0008 amendment records the design and what only a rebuild
  brings back (#23).
- `RmLinkSource` (`rm_link` edges from RM LINKs whose EHR URI target, absolute
  or relative and with its path percent-decoded once, resolves to a given
  entry of the same EHR) and `SharedCodeSource` (`shared_code`
  edges between entries of one EHR in different tiers that carry the same
  terminology and code, with a configurable common-code stop list) in
  `ehr_strata.links`; conventions in an amendment to ADR-0020. An
  integration test pins that EHRbase 2.40.0 refuses unencoded entry paths in
  absolute LINK targets with 400 and stores encoded ones verbatim (#28).
- Time weighting of retrieval scores in `ehr_strata.retrieval.scoring`:
  recency as exponential decay from `as_of`, primacy as exponential decay
  from the earliest entry of an explicitly passed candidate set, a neutral
  weight of one half for undated entries, entries after `as_of` clamped to
  it, and a multiplicative time factor in `(0, 1]` that is exactly 1 with
  both weights zero. Instants are compared and subtracted as instants, so
  offsets and daylight saving folds of one zone weigh correctly. One
  candidate set per searched tier, within the scope and before the
  `k_per_tier` cut-off. Pure functions with unit and property tests.
  Decisions are in ADR-0022, section "Time weighting" (#34).
- Structured filters for retrieval in `ehr_strata.retrieval.filters`:
  `filtered_query` builds the `TierQuery` that carries a request's filters,
  `check_filters` refuses a filter that compares a string containing NUL
  or a lone surrogate (the database can hold neither, so it could never
  match) with `FilterValueError`, `compared_fields` and `compared_strings`
  list the values a filter sends as parameters and `matches_all` is the
  reference meaning of a tuple of filters. The SQL stays the index store's own translation; tests on the
  real database show that it selects exactly what the contract selects over
  a grid of more than 4,400 filters (one quantity per predicate, numbers as
  doubles, exact units strings, inclusive `between`, `time_from` inclusive
  and `time_to` exclusive as instants in any session time zone, undated
  records), that hostile strings leave the statement
  byte-identical and change nothing, and that a filtered search below Tier
  2 never depends on Tier 2 rows. Recorded in an amendment to ADR-0022
  (#33).
- The index store, and the in-memory reference, refuse a tier that is not one
  of the ints 0, 1 and 2 with `ValueError` before anything is read (`-1` no
  longer reaches Tier 2 by negative indexing), raise `TierAccessError` for
  Tier 2 without the scope on every route, and refuse NUL and lone surrogates
  in compared strings, record IDs and edge types with `ValueError`; the
  conformance suite checks both stores. Recorded in an amendment to ADR-0017
  (#94).
- `resolve_entry`, `fetch_entry`, `parse_entry_path` and `entry_nodes` in
  `ehr_strata.canonical`: the one supported way to read an entry back by its
  entry path, with `#<n>` counted in canonical JSON document order and named
  errors for malformed, ambiguous and unmatched paths. EHRbase 2.40.0 returns
  AQL rows of repeated siblings in heap order, so the round-trip test no
  longer picks the n-th AQL row; it checks the row set and resolves the
  entry, and pins that `ORDER BY` on an entry path is not document order.
  The resolver does no tier filtering and also returns entries without a
  record; callers check tier and scope first. Ordinals have at most 18 digits.
  Recorded in an amendment to ADR-0021 and in `docs/openehr-client.md` (#95).
- The link builder (`ehr_strata.links.builder`): every link source runs in the
  ingestion cycle (`run_linked_cycle`), after the record writes and before the
  watermark, with its settings as data (`LinkConfig`); edges into Tier 2 are
  stored with Tier 2, and relative links are closed by default. A group with
  more members outside Tier 2 than `LinkConfig.max_group_size` (default 64,
  provisional until #86) gives no edge; one over the bound only with its
  Tier 2 members keeps the edges between the others. Oversized groups are
  skipped in linear work, counted, and logged at WARNING with counts only. An
  edge that breaks the source contract raises `LinkSourceError` and fails the
  cycle with the watermark held; blank evidence, and a hereditary edge whose
  Tier 2 end is also in another tier, are refused and counted. With an edge
  hook the worker removes deleted compositions after the edges, also when
  the hook raises; the builder recomputes the EHRs of a failed update in its
  next one. The link report's counts depend on Tier 2 and are for the Tier 2
  scope only. The asyncpg store gains `iter_edges`,
  with its arguments checked before the pool (scope first); golden edge tests
  on synthetic patients, and an integration test pinning that EHRbase 2.40.0
  refuses `CONTAINS FOLDER`. Recorded in amendments to ADR-0008, ADR-0017
  and ADR-0020 (#31).
- Flat vector mode, `ehr_strata.retrieval.flat_vector.FlatVectorRetriever`: one
  nearest-neighbour search per searched tier, Tier 2 only through a store with
  the Tier 2 scope, the lists merged by distance (score = negative cosine
  distance), at most `k_per_tier` per tier, the index's embedder enforced
  (`EmbedderMismatchError`), past-band records only with a filter or primacy,
  look-ups of a page run concurrently; passes the retriever conformance suite
  in memory and on PostgreSQL. ADR-0022 amended (#35).
- Flat AQL mode, `ehr_strata.retrieval.flat_aql.FlatAqlRetriever`: the
  baseline against EHRbase alone. Two AQL queries
  (`ehr_strata.retrieval.aql_library`, chosen by the archetype filter) read
  the requested EHR's compositions with EHR ID, UID and commit time, each
  row checked against the requested EHR and the composition's own UID; each
  is flattened (entry paths in document order), tiered with the rule file
  and overrides at the request's or the configured `as_of`, filtered on the
  flattened values (numbers as numbers), matched to the question by shared
  words, and listed newest first, at most `k_per_tier` per tier. An archetype
  filter EHRbase would answer 400 reads nothing and gives an empty result. A
  composition with an override that cannot be applied gives no item at all,
  for every caller, with one warning naming its version UID and the error
  class (as the ingestion worker withholds it). No index is read; Tier 2
  records are dropped before their text is built for a caller without the
  scope. Passes the conformance suite in memory and on EHRbase 2.40.0, also
  with the index database stopped. ADR-0022 amended; new AQL facts, among
  them which archetype node ids AQL takes, in `docs/openehr-client.md`
  (#36).
- The 2020 IPS draft composition template (CKM 1013.26.376, root
  `COMPOSITION.health_summary.v1`) in `third_party/ckm/templates/`, uploaded
  by `strata templates upload` with the two section templates. 11 of its 40
  archetypes are superseded or withdrawn in the CKM mirror; each is recorded
  with the last mirror commit that held it, and the at-code drift is recorded
  exactly (ADR-0024). Integration tests commit a synthetic composition with
  entries inside its SECTIONs to EHRbase 2.40.0 and pin the paths EHRbase
  reports (`templates/README.md`) (#5).
- Licence policy amended (ADR-0010, 2026-12-14, #26): `tqdm` (MPL-2.0 AND
  MIT) is a runtime exception limited to the optional `model2vec` extra, and
  0BSD, Zlib and CC0-1.0 are permissive. `scripts/check_licences.py` reads a
  new `[[runtime_exception]]` table and refuses such a distribution when it is
  reached from the core dependencies or another extra. No dependency added.
- Sibling-dependent entry paths accepted as a documented residual of tier
  access (#105): ADR-0021 amended, stated in SPEC section 8 and required in
  the evaluation protocol's threat notes (#46).
- Evaluation file formats in `ehr_strata.contracts.eval`: question sets with split, cohort and content hash (pilot runs on development questions only), hashed ground truth by generator ID resolved through the manifest, metric definitions, run files with provenance, protocol and a Tier 2 mark, ratings CSV with "not rated" as a status, `results.csv`, and pilot versus final reports. ADR-0023, `docs/eval/FORMATS.md` (#45).
- Tiered mode, `ehr_strata.retrieval.tiered.TieredRetriever`: entry at Tier 0,
  band `current` only, by a dense and a lexical search under the request's
  filters fused by reciprocal rank fusion (`ehr_strata.retrieval.fusion`;
  weighted fusion behind `FusionConfig`), then expansion along stored edges
  into Tier 1 and Tier 2 with one batched `neighbours` call per hop, bounded
  by hops, fan-out per source and edge type, and candidates per tier
  (`TieredConfig`). An expanded item's relevance is its best source's
  relevance times the edge weight times a decay; every tier is time weighted
  within its own candidate set. Edges into other EHRs are not followed;
  `patient_to_relative` edges are closed by default and, when opened, reach
  only EHRs in the scope. `no_links`, `no_time` and `no_tier2` each switch off
  exactly their part. Passes the conformance suite in memory and on
  PostgreSQL, with relative edges closed and open; tested on edges built by
  the link builder from compositions on EHRbase. ADR-0022 amended (#37).
