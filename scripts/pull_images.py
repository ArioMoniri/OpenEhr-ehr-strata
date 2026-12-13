#!/usr/bin/env python3
"""Fetch the images of ``compose.yaml`` before ``make up``.

Usage: ``uv run --frozen python scripts/pull_images.py [--attempts N]
[--delay SECONDS] [--mirror-first]``, from the repository root.

Docker Hub limits anonymous pulls per IP address, and neither a developer
machine behind a shared address nor a hosted CI runner can count on being
below the limit. This script needs no account and no secret:

1. An image that is already present is left alone.
2. Docker Hub is tried a bounded number of times with growing pauses.
3. If that fails, the same digest is pulled from ``mirror.gcr.io``, Google's
   pull-through cache of Docker Hub, and tagged with the name ``compose.yaml``
   uses, so that ``docker compose up`` finds it and pulls nothing.

Every docker command has a time limit (``COMMAND_TIMEOUT_SECONDS``); one that
hangs is killed and counts as a failed attempt. An image that is not pinned
by tag and digest stops the script before anything is pulled.

Step 3 does not widen what is trusted. Every image in ``compose.yaml`` is
pinned by digest, the mirror is asked for that digest and never for a tag, and
Docker checks the content it receives against the digest it asked for. The
bytes are the pinned ones whichever registry served them; a registry that
does not have them fails the pull. See ADR-0018.

``--mirror-first`` reverses the order of steps 2 and 3. It is for a machine
that is known to be rate limited, and it is how the fallback is exercised.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

MIRROR = "mirror.gcr.io"
DOCKER_HUB = "docker.io"
DEFAULT_ATTEMPTS = 3
DEFAULT_DELAY_SECONDS = 5.0
# Each pause is this many times the one before: 5 s, then 15 s.
BACKOFF_FACTOR = 3
# Time limit of every docker command, so that a pull that hangs fails and is
# retried instead of using up the job's timeout. The slowest cold pull
# measured on a hosted runner took 6.5 s (5.4 s for the EHRbase image); see
# ADR-0018 for the measurements and the reason for this number.
COMMAND_TIMEOUT_SECONDS = 120.0
# The exit status reported for a command that hit the time limit, as timeout(1).
TIMED_OUT = 124

_REFERENCE = re.compile(
    r"^(?P<repository>[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]+)?(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*)"
    r":(?P<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})"
    r"@(?P<digest>sha256:[0-9a-f]{64})$"
)

# Runs a command and returns its exit status and its combined output.
Runner = Callable[[list[str]], tuple[int, str]]
Sleeper = Callable[[float], None]


class PullError(RuntimeError):
    """An image could not be made available."""


@dataclass(frozen=True)
class Image:
    """An image reference pinned by tag and digest."""

    repository: str
    tag: str
    digest: str

    @property
    def reference(self) -> str:
        return f"{self.repository}:{self.tag}@{self.digest}"

    @property
    def tagged(self) -> str:
        return f"{self.repository}:{self.tag}"


def parse_image(reference: str) -> Image:
    """Split ``repository:tag@sha256:<digest>``; refuse anything less pinned."""
    match = _REFERENCE.match(reference)
    if match is None:
        raise ValueError(f"{reference!r} is not pinned by tag and digest")
    return Image(match["repository"], match["tag"], match["digest"])


def _docker_hub_path(repository: str) -> str | None:
    """Return the repository path on Docker Hub, or ``None`` for another registry."""
    first, _, rest = repository.partition("/")
    # Docker's own rule: the first component is a registry host if it has a
    # dot or a port, or is "localhost".
    if rest and ("." in first or ":" in first or first == "localhost"):
        if first != DOCKER_HUB:
            return None
        repository = rest
    return repository if "/" in repository else f"library/{repository}"


def mirror_reference(image: Image) -> str | None:
    """Return the by-digest reference on the mirror, or ``None`` if there is none."""
    path = _docker_hub_path(image.repository)
    return None if path is None else f"{MIRROR}/{path}@{image.digest}"


def compose_images(run: Runner) -> list[Image]:
    """Return the distinct images of the Compose project, in Compose's order."""
    status, output = run(["docker", "compose", "config", "--images"])
    if status != 0:
        raise PullError(f"docker compose config --images failed: {output.strip()}")
    references = dict.fromkeys(line.strip() for line in output.splitlines() if line.strip())
    return [parse_image(reference) for reference in references]


