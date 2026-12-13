"""Acceptance tests for ``strata templates upload`` against a real EHRbase (issue 5).

Criterion 1: ``strata templates upload`` uploads every OPT in
    ``third_party/ckm/templates/`` and is idempotent: a second run succeeds and
    reports each template as already present. A different template under an ID
    the server already has is refused, exits non-zero and changes nothing.

The command is run as the installed console script, against the EHRbase that
``make up`` started. EHRbase has no way to remove a template, so a test that
needs a template the server has never seen uploads a copy under a new random
ID. Several tests also pin what EHRbase 2.40.0 does with the two SECTION-rooted
CKM templates once they are on the server.
"""

from __future__ import annotations

import contextlib
import copy
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.data.templates import canonical_xml, parse_opt
from ehr_strata.openehr import (
    CompositionFormat,
    ConflictError,
    OpenEhrClient,
    ServerError,
    ValidationError,
)

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATES = Path("third_party/ckm/templates")
PROBLEM_LIST_FILE = "ips_problem_list.opt"
PROBLEM_LIST_ID = "IPS Problem List"
MINIMAL_OPT = Path("third_party/ehrbase/test-templates/minimal_observation.opt")
MINIMAL_ID = "minimal_observation.en.v1"


def strata(*args: str, ehrbase_url: str) -> subprocess.CompletedProcess[str]:
    """Run the installed ``strata`` console script and return what it did."""
    executable = Path(sys.executable).with_name("strata")
    assert executable.exists(), f"{executable} is missing: run `make setup`"
    environment = {k: v for k, v in os.environ.items() if k != "STRATA_EHRBASE_URL"}
    return subprocess.run(
        [str(executable), *args, "--ehrbase-url", ehrbase_url],
        capture_output=True,
        text=True,
        timeout=120,
        env=environment,
        check=False,
    )


def outcomes(output: str) -> dict[str, str]:
    """Map each file name in the command's output to the outcome it reported."""
    result = {}
    for line in output.splitlines():
        outcome, sep, rest = line.partition(": ")
        if sep and rest.endswith(")") and "(" in rest:
            result[rest.rsplit("(", 1)[1].rstrip(")")] = outcome
    return result


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(stack.ehrbase_url) as opened:
        yield opened


def test_upload_puts_every_ckm_template_on_the_server_and_is_idempotent(
    repo_root: Path, stack: Any
) -> None:
    files = sorted(path.name for path in (repo_root / TEMPLATES).glob("*.opt"))
    assert files

    first = strata(
        "templates",
        "upload",
        "--directory",
        str(repo_root / TEMPLATES),
        ehrbase_url=stack.ehrbase_url,
    )
    assert first.returncode == 0, first.stderr
    # A server that ran this before already has them; both answers are success.
    assert set(outcomes(first.stdout)) == set(files)
    assert set(outcomes(first.stdout).values()) <= {"uploaded", "already present"}

    second = strata(
        "templates",
        "upload",
        "--directory",
        str(repo_root / TEMPLATES),
        ehrbase_url=stack.ehrbase_url,
    )
    assert second.returncode == 0, second.stderr
    assert outcomes(second.stdout) == dict.fromkeys(files, "already present")
    assert f"{len(files)} templates: 0 uploaded, {len(files)} already present, 0 conflicts" in (
        second.stdout
    )


