# ehr-strata

A tiered context index over openEHR records. It sits on top of an openEHR
clinical data repository (EHRbase), organises each patient's entries into three
linked tiers (Tier 0 acute, Tier 1 chronic, Tier 2 hereditary) and returns them
in the order a clinician reads a record. It is a fellowship project for openEHR
International.

**Status: in development (December 2026).** Ingestion, the tier model, the
per-tier index, cross-tier links and all three retrieval modes are built and
tested against a real EHRbase, with synthetic cohorts, a question generator,
metrics and an evaluation harness. Two **pilots** have been run on development
questions (below); the evaluation itself has not been run. Nothing here is
ready for clinical use.

## Results so far

These are engineering results: what is built and how it was verified, not
evaluation findings. Measured on `main` at `f7f212d` (2026-12-14).

| Check | Result |
|---|---|
| Lint, format | clean |
| Type check (`mypy --strict`) | no issues in 60 source files |
| Unit, contract and property tests | 3,587 passed |
| Integration tests against EHRbase 2.40.0 (no mocks) | 432 passed, none skipped |
| Licence check | 42 distributions pass, 2 by recorded exceptions (ADR-0010) |

What works:

- **Ingestion.** A worker reads compositions through the openEHR REST API and
  AQL, assigns tiers from `rules/tier_model.yaml` and writes one index schema
  per tier. A failed or interrupted cycle withdraws records rather than show
  them in the wrong tier; the index can be dropped and rebuilt from EHRbase.
