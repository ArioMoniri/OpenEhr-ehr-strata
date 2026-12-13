"""Acceptance test for the template specification (issue 5, criterion 4).

``docs/templates/TEMPLATE_SPEC.md`` specifies the templates still to be built
in Archetype Designer (encounter, problem list, medication list, family
history, genomic result, and a patient summary composition) precisely enough
to build them. "Precisely" is checked against the CKM mirror at ``1801d13``
through ``third_party/ckm/mirror_manifest.json``:

- every archetype in an archetype table exists there, with the revision the
  table states;
- under a ``#### `<archetype ID>``` heading, every path in a table (a first
  cell that is a backticked path starting with ``/``) is a node path of that
  archetype, and every at-code in the row is defined by that archetype, so
  no path or at-code is invented;
- every tier rule the document names exists in ``rules/tier_model.yaml``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from support.ckm import ARCHETYPE_ID, AT_CODE, load_manifest, sections, table_rows, unquote

SPEC = Path("docs/templates/TEMPLATE_SPEC.md")
TEMPLATES = [
    "Encounter",
    "Problem list",
    "Medication list",
    "Family history",
    "Genomic result",
    "Patient summary",
]
RULE_ID = re.compile(r"`((?:T[0-2](?:-T1)?|EPISODIC|UNKNOWN)-[A-Z0-9-]+)`")


@pytest.fixture(scope="module")
def spec(repo_root: Path) -> str:
    return (repo_root / SPEC).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def manifest(repo_root: Path) -> dict[str, Any]:
    return load_manifest(repo_root)


def test_every_remaining_template_has_a_section(spec: str) -> None:
    headings = [heading.split(". ", 1)[-1] for heading in sections(spec, 2)]
    for name in TEMPLATES:
        assert any(h.startswith(name) for h in headings), f"no section for {name}"


def test_every_archetype_in_a_table_is_in_the_mirror_with_the_stated_revision(
    spec: str, manifest: dict[str, Any]
) -> None:
    checked = 0
    for cells in table_rows(spec):
        first = unquote(cells[0])
        if not ARCHETYPE_ID.fullmatch(first) or len(cells) < 3:
            continue
        assert first in manifest["archetypes"], f"{first} is not in the mirror at 1801d13"
        assert unquote(cells[1]) == manifest["archetypes"][first]["revision"], first
        checked += 1
    assert checked >= 20


def test_every_archetype_the_document_names_is_in_the_mirror(
    spec: str, manifest: dict[str, Any]
) -> None:
    # Prose included, except where the document quotes an ID to say it is not
    # in the mirror: such lines carry the marker "(not in the mirror)".
    for line in spec.splitlines():
        if "(not in the mirror)" in line:
            continue
        for archetype_id in ARCHETYPE_ID.findall(line):
            assert archetype_id in manifest["archetypes"], archetype_id


def test_every_path_exists_in_its_archetype(spec: str, manifest: dict[str, Any]) -> None:
    checked = 0
    for heading, body in sections(spec, 4).items():
        archetype_id = unquote(heading.split()[0])
        if not ARCHETYPE_ID.fullmatch(archetype_id):
            continue
        entry = manifest["archetypes"][archetype_id]
        assert "nodes" in entry, f"{archetype_id}: not detailed in the manifest; regenerate it"
        paths = {node["path"] for node in entry["nodes"]}
        for cells in table_rows(body):
            path = unquote(cells[0])
            if not path.startswith("/"):
                continue
            assert path in paths, f"{archetype_id}: {path} is not a node path"
            # Every at-code the row names (in the path or the constraint) is
            # defined by this archetype.
            codes = set(AT_CODE.findall(" ".join(cells)))
            undefined = codes - set(entry["term_codes"])
            assert not undefined, f"{archetype_id} {path}: {sorted(undefined)}"
            checked += 1
    assert checked >= 60


def test_every_rule_named_exists(repo_root: Path, spec: str) -> None:
    rules = yaml.safe_load((repo_root / "rules/tier_model.yaml").read_text(encoding="utf-8"))
    known = {rule["id"] for rule in rules["rules"]}
    named = set(RULE_ID.findall(spec))
    assert named, "the document names no tier rule"
    assert named <= known, sorted(named - known)


def test_the_next_step_is_archetype_designer_with_an_account(spec: str) -> None:
    assert "Archetype Designer" in spec
    assert "account" in spec