def _present(image: Image, run: Runner) -> bool:
    return run(["docker", "image", "inspect", image.reference])[0] == 0


def _pull_from_hub(
    image: Image,
    run: Runner,
    sleep: Sleeper,
    attempts: int,
    delay: float,
    log: Callable[[str], None],
) -> str | None:
    """Pull from the registry the reference names; return the last error, if any."""
    output = ""
    for attempt in range(1, attempts + 1):
        status, output = run(["docker", "pull", image.reference])
        if status == 0:
            return None
        log(f"  attempt {attempt} of {attempts} failed: {_last_line(output)}")
        if attempt < attempts:
            pause = delay * BACKOFF_FACTOR ** (attempt - 1)
            log(f"  waiting {pause:g} s")
            sleep(pause)
    return _last_line(output)


def _pull_from_mirror(image: Image, mirror: str, run: Runner) -> str | None:
    """Pull the digest from the mirror and tag it; return the error, if any."""
    status, output = run(["docker", "pull", mirror])
    if status != 0:
        return _last_line(output)
    status, output = run(["docker", "tag", mirror, image.tagged])
    if status != 0:
        return _last_line(output)
    if not _present(image, run):
        # Otherwise `docker compose up` would go back to Docker Hub for it.
        # The classic image store records a digest per registry, so this
        # happens there; the containerd image store resolves it (ADR-0018).
        return (
            f"{image.reference} does not resolve after tagging the mirror image"
            " (the classic image store does this; use the containerd image store)"
        )
    return None


def _last_line(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else "no output"


def ensure_image(
    image: Image,
    *,
    run: Runner,
    sleep: Sleeper = time.sleep,
    attempts: int = DEFAULT_ATTEMPTS,
    delay: float = DEFAULT_DELAY_SECONDS,
    mirror_first: bool = False,
    log: Callable[[str], None] = print,
) -> str:
    """Make ``image`` available locally and return where it came from.

    The result is ``"local"``, ``"docker.io"`` (or, for an image of another
    registry, that registry) or ``"mirror.gcr.io"``. Raises ``PullError``
    when every source failed.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if _present(image, run):
        return "local"

    mirror = mirror_reference(image)
    origin = DOCKER_HUB if mirror is not None else image.repository.split("/", 1)[0]
    sources: list[tuple[str, Callable[[], str | None]]] = [
        (origin, lambda: _pull_from_hub(image, run, sleep, attempts, delay, log))
    ]
    if mirror is not None:
        sources.append((MIRROR, lambda: _pull_from_mirror(image, mirror, run)))
    if mirror_first:
        sources.reverse()

    errors = []
    for name, pull in sources:
        error = pull()
        if error is None:
            return name
        log(f"  {name} failed: {error}")
        errors.append(f"{name}: {error}")
    raise PullError(f"could not pull {image.reference} ({'; '.join(errors)})")


def _run(command: list[str]) -> tuple[int, str]:
    """Run ``command`` with the time limit; a command that hits it is killed and fails."""
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return TIMED_OUT, f"{' '.join(command)} timed out after {COMMAND_TIMEOUT_SECONDS:g} s"
    return completed.returncode, completed.stdout


def main(
    argv: Sequence[str] | None = None, *, run: Runner = _run, sleep: Sleeper = time.sleep
) -> int:
    """Pull every image of the Compose project; return 1 if one is missing."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--attempts", type=int, default=DEFAULT_ATTEMPTS)
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY_SECONDS)
    parser.add_argument("--mirror-first", action="store_true")
    options = parser.parse_args(argv)

    started = time.monotonic()
    try:
        for image in compose_images(run):
            print(image.reference, flush=True)
            before = time.monotonic()
            source = ensure_image(
                image,
                run=run,
                sleep=sleep,
                attempts=options.attempts,
                delay=options.delay,
                mirror_first=options.mirror_first,
                log=lambda message: print(message, flush=True),
            )
            print(f"  from {source} in {time.monotonic() - before:.1f} s", flush=True)
    except (PullError, ValueError) as error:
        print(f"pull_images: {error}", file=sys.stderr)
        return 1
    print(f"all images present after {time.monotonic() - started:.1f} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
