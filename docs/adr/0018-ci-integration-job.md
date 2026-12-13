# ADR-0018: CI integration job, image pulls without an account, and its pins

## Problem
Issue #6 asks for a CI job that starts the Compose stack from `compose.yaml`,
waits on the health checks, runs `make test-int`, uploads the service logs on
failure, and blocks merging when it is red. Three things needed deciding:
how the job gets the images without a Docker Hub account or a secret (so it
also runs on a pull request from a fork), whether to cache them, and which
versions to pin (CLAUDE.md rule 8).

## Decision

### The job
`.github/workflows/integration.yml`, one job named `Integration tests`, on
`ubuntu-24.04`, `permissions: contents: read`, 20 minute timeout. Steps:
`make setup`; switch Docker to the containerd image store; check that it is in
use; `scripts/pull_images.py`; `make up` (that is `docker compose up -d
--wait` on the product's own `compose.yaml`, which returns when every health
check passes); `make test-int`. On failure: `docker compose ps --all`, the
service logs in the job log, and the same logs written to `compose-logs/` and
uploaded as the artefact `compose-logs-<run attempt>`, kept 7 days. `make
down` (which removes the volumes) always runs last. No service containers, no
second Compose file, no `continue-on-error`, no secret, no registry login.

### Pulling without an account
Docker Hub limits anonymous pulls per IP address and hosted runners share
addresses. `scripts/pull_images.py` reads the images from `docker compose
config --images` and, for each one not already present:

1. pulls `name:tag@digest` from Docker Hub, three attempts, with pauses of 5
   and 15 seconds;
2. then pulls `mirror.gcr.io/<path>@digest` (Google's pull-through cache of
   Docker Hub), tags it `name:tag` and checks that `name:tag@digest` now
   resolves; if it does not, the script fails rather than let `make up` go
   back to Docker Hub.

The mirror is only ever asked for a digest, never a tag, and Docker checks
the content against the digest it asked for, so the mirror cannot substitute
an image; trust is not widened. An image outside Docker Hub gets no fallback.
`--mirror-first` reverses the order for a machine known to be rate limited.
An image that `docker compose config --images` lists without a tag and a
digest makes the script fail before anything is pulled.

Every docker command the script runs has a time limit of 120 seconds
(`COMMAND_TIMEOUT_SECONDS`); a command that reaches it is killed and counts as
a failed attempt, so a pull that hangs is retried and then goes to the mirror
instead of using up the job's 20 minutes. The number: in the 17 Integration
runs on hosted runners up to 2026-12-13 (run 49111806829 to run 49119492951),
a cold pull of the EHRbase image took between 2.2 and 5.4 seconds, and the
slowest cold pull of any of the three images took 6.5 seconds (PostgreSQL 16,
run 49111806829). 120 seconds is about twenty times the slowest of these, so
a slow registry still finishes, while one hung command costs two minutes and
not the whole job. The job's `timeout-minutes` remains the outer bound: if
every command hung, the limit per command alone would not stop the job in
time.

### Containerd image store on the runner
The job turns on Docker's `containerd-snapshotter` feature
(`scripts/use_containerd_image_store.py`, which keeps every other setting in
`/etc/docker/daemon.json`) and restarts Docker before pulling, then fails if
`docker info` does not report `io.containerd.snapshotter`.

Reason, observed on a hosted runner (Docker Engine 28.0.4, storage driver
`overlay2`; Integration run 49111939727, commit 680f31c, 2026-12-13, with
`--mirror-first` as a temporary experiment): all three mirror pulls succeeded, but after tagging,
`name:tag@digest` did not resolve for any of them. The classic image store
records a repository digest per registry, so a digest pulled from
`mirror.gcr.io` is not known under `docker.io/...`. Docker Compose would then
have pulled from Docker Hub again, so the fallback could not have worked on a
hosted runner. In the containerd image store an image is found by its target
digest and repository name, and the tag is enough. With the store switched
(Integration run 49112521330, commit c18d133, same day, still
`--mirror-first`): all three images came from `mirror.gcr.io` and `make up`
pulled nothing. The developer machine this was built on (Docker Engine
29.9.3) already uses the containerd image store.

### No image cache
The images are pulled on every run, not saved with `actions/cache`. Measured
on hosted runners on 2026-12-13, for the three pinned images:

| Run | Source | Pull time |
|---|---|---|
| 49111806829 (commit b4561bd), classic store | Docker Hub | 6.5 s + 4.8 s + 3.0 s = 14.4 s |
| 49112521330 (commit c18d133), containerd store | mirror.gcr.io | 4.2 s + 4.0 s + 3.5 s = 11.9 s |

