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
- Variant catalogue: 43 variant definitions selected from ClinVar by
  `config/variant_selection.toml`, with the mode of inheritance joined from
  GenCC, a typed loader (`ehr_strata.data.variants.load_catalogue`), the build
  script `scripts/build_variant_catalogue.py` and a provenance record with the
  checksum of every source line (#11).
