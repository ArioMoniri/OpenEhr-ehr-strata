# Changelog

All notable changes to this project are recorded here. The format follows
Keep a Changelog; the project has not made a release yet.

## Unreleased

### Added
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
- `ehr_strata.embed`: the record serialiser (`serialise`), the deterministic
  `HashingEmbedder` (`hashing-v1-256`), the `Model2VecEmbedder` for
  `minishlab/potion-base-8M` at a pinned commit, and `get_embedder`; the
  `Embedder` Protocol in `ehr_strata.contracts` with one contract suite for
  every backend. New `model` test marker and `make test-model`; `make
  licences` checks an environment with every declared extra. The `model2vec`
  extra itself is not declared yet:
  its dependency `tqdm` is MPL-2.0, which ADR-0010 does not allow at runtime.
  The model pin and that finding are in ADR-0006 (#21).
