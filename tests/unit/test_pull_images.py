"""Tests for ``scripts/pull_images.py`` (issue 6).

The script fetches the images of ``compose.yaml`` before ``make up``: Docker
Hub first, a bounded number of times, then the same digest from the mirror.
Docker is replaced by a fake here; the real pulls are exercised by the
integration workflow.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "pull_images.py"

DIGEST = "sha256:" + "ab" * 32
POSTGRES = f"postgres:16.16-trixie@{DIGEST}"
EHRBASE = f"ehrbase/ehrbase:2.40.0@{DIGEST}"


@pytest.fixture(scope="module")
def pull_images() -> ModuleType:
    assert SCRIPT.is_file(), "scripts/pull_images.py does not exist"
    spec = importlib.util.spec_from_file_location("pull_images", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeDocker:
    """Answers docker commands from a table of prefixes; records every call."""

    def __init__(self, failing: dict[str, int] | None = None, present: set[str] | None = None):
        # command prefix -> how many times it fails before it succeeds (-1: always)
        self.failing = dict(failing or {})
        self.present = set(present or set())
        self.calls: list[list[str]] = []
        self.sleeps: list[float] = []

    def run(self, command: list[str]) -> tuple[int, str]:
        self.calls.append(command)
        text = " ".join(command)
        if text.startswith("docker image inspect "):
            return (0, "") if command[-1] in self.present else (1, "No such image")
        for prefix, remaining in self.failing.items():
            if text.startswith(prefix) and remaining != 0:
                self.failing[prefix] = remaining - 1
                return 1, "toomanyrequests: You have reached your unauthenticated pull rate limit."
        if text.startswith("docker pull "):
            self.present.add(command[-1])
        if text.startswith("docker tag "):
            source, target = command[2], command[3]
            # What the containerd image store does: a name@digest reference
            # resolves once the repository has a tag on that digest.
            self.present.add(f"{target}@{source.split('@', 1)[1]}")
        return 0, ""

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def pulls(self) -> list[str]:
        return [call[-1] for call in self.calls if call[:2] == ["docker", "pull"]]


def _ensure(module: ModuleType, docker: FakeDocker, reference: str, **options: Any) -> str:
    return module.ensure_image(
        module.parse_image(reference), run=docker.run, sleep=docker.sleep, **options
    )


# --- references -------------------------------------------------------------


def test_parse_image_splits_repository_tag_and_digest(pull_images: ModuleType) -> None:
    image = pull_images.parse_image(EHRBASE)
    assert (image.repository, image.tag, image.digest) == ("ehrbase/ehrbase", "2.40.0", DIGEST)
    assert image.reference == EHRBASE


@pytest.mark.parametrize(
    "reference",
    [
        "postgres",
        "postgres:16.16-trixie",
        f"postgres@{DIGEST}",
        "postgres:16@sha256:abc",
        f"postgres:16@md5:{'ab' * 32}",
    ],
)
def test_an_image_without_tag_and_digest_is_refused(
    pull_images: ModuleType, reference: str
) -> None:
    with pytest.raises(ValueError, match="tag and digest"):
        pull_images.parse_image(reference)


@pytest.mark.parametrize(
    ("reference", "mirror"),
    [
        (POSTGRES, f"mirror.gcr.io/library/postgres@{DIGEST}"),
        (EHRBASE, f"mirror.gcr.io/ehrbase/ehrbase@{DIGEST}"),
        (
            f"docker.io/pgvector/pgvector:1.0.0@{DIGEST}",
            f"mirror.gcr.io/pgvector/pgvector@{DIGEST}",
        ),
        (f"docker.io/postgres:16@{DIGEST}", f"mirror.gcr.io/library/postgres@{DIGEST}"),
        # Not Docker Hub: there is no mirror, and none is invented.
        (f"ghcr.io/owner/image:1.0@{DIGEST}", None),
        (f"localhost:5000/image:1.0@{DIGEST}", None),
        (f"localhost/image:1.0@{DIGEST}", None),
    ],
)
def test_mirror_reference_is_by_digest_and_only_for_docker_hub(
    pull_images: ModuleType, reference: str, mirror: str | None
) -> None:
    assert pull_images.mirror_reference(pull_images.parse_image(reference)) == mirror


def test_a_registry_port_is_not_mistaken_for_a_tag(pull_images: ModuleType) -> None:
    image = pull_images.parse_image(f"localhost:5000/image:1.0@{DIGEST}")
    assert (image.repository, image.tag) == ("localhost:5000/image", "1.0")


# --- pulling ----------------------------------------------------------------


def test_an_image_already_present_is_not_pulled(pull_images: ModuleType) -> None:
    docker = FakeDocker(present={POSTGRES})
    assert _ensure(pull_images, docker, POSTGRES) == "local"
    assert docker.pulls() == []


def test_docker_hub_is_tried_first(pull_images: ModuleType) -> None:
    docker = FakeDocker()
    assert _ensure(pull_images, docker, POSTGRES) == "docker.io"
    assert docker.pulls() == [POSTGRES]
    assert docker.sleeps == []


def test_a_failed_pull_is_retried_with_growing_pauses(pull_images: ModuleType) -> None:
    docker = FakeDocker(failing={f"docker pull {POSTGRES}": 2})
    assert _ensure(pull_images, docker, POSTGRES, attempts=3, delay=5.0) == "docker.io"
    assert docker.pulls() == [POSTGRES] * 3
    assert docker.sleeps == [5.0, 15.0]


def test_after_the_last_attempt_the_mirror_serves_the_same_digest(
    pull_images: ModuleType,
) -> None:
    docker = FakeDocker(failing={f"docker pull {POSTGRES}": -1})
    assert _ensure(pull_images, docker, POSTGRES, attempts=3, delay=5.0) == "mirror.gcr.io"
    mirror = f"mirror.gcr.io/library/postgres@{DIGEST}"
    assert docker.pulls() == [POSTGRES] * 3 + [mirror]
    # No pause after the last Docker Hub attempt: the mirror is tried at once.
    assert docker.sleeps == [5.0, 15.0]
    # Tagged with the name compose.yaml uses, and then resolvable by it.
    assert ["docker", "tag", mirror, "postgres:16.16-trixie"] in docker.calls
    assert docker.calls[-1] == ["docker", "image", "inspect", POSTGRES]


def test_the_mirror_is_never_asked_for_a_tag(pull_images: ModuleType) -> None:
    docker = FakeDocker(failing={"docker pull postgres": -1, "docker pull ehrbase": -1})
    for reference in (POSTGRES, EHRBASE):
        _ensure(pull_images, docker, reference, attempts=1)
    for pulled in docker.pulls():
        if pulled.startswith("mirror.gcr.io/"):
            assert pulled.endswith(f"@{DIGEST}") and ":" not in pulled.split("@")[0]


def test_mirror_first_skips_docker_hub_when_the_mirror_answers(pull_images: ModuleType) -> None:
    docker = FakeDocker()
    assert _ensure(pull_images, docker, EHRBASE, mirror_first=True) == "mirror.gcr.io"
    assert docker.pulls() == [f"mirror.gcr.io/ehrbase/ehrbase@{DIGEST}"]


def test_mirror_first_falls_back_to_docker_hub(pull_images: ModuleType) -> None:
    docker = FakeDocker(failing={"docker pull mirror.gcr.io/": -1})
    assert _ensure(pull_images, docker, EHRBASE, mirror_first=True, attempts=2) == "docker.io"
    assert docker.pulls() == [f"mirror.gcr.io/ehrbase/ehrbase@{DIGEST}", EHRBASE]


def test_failure_everywhere_is_an_error_that_names_the_image(pull_images: ModuleType) -> None:
    docker = FakeDocker(failing={"docker pull ": -1})
    with pytest.raises(pull_images.PullError, match=r"postgres:16\.16-trixie") as caught:
        _ensure(pull_images, docker, POSTGRES, attempts=2, delay=1.0)
    assert "toomanyrequests" in str(caught.value)
    assert len(docker.pulls()) == 3


def test_an_image_outside_docker_hub_has_no_fallback(pull_images: ModuleType) -> None:
    reference = f"ghcr.io/owner/image:1.0@{DIGEST}"
    docker = FakeDocker(failing={"docker pull ": -1})
    with pytest.raises(pull_images.PullError):
        _ensure(pull_images, docker, reference, attempts=2)
    assert docker.pulls() == [reference] * 2


def test_a_mirror_image_that_compose_could_not_resolve_is_an_error(
    pull_images: ModuleType,
) -> None:
    # An image store in which the new tag does not make name:tag@digest
    # resolvable: `docker compose up` would go back to Docker Hub, so stop here.
    class TagDoesNotResolve(FakeDocker):
        def run(self, command: list[str]) -> tuple[int, str]:
            result = super().run(command)
            if command[:2] == ["docker", "tag"]:
                self.present.discard(POSTGRES)
            return result

    docker = TagDoesNotResolve(failing={f"docker pull {POSTGRES}": -1})
    with pytest.raises(pull_images.PullError, match="does not resolve"):
        _ensure(pull_images, docker, POSTGRES, attempts=1)


@pytest.mark.parametrize("attempts", [0, -1])
def test_attempts_must_be_positive(pull_images: ModuleType, attempts: int) -> None:
    with pytest.raises(ValueError, match="attempts"):
        _ensure(pull_images, FakeDocker(), POSTGRES, attempts=attempts)


# --- the images come from compose.yaml --------------------------------------


def test_images_are_read_from_docker_compose(pull_images: ModuleType) -> None:
    calls: list[list[str]] = []

    def run(command: list[str]) -> tuple[int, str]:
        calls.append(command)
        return 0, f"{EHRBASE}\n{POSTGRES}\n\n{POSTGRES}\n"

    images = pull_images.compose_images(run)
    assert calls == [["docker", "compose", "config", "--images"]]
    assert [image.reference for image in images] == [EHRBASE, POSTGRES]


def test_a_compose_error_is_reported(pull_images: ModuleType) -> None:
    with pytest.raises(pull_images.PullError, match="no configuration file"):
        pull_images.compose_images(lambda command: (1, "no configuration file provided"))


def test_every_image_of_the_stack_has_a_mirror_reference(
    pull_images: ModuleType, repo_root: Path
) -> None:
    compose = yaml.safe_load((repo_root / "compose.yaml").read_text(encoding="utf-8"))
    references = [service["image"] for service in compose["services"].values()]
    assert len(references) == 3
    for reference in references:
        mirror = pull_images.mirror_reference(pull_images.parse_image(reference))
        assert mirror is not None and mirror.endswith("@" + reference.split("@", 1)[1])


def test_main_pulls_every_image_and_reports_failure(
    pull_images: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    docker = FakeDocker(failing={"docker pull ": -1})

    def run(command: list[str]) -> tuple[int, str]:
        if command[:3] == ["docker", "compose", "config"]:
            return 0, f"{EHRBASE}\n{POSTGRES}\n"
        return docker.run(command)

    assert pull_images.main(["--attempts", "1"], run=run, sleep=docker.sleep) == 1
    assert "ehrbase/ehrbase:2.40.0" in capsys.readouterr().err

    docker.failing.clear()
    assert pull_images.main([], run=run, sleep=docker.sleep) == 0
    out = capsys.readouterr().out
    assert "docker.io" in out and EHRBASE in out and POSTGRES in out


@pytest.mark.parametrize(
    "unpinned",
    [
        "postgres:16.16-trixie",
        "ehrbase/ehrbase:2.40.0",
        f"postgres@{DIGEST}",
        "ehrbase/ehrbase",
    ],
)
def test_main_fails_when_compose_lists_an_unpinned_image(
    pull_images: ModuleType, capsys: pytest.CaptureFixture[str], unpinned: str
) -> None:
    docker = FakeDocker()

    def run(command: list[str]) -> tuple[int, str]:
        if command[:3] == ["docker", "compose", "config"]:
            return 0, f"{EHRBASE}\n{unpinned}\n{POSTGRES}\n"
        return docker.run(command)

    assert pull_images.main([], run=run, sleep=docker.sleep) == 1
    error = capsys.readouterr().err
    assert unpinned in error and "tag and digest" in error
    # Nothing is pulled: the list is checked before the first pull.
    assert docker.pulls() == []


# --- every command has a time limit -----------------------------------------


class FakeSubprocess:
    """Stands in for ``subprocess.run``; records the arguments of every call."""

    def __init__(self, hang: bool) -> None:
        self.hang = hang
        self.calls: list[dict[str, Any]] = []

    def run(self, command: list[str], **options: Any) -> Any:
        self.calls.append({"command": command, **options})
        if self.hang:
            raise subprocess.TimeoutExpired(command, options["timeout"], output=b"partial")
        return subprocess.CompletedProcess(command, 0, stdout="done\n")


def test_every_command_runs_with_a_time_limit(
    pull_images: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSubprocess(hang=False)
    monkeypatch.setattr(pull_images.subprocess, "run", fake.run)
    assert pull_images._run(["docker", "pull", POSTGRES]) == (0, "done\n")
    assert fake.calls[0]["timeout"] == pull_images.COMMAND_TIMEOUT_SECONDS


def test_the_time_limit_fits_a_cold_pull_of_the_ehrbase_image(pull_images: ModuleType) -> None:
    # ADR-0018: the slowest cold pull of any of the three images measured on a
    # hosted runner took 6.5 s, the slowest of the EHRbase image 5.4 s. The
    # limit is there for a pull that hangs, not to cut a slow one short.
    assert 60 <= pull_images.COMMAND_TIMEOUT_SECONDS <= 300


def test_a_command_that_hangs_is_a_failure_that_says_so(
    pull_images: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSubprocess(hang=True)
    monkeypatch.setattr(pull_images.subprocess, "run", fake.run)
    status, output = pull_images._run(["docker", "pull", POSTGRES])
    assert status != 0
    assert f"timed out after {pull_images.COMMAND_TIMEOUT_SECONDS:g} s" in output
    assert "docker pull" in output


def test_a_pull_that_hangs_is_retried_and_then_served_by_the_mirror(
    pull_images: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The real runner, with subprocess.run replaced: every Docker Hub pull
    # hangs until the limit, the mirror answers.
    calls: list[list[str]] = []
    present: set[str] = set()

    def fake_run(command: list[str], **options: Any) -> Any:
        assert options["timeout"] == pull_images.COMMAND_TIMEOUT_SECONDS
        calls.append(command)
        if command[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 0 if command[-1] in present else 1, "")
        if command[:2] == ["docker", "pull"] and not command[-1].startswith("mirror.gcr.io/"):
            raise subprocess.TimeoutExpired(command, options["timeout"])
        if command[:2] == ["docker", "tag"]:
            present.add(f"{command[3]}@{command[2].split('@', 1)[1]}")
        return subprocess.CompletedProcess(command, 0, "")

    monkeypatch.setattr(pull_images.subprocess, "run", fake_run)
    sleeps: list[float] = []
    image = pull_images.parse_image(POSTGRES)
    source = pull_images.ensure_image(
        image, run=pull_images._run, sleep=sleeps.append, attempts=2, log=lambda _: None
    )
    assert source == "mirror.gcr.io"
    pulls = [command[-1] for command in calls if command[:2] == ["docker", "pull"]]
    assert pulls == [POSTGRES, POSTGRES, f"mirror.gcr.io/library/postgres@{DIGEST}"]