The whole job took 55 s and 57 s in those runs. Switching the store and
restarting Docker took under 6 s. A cache would have to save and restore
about 1.9 GB (the three images as `docker image ls` reports them on the
developer machine) through the Actions cache and would count against
the repository's cache quota, for at most the 12 to 15 seconds above; that
was not measured, because the saving it could bring is too small to matter.
If Docker Hub rate limits become frequent, the mirror is the fallback, not a
cache.

### What the artefact contains
Checked with one forced failure on 2026-12-13: a temporary commit (588a6a4,
pull request #79, reverted in the next commit) added an integration test that
always fails. In Integration run 49120373665 only `make test-int` failed
(1 failed, 261 passed); the six `ci.yml` checks passed. The steps after it ran
as intended: container state, service logs, the write to `compose-logs/`, the
upload and `make down`. The run had one artefact, `compose-logs-1`, 53,907
bytes as a zip, kept until 2026-12-20. Downloaded through the REST API and
listed by name, the zip held exactly one file, `services.log` (474,350 bytes
uncompressed), the output of `docker compose logs`: no volume, no workspace
file, nothing else.

### What the job does not run
Tests marked `source_data` and anything that needs a downloaded model are not
run; they need large downloads and have their own make targets.

### Branch protection
The required checks on `main` are `Lint`, `Type check`, `Unit tests (Python
3.12)`, `Unit tests (Python 3.13)`, `Unit tests (Python 3.14)`, `Licence
check` (`ci.yml`) and `Integration tests` (`integration.yml`).
`tests/unit/test_integration_workflow.py` fixes these job names so that a
rename cannot silently drop a required check. Branch protection itself is a
repository setting, applied by the repository owner.

## Pins
Checked on 2026-12-13.

| Item | Pin | Source |
|---|---|---|
| Runner image | `ubuntu-24.04` | same as `ci.yml` |
| `actions/checkout` | v7.0.1, `3d3c42e5aac5ba805825da76410c181273ba90b1` | same as `ci.yml`; `git ls-remote https://github.com/actions/checkout refs/tags/v7.0.1` |
| `astral-sh/setup-uv` | v10.4.2, `36300bab3f61b84e19f32b6bd26b7897f3c7e951` | same as `ci.yml`; `git ls-remote https://github.com/astral-sh/setup-uv refs/tags/v10.4.2` |
| uv | 0.13.15 | same as `ci.yml` |
| Python for the job | 3.14 | one of the versions `ci.yml` tests |
| `actions/upload-artifact` (new) | v7.0.2, `cf430e030ddbb5b0abf93d22962f4752f3646cd9` | `git ls-remote https://github.com/actions/upload-artifact 'refs/tags/v7*'`: v7.0.2 and the moving tag v7 point at this commit, the newest v7 release; its tag commit is dated 2026-10-07 |
| Images | tag and digest from `compose.yaml` | ADR-0002, ADR-0003 |

The Docker Engine and Compose versions are those of the runner image (28.0.4
and 2.38.2 on 2026-12-13); the job prints them. They are not pinned, because
the runner image is the pin.

## Candidates rejected
- **Docker Hub login with a repository secret.** Does not run on pull requests
  from forks, and CLAUDE.md rule 9 keeps secrets out of anything public.
- **`registry-mirrors` in the daemon configuration.** Puts the mirror in front
  of every Docker Hub pull, including the first, and hides which registry
  served an image. The script tries Docker Hub first and logs the source.
- **Pulling from the mirror and keeping the classic store.** Measured above:
  the image does not resolve under the name `compose.yaml` uses.
- **GitHub service containers.** Would not use the product's `compose.yaml`,
  which the acceptance criteria require.
- **`docker/setup-docker-action`.** Its README (v5.7.0) describes it as an
  action to "set up (download and install) Docker CE": it downloads a Docker
  release on every run, by default from download.docker.com, or with
  `type=image` from the Docker Hub repositories `moby/moby-bin` and
  `dockereng/cli-bin`, which would add Docker Hub pulls to the job that this
  ADR is trying to keep down. Its `daemon-config` input can turn on the
  containerd image store, which is the one thing this job needs, and the
  README itself says that on GitHub-hosted Linux runners "Docker is already up
  and running, so it might not be necessary to use this action". The job
  instead changes the configuration of the Docker the runner already has with
  a standard-library script, which with the restart took under 6 seconds
  (above), and adds no third-party action to pin.

## Consequences
- The job does not depend on any account, secret or cache.
- The runner's Docker uses a different image store than its default. The job
  starts from an empty store; images present on the runner image are not
  visible to it, which this job does not need.
- A developer whose Docker uses the classic store can use the fallback only
  after switching to the containerd image store; the script says so when the
  check after tagging fails.