- **Tier model 0.3.** Tier 1 is assigned from entries (adverse reaction risk,
  medication summary, indefinite medication orders, problems qualified Chronic
  or Ongoing), since CKM templates fix the composition category to `event`
  (#111). Owner-approved; clinical review by the supervisor is open.
- **Cross-tier links.** A link builder joins records across tiers by shared
  codes, folders, compositions and family relationships.
- **Retrieval.** Three modes behind one contract: two flat baselines (vector
  search, and AQL) and the tiered mode, which enters at current Tier 0
  records by fused vector and text search (reciprocal rank fusion) and follows
  stored links into Tier 1 and then Tier 2. Every returned item carries its
  composition UID and path.
- **Tier 2 access control.** Tier 2 has its own index and database role; it is
  read only by callers with the Tier 2 scope, and links into a relative's
  record are closed by default.
- **Evaluation formats.** Question sets, ground truth, run files, ratings and
  results are hashed so later edits show. A pilot runs on development
  questions only and cannot be relabelled as final. Metrics (precision,
  recall, nDCG, MRR, latency percentiles, bootstrap confidence intervals) are
  defined in [`docs/eval/FORMATS.md`](docs/eval/FORMATS.md).
- **Templates.** The CKM International Patient Summary draft (2020) uploads to
  EHRbase, and entries inside its sections commit and read back.

Measured performance (local stack, tiered mode, all tiers in scope):

| Corpus | Results per tier | Store calls | Time per search |
|---|---|---|---|
| Standard test corpus | 10 | 13 | 8.9 ms |
| One synthetic EHR, 960 records | 10 | 28 | 35 ms |
| One synthetic EHR, 960 records | 100 | 208 | 148 ms |

Link building over 1,000 records: 2.4 s and 10 MB, down from 184 s and 3.4 GB
before groups were bounded (#31).

## Pilot results (preliminary, development questions only)

### Pilot 2 (pilot-2, IPS-draft cohort `ci50`, 50 development questions)

One run under [`docs/eval/PILOT_PROTOCOL.md`](docs/eval/PILOT_PROTOCOL.md)
(pilot-2), on the 50-patient synthetic cohort `ci50` and its 50 development
questions, k = 30. This is a pilot, not the evaluation; nothing was tuned and
the run was not repeated. Full detail and limitations:
[`docs/eval/PILOT_RESULTS.md`](docs/eval/PILOT_RESULTS.md).

| Arm | Ablation | Recall@30 | nDCG@30 | MRR | p50 ms |
|---|---|---|---|---|---|
| tiered | none | 0.420 | 0.360 | 0.373 | 8.1 |
| tiered | no_links | 0.420 | 0.360 | 0.373 | 6.9 |
| tiered | no_time | 0.420 | 0.382 | 0.403 | 8.4 |
| tiered | no_tier2 | 0.420 | 0.360 | 0.373 | 7.2 |
| flat_vector | none | 0.500 | 0.437 | 0.450 | 9.8 |
| flat_aql | none | 0.520 | 0.396 | 0.355 | 15.7 |

The tiered mode scores **below both baselines** in this pilot, and links and
Tier 2 make no measurable difference. The likely reasons are the test bed, not
yet the design: the embedder is a word-hashing stand-in rather than a semantic
model, the only committable template (the 2020 IPS draft) puts only allergies
in Tier 1 and 8 records in Tier 2, and it forces filler entries into records.

### Pilot 3 (pilot-3, project-template cohort `ci50-v2`, 73 development questions)

A second pilot on a richer cohort: a project template generated from current
CKM archetypes (ADR-0026), no filler, and real content in every tier
(Tier 0: 384 records, Tier 1: 184, Tier 2: 24; 36 condition-to-variant and 5
patient-to-relative links). Run once under
[`docs/eval/PILOT_PROTOCOL_3.md`](docs/eval/PILOT_PROTOCOL_3.md); details in
[`docs/eval/PILOT_RESULTS_3.md`](docs/eval/PILOT_RESULTS_3.md).

| Arm | Ablation | Recall@30 | nDCG@30 | MRR | p50 ms |
|---|---|---|---|---|---|
| tiered | none | 0.288 | 0.272 | 0.301 | 12.0 |
| tiered | no_links | 0.288 | 0.272 | 0.301 | 7.6 |
| tiered | no_time | 0.288 | 0.297 | 0.329 | 10.2 |
| tiered | no_tier2 | 0.288 | 0.272 | 0.301 | 7.1 |
| flat_vector | none | 0.466 | 0.451 | 0.473 | 14.2 |
| flat_aql | none | 0.671 | 0.635 | 0.623 | 18.4 |

**Main finding: a design gap in linking, not a code defect.** The tiered mode
returned no Tier 1 or Tier 2 item at all. Retrieval enters only at a patient's
current Tier 0 records (the recent episode), and none of the link types in
ADR-0020 joins that episode to the same patient's chronic history or genetic
records: same-composition links stay inside one composition, the acute and
chronic entries carry no shared codes, and same-folder links are off. In 0 of
50 patients is there a path from a current acute record into Tier 1 or 2. An
independent reviewer confirmed this from the stored edges. The no_links and
no_tier2 ablations are therefore no-ops in both pilots. The proposed fix (link
a patient's current acute records to their own Tier 1 and Tier 2 records) needs
a decision record and a new pilot before any claim is made.

## Known limits and performance work needed

| Item | Effect | Issue |
|---|---|---|
| One record look-up per returned item | Dominates search time (200 of 208 calls at 100 per tier); a batched look-up is needed | #103 |
| Vector index (HNSW) recall not yet measured | Flat vector search may miss records at scale | #103 |
| A record only in Tier 0's past band is never returned | Lower recall for older acute events | #102 |
| Link groups above `max_group_size` (64) get no group edges | Recall depends on a provisional bound | #86 |
| No AQL-ordered baseline, no archetype fallback | One baseline arm missing from the comparison | #108 |
| Entry paths can show that a hidden Tier 2 sibling exists | Accepted residual; listed in the protocol's threat notes | #105 |
| Hashing embedder, not a semantic model | Vector results do not reflect semantic retrieval | ADR-0006 |
| Tiered entry reaches no Tier 1 or Tier 2 record: no link joins a current acute record to the same patient's history | Tiered retrieval cannot use its tiers on the v2 cohort | pilot-3 |
| `family_history.v2` is unpublished on CKM; at0101 carries ClinVar's label, not genomic HGVS | Synthetic test bed only | ADR-0012, ADR-0026 |
| No Synthea data | Cohorts come from the project builder | #10, #14 |
| IPS draft template states no licence; 11 of its archetypes are superseded in CKM | Licence to confirm with the openEHR Foundation | #5 |

Next: decide the tiered-mode link fix (a decision record and pilot-4 on the
same development questions), then the semantic embedder (GPU). The full
evaluation needs supervisor sign-off of the protocol (#46).

Slide-ready summary: [`docs/presentation/RESULTS.md`](docs/presentation/RESULTS.md).

## Scope and non-goals

- In scope: a tier model written as data, a derived index that can be dropped
  and rebuilt from EHRbase through the openEHR REST API and AQL, retrieval
  behind a REST service and an MCP server, and an evaluation harness.
- Retrieval support only: no diagnosis, no treatment recommendation and no
  decision-support logic.
- Not a clinical data repository and not a production deployment.
- Every returned item carries its composition UID and the path within it.

The full specification is in [`docs/SPEC.md`](docs/SPEC.md); decisions are
recorded in [`docs/adr/`](docs/adr/).

## Data

No real patient data is used, including de-identified real datasets. All data
in this project is synthetic.

## Development

Requirements: Python 3.12 or later, [uv](https://docs.astral.sh/uv/) and make.

```bash
make setup      # install the locked dependencies into .venv
make lint       # ruff check, ruff format --check, skip-marker check
make typecheck  # mypy --strict src
make test       # unit, contract and property tests (no services)
```

Or in one go: `make setup lint typecheck test`. `make format` applies
formatting and safe lint fixes.

Every dependency is pinned to an exact version in `pyproject.toml` and locked
in `uv.lock`. A skipped or expected-to-fail test must name an issue (`#123`) in
its reason; `scripts/check_skips.py` enforces this as part of `make lint`.

## Running the stack

Requirements: Docker with the Compose plugin, in addition to the above.

```bash
make up         # docker compose up -d --wait: returns when all services are healthy
make test-int   # integration tests against the running stack
make down       # docker compose down -v: stops the stack and deletes its volumes
```

The stack is EHRbase 2.40.0 with its PostgreSQL 16 database, and a
PostgreSQL 18 database with pgvector for the index. EHRbase is published on
`127.0.0.1:8080` (context path `/ehrbase`) and the index database on
`127.0.0.1:5433`. To change ports or the development passwords, copy
`.env.example` to `.env`; `make up` and `make test-int` both read it, and a
variable set in the shell wins over the file. `make test-int` fails, rather
than skips, when the stack is not running.

The stack runs EHRbase without authentication and with placeholder passwords.
It is for local development with synthetic data only.

## Continuous integration

Two workflows run on every pull request and on every push to `main`. Both use
a read-only token, no secret, and actions pinned by commit.

| Workflow | Checks | What they run |
|---|---|---|
| `.github/workflows/ci.yml` | `Lint`, `Type check`, `Unit tests (Python 3.12)`, `Unit tests (Python 3.13)`, `Unit tests (Python 3.14)`, `Licence check` | `make lint`, `make typecheck`, `make test`, `make licences` |
| `.github/workflows/integration.yml` | `Integration tests` | `make up`, `make test-int`, `make down` |

The integration job starts the stack from `compose.yaml` exactly as
`make up` does locally and waits for the health checks. Tests marked
`source_data`, and tests that need a downloaded model, are not part of it.
When the job fails, the state of the containers and their logs are in the job
log, and the logs are attached to the run as the artefact `compose-logs-<n>`
for 7 days.

The seven check names above are the ones branch protection on `main` requires.
A job that is renamed has to be renamed there as well.

### Pulling the images without an account

Docker Hub limits anonymous pulls per IP address. `scripts/pull_images.py`
fetches the images of `compose.yaml` without an account: Docker Hub first,
three attempts with pauses of 5 and 15 seconds, then the same digest from
`mirror.gcr.io`, Google's pull-through cache of Docker Hub. Every image is
pinned by digest and the mirror is asked for the digest, so Docker verifies
the content whichever registry serves it. The integration job runs the script
before `make up`.

The fallback needs Docker's containerd image store. In the classic image store
(storage driver `overlay2`, which the hosted runner's Docker Engine 28 uses)
an image pulled from the mirror and tagged with its Docker Hub name does not
resolve as `name:tag@digest`; the script then stops with an error instead of
letting `make up` go back to Docker Hub. `docker info` shows `driver-type
io.containerd.snapshotter.v1` when the containerd image store is in use. The
integration job switches the runner to it with
`scripts/use_containerd_image_store.py`, which turns on the
`containerd-snapshotter` feature in `/etc/docker/daemon.json` and keeps every
other setting.

On a machine that is rate limited and uses the containerd image store:

```bash
uv run --frozen python scripts/pull_images.py --mirror-first
make up
```

The decisions, the pins and the measurements are in
[ADR-0018](docs/adr/0018-ci-integration-job.md).

## Licence

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
