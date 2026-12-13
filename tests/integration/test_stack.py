"""Acceptance tests for the Compose stack (issue 3).

Criterion 1: ``docker compose up -d --wait`` brings up three healthy services.
Criterion 2: EHRbase answers its status endpoint; an EHR can be created and read back.
Criterion 3: the index database has the ``vector`` extension at the pinned version.
Criterion 4: every image in ``compose.yaml`` is pinned by tag and digest.

The checks on ``compose.yaml`` itself need no services and run with ``make test``.
The others are marked ``integration`` and expect the stack started by ``make up``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import asyncpg
import httpx2
import pytest
import yaml

# Pins decided in ADR-0002 and ADR-0003.
EHRBASE_VERSION = "2.40.0"
EHRBASE_DB_MAJOR = 16
INDEX_DB_MAJOR = 18
PGVECTOR_VERSION = "1.0.0"

SERVICES = {"ehrbase", "ehrbase-db", "index-db"}

# repository[:port]/name:tag@sha256:<64 hex digits>; the tag must name a version.
PINNED_IMAGE = re.compile(
    r"^(?P<name>[a-z0-9./_-]+):(?P<tag>[0-9][A-Za-z0-9._-]*)@sha256:[0-9a-f]{64}$"
)


@pytest.fixture(scope="module")
def compose(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "compose.yaml"
    assert path.is_file(), "compose.yaml is missing from the repository root"
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _make_dry_run(repo_root: Path, target: str) -> str:
    make = shutil.which("make")
    assert make is not None, "make is not installed"
    result = subprocess.run(
        [make, "--dry-run", "--always-make", target],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


# --- Criterion 4: pins (no services needed) --------------------------------


def test_compose_defines_the_three_services(compose: dict[str, Any]) -> None:
    assert set(compose["services"]) == SERVICES


def test_every_image_is_pinned_by_tag_and_digest(compose: dict[str, Any]) -> None:
    images = {name: service.get("image") for name, service in compose["services"].items()}
    not_pinned = {
        name: image
        for name, image in images.items()
        if not (isinstance(image, str) and PINNED_IMAGE.match(image))
    }
    assert not_pinned == {}, f"images without a version tag and an @sha256 digest: {not_pinned}"


def test_images_are_the_versions_the_adrs_decided(compose: dict[str, Any]) -> None:
    services = compose["services"]
    assert services["ehrbase"]["image"].startswith(f"ehrbase/ehrbase:{EHRBASE_VERSION}@")
    assert services["ehrbase-db"]["image"].startswith(f"postgres:{EHRBASE_DB_MAJOR}.")
    assert services["index-db"]["image"].startswith(
        f"pgvector/pgvector:{PGVECTOR_VERSION}-pg{INDEX_DB_MAJOR}"
    )


def test_pins_are_recorded_in_the_adrs(compose: dict[str, Any], repo_root: Path) -> None:
    adrs = {
        "ehrbase": "0002-cdr-ehrbase.md",
        "ehrbase-db": "0002-cdr-ehrbase.md",
        "index-db": "0003-index-store.md",
    }
    for service, adr in adrs.items():
        image = compose["services"][service]["image"]
        text = (repo_root / "docs" / "adr" / adr).read_text(encoding="utf-8")
        assert image in text, f"{adr} does not record the pin {image}"
        assert "Pins checked" in text, f"{adr} does not record when the pins were checked"


# --- Criterion 1: health checks and start order (no services needed) --------


def test_every_service_has_a_health_check(compose: dict[str, Any]) -> None:
    without = [
        name for name, service in compose["services"].items() if "healthcheck" not in service
    ]
    assert without == []


def test_ehrbase_waits_for_a_healthy_database(compose: dict[str, Any]) -> None:
    depends_on = compose["services"]["ehrbase"]["depends_on"]
    assert depends_on["ehrbase-db"]["condition"] == "service_healthy"


def test_make_targets_drive_compose_and_the_integration_tests(repo_root: Path) -> None:
    assert "docker compose up -d --wait" in _make_dry_run(repo_root, "up")
    assert "docker compose down -v" in _make_dry_run(repo_root, "down")
    test_int = _make_dry_run(repo_root, "test-int")
    assert "pytest" in test_int
    assert '-m "integration or golden"' in test_int


def _makefile_copy(repo_root: Path, directory: Path) -> Path:
    shutil.copy(repo_root / "Makefile", directory / "Makefile")
    return directory


def test_one_env_file_drives_compose_and_the_integration_tests(
    repo_root: Path, tmp_path: Path
) -> None:
    # Compose reads .env by itself. The tests must see the same overrides, with
    # the same precedence (the shell environment wins), so pytest is started
    # through uv's --env-file.
    checkout = _makefile_copy(repo_root, tmp_path)
    (checkout / ".env").write_text("EHRBASE_PORT=28099\n", encoding="utf-8")
    test_int = _make_dry_run(checkout, "test-int")
    # The option belongs to uv, so it comes before the command uv runs.
    assert "uv run --frozen --env-file .env pytest " in test_int


def test_integration_tests_run_without_an_env_file(repo_root: Path, tmp_path: Path) -> None:
    # uv stops with an error when the file named by --env-file does not exist.
    checkout = _makefile_copy(repo_root, tmp_path)
    test_int = _make_dry_run(checkout, "test-int")
    assert "--env-file" not in test_int
    assert '-m "integration or golden"' in test_int


# --- Criterion 2: EHRbase ---------------------------------------------------


@pytest.mark.integration
def test_ehrbase_status_endpoint_returns_200(ehrbase: httpx2.Client) -> None:
    response = ehrbase.get("/rest/status")
    assert response.status_code == 200
    status = response.json()
    assert status["ehrbase_version"] == EHRBASE_VERSION
    assert f"PostgreSQL {EHRBASE_DB_MAJOR}." in status["postgres_version"]


@pytest.mark.integration
def test_create_an_ehr_and_read_it_back(ehrbase: httpx2.Client) -> None:
    created = ehrbase.post("/rest/openehr/v1/ehr", headers={"Prefer": "return=representation"})
    assert created.status_code == 201, created.text
    ehr_id = created.json()["ehr_id"]["value"]
    assert re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", ehr_id)

    read_back = ehrbase.get(f"/rest/openehr/v1/ehr/{ehr_id}")
    assert read_back.status_code == 200, read_back.text
    assert read_back.json()["ehr_id"]["value"] == ehr_id


@pytest.mark.integration
def test_item_tag_endpoints_are_enabled(ehrbase: httpx2.Client) -> None:
    created = ehrbase.post("/rest/openehr/v1/ehr", headers={"Prefer": "return=representation"})
    assert created.status_code == 201, created.text
    ehr_id = created.json()["ehr_id"]["value"]
    # In the EHR resource, ehr_status is an OBJECT_REF to the status version.
    status_uid = created.json()["ehr_status"]["id"]["value"]

    # With the experimental endpoints off (the EHRbase default) this path is not mapped: 404.
    response = ehrbase.get(f"/rest/experimental/tags/ehr/{ehr_id}/ehr_status/{status_uid}/item_tag")
    assert response.status_code == 200, response.text
    assert response.json() == []


# --- Criterion 3: index database --------------------------------------------


@pytest.mark.integration
@pytest.mark.anyio
async def test_index_database_has_the_pinned_pgvector(index_dsn: str) -> None:
    connection = await asyncpg.connect(index_dsn)
    try:
        extversion = await connection.fetchval(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        )
        server_version_num = int(await connection.fetchval("SHOW server_version_num"))
        # The extension is usable, not just listed: a cosine distance computed by pgvector.
        distance = await connection.fetchval("SELECT '[1,0,0]'::vector <=> '[0,1,0]'::vector")
    finally:
        await connection.close()

    assert extversion == PGVECTOR_VERSION
    assert server_version_num // 10000 == INDEX_DB_MAJOR
    assert distance == pytest.approx(1.0)
