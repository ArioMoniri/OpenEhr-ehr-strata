# Test strategy

## Principles
- Red, green, refactor on every issue. The first commit on a branch is a
  failing test that states the acceptance criterion, and it must fail for the
  right reason (an assertion, not an import error).
- A test is never weakened or deleted to make it pass. If a test is wrong, the
  pull request says why.
- Integration tests talk to a real EHRbase. The openEHR REST API is never
  mocked.

## Levels

| Level | What | Runs against | Marker | When |
|---|---|---|---|---|
| Unit | Pure logic: tier rules, flattener, serialiser, link sources, time weighting, fusion, metrics | Nothing external; hashing embedder | (default) | Every commit, CI |
| Contract | Each interface in `docs/SPEC.md` section 7: model schemas, Protocol conformance, OpenAPI and MCP tool schemas, file formats | Nothing external | `contract` | Every commit, CI |
| Property | Mendelian inheritance; `assign` is pure and total; rebuild equals incremental; every returned item resolves to a live composition UID; score monotonicity of time weighting | Unit or integration as needed | `property` | CI |
| Integration | openEHR client, template upload, loader, ingestion, change detection, index store, tier role isolation | EHRbase 2.40.0, PostgreSQL 16, PostgreSQL 18 with pgvector, started by Compose | `integration` | CI on every pull request |
| Golden | The ten fixture patients: expected tier membership, expected edges, expected top results per question | Full stack | `golden` | CI on every pull request |
| Smoke | `docker compose up`, sample cohort, one request through REST and one through MCP | Full stack | `smoke` | CI |
| Evaluation smoke | 50-patient cohort, all modes and ablations, checks the harness runs and the result schema is valid; no score thresholds | Full stack | `eval_smoke` | CI |

## What runs against a real EHRbase
Everything that touches the CDR: the openEHR client, template upload, the
composition builders (their output is checked against the web template and
then committed to EHRbase; the commit alone is not sufficient, because
EHRbase 2.40.0 stores some wrong data value types, see ADR-0004), the loader,
ingestion and change detection, the flat AQL mode, provenance resolution, and
the golden tests. The stack is started once per test session by the Compose
file used for the product, so tests and the shipped stack cannot drift apart.
Each test module gets fresh EHRs; tests never share an EHR.

## Fixtures
- **Ten hand-written patients** in `fixtures/patients/*.yaml`, each built to
  exercise one rule or edge case: acute flare of a chronic disease; resolved
  problem; inherited risk relevant to a current drug; conflicting entries;
  empty record; unknown archetype; a relative's entry; a trio; an old event
  with no recent activity; a clinician override.
- Each has golden files: `expected_tiers.yaml`, `expected_edges.yaml`,
  `expected_top.yaml`. Golden files key on stable fixture IDs, which the
  loader's manifest maps to composition UIDs.
- Golden files are changed only by hand, with the reason in the pull request.
  There is no "update goldens" switch.

## Determinism
- The embedder in unit, contract and golden tests is the hashing embedder, so
  results do not depend on a model download or on floating-point differences
  between machines.
- All generators take a seed and a reference instant. No test reads the clock.
- HNSW is approximate. Golden tests run with exact search
  (`enable_indexscan = off` for the query) and a separate integration test
  checks that the HNSW index is used and its recall against exact search stays
  above a stated bound.

## Coverage
Line and branch coverage of at least 90% for the pure packages
(`canonical`, `tiers`, `links`, `retrieval.scoring`, `eval.metrics`) and 80%
overall, enforced in CI. Coverage is a floor, not a goal; acceptance criteria
decide what is tested.

## Flaky tests
- A test that fails without a code change is treated as a defect. It gets an
  issue the same day.
- No automatic retries in CI. A quarantined test carries
  `@pytest.mark.skip(reason="flaky, issue #N")`; a skip without an issue
  number fails the lint step.
- The usual cause is waiting on a service. Tests wait on health endpoints and
  on observable state with a timeout, never on a fixed sleep.

## Evaluation is not testing
The evaluation questions are never used as tests or for tuning. Development
uses a separate development set. The evaluation set has about 100 generated
questions, of which 30 go to the clinician raters (agreed 2026-12-13). See the
evaluation protocol (issue E2).
