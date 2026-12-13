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
- `ehr_strata.embed`: the record serialiser (`serialise`), the deterministic
  `HashingEmbedder` (`hashing-v1-256`), the `Model2VecEmbedder` for
  `minishlab/potion-base-8M` at a pinned commit, and `get_embedder`; the
  `Embedder` Protocol in `ehr_strata.contracts` with one contract suite for
  every backend. New `model` test marker and `make test-model`; `make setup`
  installs every extra. The `model2vec` extra itself is not declared yet:
  its dependency `tqdm` is MPL-2.0, which ADR-0010 does not allow at runtime.
  The model pin and that finding are in ADR-0006 (#21).
