# ehr-strata

A tiered context index over openEHR (EHRbase): Tier 0 acute, Tier 1 chronic,
Tier 2 hereditary. Fellowship project for openEHR International, Apache-2.0.
Read `docs/SPEC.md` first; decisions are in `docs/adr/`.

## Commands
```bash
make setup        # uv sync --frozen
make lint         # ruff check, ruff format --check
make typecheck    # mypy --strict src
make test         # unit, contract and property tests (no services)
make up           # docker compose up -d --wait
make test-int     # integration and golden tests against the running stack
make smoke        # end-to-end smoke test
make eval-smoke   # 50-patient evaluation smoke run
make licences     # dependency licence check
make down         # docker compose down -v
```
(The Makefile is created by the repository-skeleton issue.)

## Rules that never bend
1. EHRbase is the single source of truth. The index is derived through the
   openEHR REST API and AQL and can be dropped and rebuilt at any time.
2. Every item returned carries the composition UID and the path within it.
3. No real patient data, ever, including de-identified real datasets.
   Synthetic data only.
4. Retrieval support only: no diagnosis, no treatment recommendation, no
   decision-support logic.
5. Numeric values stay structured and are compared as numbers.
6. Tier 2 lives in its own index and is never merged into a shared one unless
   `index.merge_tier2` is set. Tier-level access control is part of the design.
7. Clean-room build with permissively licensed dependencies; every
   third-party source is recorded in `NOTICE`. See ADR-0010 for exceptions.
8. Every version is pinned, after checking the current stable release and its
   changelog. The reason goes in `docs/adr/`.
9. Never push to the default branch; merge through pull requests only. Do not
   change repository visibility, publish a package or release, or add
   collaborators without asking. Everything pushed is public: no secrets.
10. If the brief or the spec turns out to be wrong or impossible, stop and say
    so. Do not quietly build something else.

Also: verify every archetype ID, version and path against the CKM mirror
before using it. Never invent a path, a code or an HGVS string.

## Conventions
- Python 3.12+, package `ehr_strata` under `src/`, tests under `tests/`
  mirroring the package layout. CLI entry point `strata`.
- Test first. The first commit on a branch is a failing test. Never weaken or
  delete a test to make it pass.
- One issue per branch (`issue-<n>-<slug>`) and per pull request; squash
  merge; the pull request body closes the issue.
- The contracts in `docs/SPEC.md` section 7 change only with an ADR.
- Tier rules are data in `rules/tier_model.yaml`, never code.
- CKM-derived files go in `third_party/ckm/` (CC BY-SA 4.0), nowhere else.
- Generated cohorts are not committed; seeds and recipes are.
- Update `CHANGELOG.md` in every pull request.
- Definition of Done: `docs/DEFINITION_OF_DONE.md`.

## Working with subagents
The orchestrator keeps the spec, the backlog and the integration branch. Each
subagent gets one issue, its acceptance criteria, the files it owns, the
contracts it must honour and the Definition of Done, and works in its own git
worktree. It opens a pull request and reports; it does not merge. A different
agent reviews. At most four issues run at once, and never two that own the
same file. After each parallel group merges, the full suite runs before the
next group starts.
