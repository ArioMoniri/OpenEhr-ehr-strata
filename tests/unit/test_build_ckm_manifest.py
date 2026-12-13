"""Unit tests for ``scripts/build_ckm_manifest.py`` (issue 5).

The script is run against the real mirror by hand (``--mirror DIR --verify``);
here its ADL reading is checked on a small archetype written for the test, and
the committed manifest is checked to be what the script writes.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ADL = """﻿archetype (adl_version=1.4; uid=00000000-0000-0000-0000-000000000000)
\topenEHR-EHR-EVALUATION.synthetic_test.v1

concept
\t[at0000]\t-- Synthetic test
language
\toriginal_language = <[ISO_639-1::en]>
description
\tlifecycle_state = <"in_development">
\tother_details = <
\t\t["licence"] = <"none">
\t\t["revision"] = <"0.0.1-alpha">
\t>
definition
\tEVALUATION[at0000] matches {\t-- Synthetic test
\t\tdata matches {
\t\t\tITEM_TREE[at0001] matches {\t-- Tree
\t\t\t\titems cardinality matches {1..*; unordered} matches {
\t\t\t\t\tELEMENT[at0002] occurrences matches {0..1} matches {\t-- Name -- with dashes
\t\t\t\t\t\tvalue matches {
\t\t\t\t\t\t\tDV_CODED_TEXT matches {
\t\t\t\t\t\t\t\tdefining_code matches {
\t\t\t\t\t\t\t\t\t[local::
\t\t\t\t\t\t\t\t\tat0003,\t-- One
\t\t\t\t\t\t\t\t\tat0004]\t-- Two
\t\t\t\t\t\t\t\t}
\t\t\t\t\t\t\t}
\t\t\t\t\t\t}
\t\t\t\t\t}
\t\t\t\t\tallow_archetype CLUSTER[at0005] occurrences matches {0..*} matches {\t-- Slot
\t\t\t\t\t\tinclude
\t\t\t\t\t\t\tarchetype_id/value matches {/openEHR-EHR-CLUSTER\\.a(-[a-z]+)*\\.v1/}
\t\t\t\t\t}
\t\t\t\t\tCLUSTER[at0006] occurrences matches {0..*} matches {\t-- Group
\t\t\t\t\t\titems cardinality matches {1..*; unordered} matches {
\t\t\t\t\t\t\tELEMENT[at0007] matches {\t-- Inner
\t\t\t\t\t\t\t\tvalue matches {
\t\t\t\t\t\t\t\t\tDV_TEXT matches {*}
\t\t\t\t\t\t\t\t}
\t\t\t\t\t\t\t}
\t\t\t\t\t\t}
\t\t\t\t\t}
\t\t\t\t}
\t\t\t}
\t\t}
\t}
ontology
\tterm_definitions = <
\t\t["de"] = <
\t\t\titems = <
\t\t\t\t["at0000"] = <
\t\t\t\t\ttext = <"Synthetischer Test">
\t\t\t\t\tdescription = <"*">
\t\t\t\t>
\t\t\t>
\t\t>
\t\t["en"] = <
\t\t\titems = <
\t\t\t\t["at0000"] = <
\t\t\t\t\ttext = <"Synthetic test">
\t\t\t\t\tdescription = <"*">
\t\t\t\t>
\t\t\t\t["at0001"] = <text = <"Tree"> description = <"*">>
\t\t\t\t["at0002"] = <text = <"Name"> description = <"*">>
\t\t\t\t["at0003"] = <text = <"One"> description = <"*">>
\t\t\t\t["at0004"] = <text = <"Two"> description = <"*">>
\t\t\t\t["at0005"] = <text = <"Slot"> description = <"*">>
\t\t\t\t["at0006"] = <text = <"Group"> description = <"*">>
\t\t\t\t["at0007"] = <text = <"Inner \\"quoted\\""> description = <"*">>
\t\t\t>
\t\t>
\t>
"""


@pytest.fixture(scope="module")
def script(repo_root: Path) -> ModuleType:
    path = repo_root / "scripts" / "build_ckm_manifest.py"
    spec = importlib.util.spec_from_file_location("build_ckm_manifest", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_header_revision_and_codes(script: ModuleType) -> None:
    assert script.archetype_id_of(ADL) == "openEHR-EHR-EVALUATION.synthetic_test.v1"
    assert script.term_codes(ADL) == [f"at000{n}" for n in range(8)]
    texts = script.english_texts(ADL)
    assert texts["at0000"] == "Synthetic test"
    assert texts["at0007"] == 'Inner "quoted"'


def test_definition_paths(script: ModuleType) -> None:
    nodes = {node["path"]: node for node in script.definition_nodes(ADL)}
    assert list(nodes) == [
        "/",
        "/data[at0001]",
        "/data[at0001]/items[at0002]",
        "/data[at0001]/items[at0005]",
        "/data[at0001]/items[at0006]",
        "/data[at0001]/items[at0006]/items[at0007]",
    ]
    assert nodes["/data[at0001]/items[at0002]"]["occurrences"] == "0..1"
    assert nodes["/data[at0001]/items[at0002]"]["text"] == "Name -- with dashes"
    assert nodes["/data[at0001]/items[at0005]"]["slot_includes"] == [
        "openEHR-EHR-CLUSTER\\.a(-[a-z]+)*\\.v1"
    ]
    assert nodes["/data[at0001]/items[at0006]/items[at0007]"]["occurrences"] == "1..1"


def test_build_manifest(script: ModuleType) -> None:
    data = ADL.encode("utf-8")
    path = "local/archetypes/entry/evaluation/openEHR-EHR-EVALUATION.synthetic_test.v1.adl"
    manifest = script.build_manifest(
        [(path, "blob", data)],
        "c" * 40,
        "2026-12-10T08:15:31+01:00",
        {"openEHR-EHR-EVALUATION.synthetic_test.v1"},
    )
    entry = manifest["archetypes"]["openEHR-EHR-EVALUATION.synthetic_test.v1"]
    assert entry["revision"] == "0.0.1-alpha"
    assert entry["lifecycle_state"] == "in_development"
    assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    # English texts from the ontology replace the definition comments.
    assert entry["nodes"][2]["text"] == "Name"
    with pytest.raises(ValueError, match="header declares"):
        script.build_manifest([("x/other.adl", "blob", data)], "c" * 40, "", set())


def test_committed_manifest_is_in_the_scripts_format(repo_root: Path, script: ModuleType) -> None:
    text = (repo_root / "third_party/ckm/mirror_manifest.json").read_text(encoding="utf-8")
    assert script.render(json.loads(text)) == text
    manifest = json.loads(text)
    assert manifest["commit"] == script.MIRROR_COMMIT
    # The detailed set is what the committed OPTs and the template spec name,
    # of the archetypes that are in the mirror (the spec also names some that
    # are not, to say so).
    named = script.detailed_archetypes(
        repo_root / "third_party/ckm/templates", repo_root / "docs/templates/TEMPLATE_SPEC.md"
    )
    assert set(manifest["detailed"]) == named & set(manifest["archetypes"])
    assert {
        archetype_id for archetype_id, entry in manifest["archetypes"].items() if "nodes" in entry
    } == set(manifest["detailed"])