def test_the_default_directory_is_the_ckm_template_set(repo_root: Path, stack: Any) -> None:
    executable = Path(sys.executable).with_name("strata")
    result = subprocess.run(
        [str(executable), "templates", "upload", "--ehrbase-url", stack.ehrbase_url],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=repo_root,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert set(outcomes(result.stdout)) == {p.name for p in (repo_root / TEMPLATES).glob("*.opt")}


async def test_every_uploaded_template_is_listed_with_its_root_archetype(
    repo_root: Path, stack: Any, client: OpenEhrClient
) -> None:
    run = strata(
        "templates",
        "upload",
        "--directory",
        str(repo_root / TEMPLATES),
        ehrbase_url=stack.ehrbase_url,
    )
    assert run.returncode == 0, run.stderr
    listed = {summary.template_id: summary for summary in await client.list_templates()}
    for path in sorted((repo_root / TEMPLATES).glob("*.opt")):
        template = parse_opt(path.read_bytes())
        assert listed[template.template_id].archetype_id == template.root_archetype_id
        # What the server holds means the same as the file.
        stored = await client.get_template_opt(template.template_id)
        assert canonical_xml(stored) == canonical_xml(path.read_bytes())


def test_a_template_new_to_the_server_is_uploaded_then_reported_present(
    repo_root: Path, stack: Any, tmp_path: Path
) -> None:
    template_id = f"strata_test_{uuid.uuid4().hex}"
    original = (repo_root / TEMPLATES / PROBLEM_LIST_FILE).read_text(encoding="utf-8")
    copy_text = original.replace(
        f"<template_id>\n    <value>{PROBLEM_LIST_ID}</value>",
        f"<template_id>\n    <value>{template_id}</value>",
    )
    assert copy_text != original
    (tmp_path / "copy.opt").write_text(copy_text, encoding="utf-8")

    first = strata(
        "templates", "upload", "--directory", str(tmp_path), ehrbase_url=stack.ehrbase_url
    )
    assert first.returncode == 0, first.stderr
    assert outcomes(first.stdout) == {"copy.opt": "uploaded"}
    assert f"uploaded: {template_id} (copy.opt)" in first.stdout

    second = strata(
        "templates", "upload", "--directory", str(tmp_path), ehrbase_url=stack.ehrbase_url
    )
    assert second.returncode == 0, second.stderr
    assert outcomes(second.stdout) == {"copy.opt": "already present"}


async def test_a_different_template_under_a_known_id_fails_and_changes_nothing(
    repo_root: Path, stack: Any, tmp_path: Path, client: OpenEhrClient
) -> None:
    path = repo_root / TEMPLATES / PROBLEM_LIST_FILE
    setup = strata(
        "templates",
        "upload",
        "--directory",
        str(repo_root / TEMPLATES),
        ehrbase_url=stack.ehrbase_url,
    )
    assert setup.returncode == 0, setup.stderr
    changed = path.read_text(encoding="utf-8").replace(
        "<concept>IPS Problem List</concept>", "<concept>Changed synthetic concept</concept>"
    )
    assert changed != path.read_text(encoding="utf-8")
    (tmp_path / "changed.opt").write_text(changed, encoding="utf-8")

    result = strata(
        "templates", "upload", "--directory", str(tmp_path), ehrbase_url=stack.ehrbase_url
    )
    assert result.returncode == 1
    assert outcomes(result.stdout) == {"changed.opt": "conflict"}
    assert "nothing was changed" in result.stdout
    stored = await client.get_template_opt(PROBLEM_LIST_ID)
    assert canonical_xml(stored) == canonical_xml(path.read_bytes())


# --- what EHRbase 2.40.0 does with a SECTION-rooted template --------------------


async def _section_template_on_server(repo_root: Path, stack: Any) -> None:
    run = strata(
        "templates",
        "upload",
        "--directory",
        str(repo_root / TEMPLATES),
        ehrbase_url=stack.ehrbase_url,
    )
    assert run.returncode == 0, run.stderr


async def test_section_template_has_no_example_composition(
    repo_root: Path, stack: Any, client: OpenEhrClient
) -> None:
    await _section_template_on_server(repo_root, stack)
    web_template = await client.get_web_template(PROBLEM_LIST_ID)
    assert web_template["tree"]["rmType"] == "SECTION"
    with pytest.raises(ServerError) as error:
        await client.get_template_example(PROBLEM_LIST_ID)
    assert error.value.status == 500
    ehr = await client.create_ehr()
    with pytest.raises(ServerError) as flat_error:
        await client.create_composition(
            ehr.ehr_id,
            {"ctx/language": "en", "ctx/territory": "GB", "ctx/composer_name": "SYNTHETIC"},
            format=CompositionFormat.FLAT,
            template_id=PROBLEM_LIST_ID,
        )
    assert flat_error.value.status == 500


async def _shell(repo_root: Path, client: OpenEhrClient) -> dict[str, Any]:
    """Return a COMPOSITION that names the IPS Problem List template and its SECTION root.

    Language, territory, category, composer and context are taken from the
    example of the EHRbase test template, which models nothing clinical.
    """
    with contextlib.suppress(ConflictError):  # already on the server
        await client.upload_template((repo_root / MINIMAL_OPT).read_text(encoding="utf-8"))
    example = await client.get_template_example(MINIMAL_ID)
    return {
        "_type": "COMPOSITION",
        "name": {"_type": "DV_TEXT", "value": PROBLEM_LIST_ID},
        "archetype_node_id": "openEHR-EHR-SECTION.adhoc.v1",
        "archetype_details": {
            "_type": "ARCHETYPED",
            "archetype_id": {"_type": "ARCHETYPE_ID", "value": "openEHR-EHR-SECTION.adhoc.v1"},
            "template_id": {"_type": "TEMPLATE_ID", "value": PROBLEM_LIST_ID},
            "rm_version": "1.0.4",
        },
        "language": example["language"],
        "territory": example["territory"],
        "category": example["category"],
        "composer": example["composer"],
        "context": example["context"],
    }


def _problem_entry(language: dict[str, Any]) -> dict[str, Any]:
    return {
        "_type": "EVALUATION",
        "name": {"_type": "DV_TEXT", "value": "Problem/Diagnosis"},
        "archetype_node_id": "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
        "archetype_details": {
            "_type": "ARCHETYPED",
            "archetype_id": {
                "_type": "ARCHETYPE_ID",
                "value": "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
            },
            "rm_version": "1.0.4",
        },
        "language": language,
        "encoding": {
            "_type": "CODE_PHRASE",
            "terminology_id": {"_type": "TERMINOLOGY_ID", "value": "IANA_character-sets"},
            "code_string": "UTF-8",
        },
        "subject": {"_type": "PARTY_SELF"},
        "data": {
            "_type": "ITEM_TREE",
            "name": {"_type": "DV_TEXT", "value": "structure"},
            "archetype_node_id": "at0001",
            "items": [
                {
                    "_type": "ELEMENT",
                    "name": {"_type": "DV_TEXT", "value": "Problem/Diagnosis name"},
                    "archetype_node_id": "at0002",
                    "value": {"_type": "DV_TEXT", "value": "SYNTHETIC test problem"},
                }
            ],
        },
    }


async def test_no_clinical_content_can_be_committed_against_a_section_template(
    repo_root: Path, stack: Any, client: OpenEhrClient
) -> None:
    await _section_template_on_server(repo_root, stack)
    shell = await _shell(repo_root, client)
    ehr = await client.create_ehr()
    entry = _problem_entry(shell["language"])
    section = {
        "_type": "SECTION",
        "name": {"_type": "DV_TEXT", "value": PROBLEM_LIST_ID},
        "archetype_node_id": "openEHR-EHR-SECTION.adhoc.v1",
        "archetype_details": copy.deepcopy(shell["archetype_details"]),
        "items": [entry],
    }
    del section["archetype_details"]["template_id"]
    for content in ([entry], [section]):
        composition = copy.deepcopy(shell)
        composition["content"] = content
        with pytest.raises(ValidationError) as error:
            await client.create_composition(ehr.ehr_id, composition)
        assert error.value.status == 422
        assert "not in template" in error.value.server_message


async def test_ehrbase_stores_an_empty_composition_that_names_the_section_root(
    repo_root: Path, stack: Any, client: OpenEhrClient
) -> None:
    # Pinned because it is surprising: a COMPOSITION whose archetype is a
    # SECTION archetype is not valid openEHR, and it holds nothing, yet
    # EHRbase 2.40.0 stores it. It is no way to use these templates.
    await _section_template_on_server(repo_root, stack)
    shell = await _shell(repo_root, client)
    ehr = await client.create_ehr()
    stored = await client.create_composition(ehr.ehr_id, shell)
    assert stored.uid.endswith("::1")
