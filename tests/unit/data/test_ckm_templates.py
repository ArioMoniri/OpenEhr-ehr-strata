"""Acceptance tests for the CKM template set, offline (issue 5).

Criterion 2: ``third_party/ckm/`` has its own LICENSE (CC BY-SA 4.0) and an
    attribution file listing each archetype with the CKM-mirror commit it came
    from.
Criterion 3: each OPT is parsed and every archetype ID it uses exists in the
    pinned CKM mirror with the recorded revision. The template set is the 2020
    IPS draft composition template alone, chosen by the owner on 2026-12-14
    although it is built on superseded archetypes (ADR-0024): its archetypes
    that are not in the mirror at the pinned commit are each recorded with the
    last mirror commit that held them, and its at-code drift is recorded
    exactly. The two SECTION-rooted IPS templates were dropped on 2026-12-14
    (#121, ADR-0024): EHRbase 2.40.0 commits no clinical composition against
    them.

The mirror is not vendored. ``third_party/ckm/mirror_manifest.json``, written by
``scripts/build_ckm_manifest.py`` from the mirror at the pinned commit, holds
what these tests compare against, so they need no network.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.data.templates import parse_opt
from support.ckm import (
    MIRROR_COMMIT,
    load_attribution,
    load_manifest,
    superseded_rows,
    undefined_at_codes,
)

CKM = Path("third_party/ckm")
TEMPLATES = CKM / "templates"
# The two SECTION-rooted CKM IPS templates, dropped on 2026-12-14 (#121,
# ADR-0024). Nothing of them may remain in the template set or its attribution.
DROPPED_TEMPLATES = {
    "ips_problem_list.opt": ("IPS Problem List", "1013.26.1363"),
    "ips_allergies_and_intolerances.opt": ("IPS Allergies and Intolerances", "1013.26.1365"),
}
# The 2020 IPS draft composition template, CKM 1013.26.376, chosen by the owner
# on 2026-12-14 although it is built on superseded archetypes (ADR-0024).
IPS_FILE = "international_patient_summary.opt"
IPS_ID = "International Patient Summary"
# The project template generated from the mirror by
# scripts/build_project_template.py (#134, ADR-0026).
PROJECT_FILE = "ehr_strata_project_summary.opt"
PROJECT_ID = "ehr_strata.project_summary.v0"
EXPECTED_TEMPLATE_IDS = {IPS_FILE: IPS_ID, PROJECT_FILE: PROJECT_ID}
# The archetypes of the IPS draft that are not in the mirror at the pinned
# commit (ADR-0005 amendment of 2026-12-13, ADR-0024). Read from the OPT and
# the mirror's history, not chosen.
IPS_NOT_IN_MIRROR = {
    "openEHR-EHR-CLUSTER.dosage.v1",
    "openEHR-EHR-CLUSTER.imaging_finding.v0",
    "openEHR-EHR-CLUSTER.medication.v1",
    "openEHR-EHR-CLUSTER.multimedia_source.v0",
    "openEHR-EHR-CLUSTER.problem_qualifier.v1",
    "openEHR-EHR-EVALUATION.advance_care_directive.v1",
    "openEHR-EHR-EVALUATION.adverse_reaction_risk.v1",
    "openEHR-EHR-EVALUATION.limitation_of_treatment.v0",
    "openEHR-EHR-EVALUATION.tobacco_smoking_summary.v1",
    "openEHR-EHR-OBSERVATION.exclusion_pregnancy.v0",
    "openEHR-EHR-OBSERVATION.imaging_exam_result.v0",
}
ADR = Path("docs/adr/0024-ips-draft-template.md")


@pytest.fixture(scope="module")
def manifest(repo_root: Path) -> dict[str, Any]:
    return load_manifest(repo_root)


@pytest.fixture(scope="module")
def opt_files(repo_root: Path) -> list[Path]:
    files = sorted((repo_root / TEMPLATES).glob("*.opt"))
    assert files, f"no OPT in {TEMPLATES}"
    return files


# --- criterion 2: licence and attribution ------------------------------------


def test_ckm_directory_has_the_cc_by_sa_4_licence_text(repo_root: Path) -> None:
    licence = (repo_root / CKM / "LICENSE").read_text(encoding="utf-8")
    assert "Attribution-ShareAlike 4.0 International Public License" in licence
    # The legal code, not a pointer to it: its last section is present.
    assert "Section 8 -- Interpretation." in licence


def test_every_opt_and_only_those_are_attributed(repo_root: Path, opt_files: list[Path]) -> None:
    attribution = load_attribution(repo_root)
    assert set(attribution) == {path.name for path in opt_files}


def test_the_template_set_is_the_ips_draft_and_the_project_template(
    opt_files: list[Path],
) -> None:
    found = {path.name: parse_opt(path.read_bytes()).template_id for path in opt_files}
    assert found == EXPECTED_TEMPLATE_IDS


@pytest.mark.parametrize("name", sorted(EXPECTED_TEMPLATE_IDS))
def test_attribution_lists_exactly_the_archetypes_of_the_opt(repo_root: Path, name: str) -> None:
    entry = load_attribution(repo_root)[name]
    template = parse_opt((repo_root / TEMPLATES / name).read_bytes())
    assert set(entry.archetypes) == set(template.archetypes)
    superseded = IPS_NOT_IN_MIRROR if name == IPS_FILE else set()
    for archetype_id, row in entry.archetypes.items():
        at_pinned = row["commit"] in {MIRROR_COMMIT[:7], MIRROR_COMMIT}
        assert at_pinned == (archetype_id not in superseded), archetype_id


def test_ips_draft_attribution_records_source_and_the_missing_licence(repo_root: Path) -> None:
    entry = load_attribution(repo_root)[IPS_FILE]
    data = (repo_root / TEMPLATES / IPS_FILE).read_bytes()
    template = parse_opt(data)
    assert entry.fields["SHA-256"] == hashlib.sha256(data).hexdigest()
    assert entry.fields["SHA-256"] == (
        "981c66aa2b30e7ef686ab02859f65da773c1d97fbe97adc64935e15ebf1b08ad"
    )
    assert entry.fields["Template ID"] == template.template_id == IPS_ID
    assert entry.fields["Template UID"] == template.uid
    assert entry.fields["Root archetype"] == template.root_archetype_id
    assert template.root_archetype_id == "openEHR-EHR-COMPOSITION.health_summary.v1"
    assert entry.fields["CKM ID"] == "1013.26.376"
    assert entry.fields["Source"] == "https://ckm.openehr.org/ckm/rest/v1/templates/1013.26.376/opt"
    assert entry.fields["CKM status"] == "DRAFT"
    assert entry.fields["CKM asset version"].startswith("1 ")
    assert entry.fields["Retrieved"] == "2026-12-14"
    # The file states no licence; the attribution says so rather than invent one.
    assert template.other_details["licence"] == ""
    assert entry.fields["Licence stated in the file"] == "none"
    assert entry.fields["Licence"] == "CC BY-SA 4.0"


def test_project_template_attribution_records_the_generator_and_its_licence(
    repo_root: Path,
) -> None:
    entry = load_attribution(repo_root)[PROJECT_FILE]
    data = (repo_root / TEMPLATES / PROJECT_FILE).read_bytes()
    template = parse_opt(data)
    assert entry.fields["SHA-256"] == hashlib.sha256(data).hexdigest()
    assert entry.fields["Template ID"] == template.template_id == PROJECT_ID
    assert entry.fields["Template UID"] == template.uid
    assert entry.fields["Root archetype"] == template.root_archetype_id
    assert entry.fields["Generator"] == "scripts/build_project_template.py"
    assert MIRROR_COMMIT in entry.fields["Source"]
    assert template.other_details["licence"] == "CC BY-SA 4.0"
    assert entry.fields["Licence"] == "CC BY-SA 4.0"
    # Every archetype is in the mirror at the pinned commit, and every
    # archetype states CC BY-SA 4.0.
    assert superseded_rows(repo_root, PROJECT_FILE) == {}
    assert all(row["commit"] == MIRROR_COMMIT[:7] for row in entry.archetypes.values())


def test_project_template_uses_only_at_codes_the_archetypes_define(
    repo_root: Path, manifest: dict[str, Any]
) -> None:
    template = parse_opt((repo_root / TEMPLATES / PROJECT_FILE).read_bytes())
    recorded = undefined_at_codes(repo_root, PROJECT_FILE)
    assert set(recorded) == set(template.archetypes)
    for archetype_id, codes in template.archetypes.items():
        defined = set(manifest["archetypes"][archetype_id]["term_codes"])
        assert codes <= defined, archetype_id
        assert recorded[archetype_id] == set(), archetype_id


def test_ips_draft_superseded_archetypes_are_recorded_against_the_mirror_history(
    repo_root: Path, manifest: dict[str, Any]
) -> None:
    template = parse_opt((repo_root / TEMPLATES / IPS_FILE).read_bytes())
    missing = {a for a in template.archetypes if a not in manifest["archetypes"]}
    assert missing == IPS_NOT_IN_MIRROR
    rows = superseded_rows(repo_root, IPS_FILE)
    assert set(rows) == IPS_NOT_IN_MIRROR
    adr = (repo_root / ADR).read_text(encoding="utf-8")
    for archetype_id, row in rows.items():
        assert f"`{archetype_id}`" in adr, archetype_id
        successor = row["successor"]
        if successor != "none":
            # The successor named is in the mirror at the pinned commit.
            assert successor in manifest["archetypes"], archetype_id
            assert successor.rsplit(".v", 1)[0] == archetype_id.rsplit(".v", 1)[0]
        if archetype_id == "openEHR-EHR-CLUSTER.multimedia_source.v0":
            assert row["removed_in"] == "never in the mirror"
        else:
            assert re.fullmatch(r"`[0-9a-f]{8}` \(\d{4}-\d{2}-\d{2}\)", row["removed_in"])


def test_ips_draft_at_code_drift_is_recorded_exactly(
    repo_root: Path, manifest: dict[str, Any]
) -> None:
    # For each archetype that is in the mirror, the at-codes the OPT uses that
    # the archetype at the pinned commit does not define are listed, exactly.
    template = parse_opt((repo_root / TEMPLATES / IPS_FILE).read_bytes())
    recorded = undefined_at_codes(repo_root, IPS_FILE)
    for archetype_id, codes in template.archetypes.items():
        if archetype_id in IPS_NOT_IN_MIRROR:
            continue
        defined = set(manifest["archetypes"][archetype_id]["term_codes"])
        assert recorded[archetype_id] == codes - defined, archetype_id
    drifted = {a for a, codes in recorded.items() if codes and a not in IPS_NOT_IN_MIRROR}
    assert drifted == {
        "openEHR-EHR-EVALUATION.pregnancy_summary.v0",
        "openEHR-EHR-INSTRUCTION.service_request.v1",
    }


def test_attribution_states_the_mirror_licence_mismatch(repo_root: Path) -> None:
    text = (repo_root / CKM / "ATTRIBUTION.md").read_text(encoding="utf-8")
    assert "Creative Commons Attribution-ShareAlike 3.0 Unported" in text
    assert "Creative Commons Attribution-ShareAlike 4.0 International" in text


# --- criterion 3: every archetype at the pinned commit -------------------------


def test_manifest_is_of_the_pinned_mirror_commit(manifest: dict[str, Any]) -> None:
    assert manifest["repository"] == "https://github.com/openEHR/CKM-mirror"
    assert manifest["commit"] == MIRROR_COMMIT
    assert manifest["adl_file_count"] == len(manifest["archetypes"]) == 691


@pytest.mark.parametrize("name", sorted(EXPECTED_TEMPLATE_IDS))
def test_every_archetype_of_the_opt_is_in_the_mirror_with_the_recorded_revision(
    repo_root: Path, manifest: dict[str, Any], name: str
) -> None:
    # For the IPS draft, every archetype except the recorded superseded ones.
    template = parse_opt((repo_root / TEMPLATES / name).read_bytes())
    recorded = load_attribution(repo_root)[name].archetypes
    assert template.archetypes, "the OPT names no archetype"
    for archetype_id in template.archetypes:
        if name == IPS_FILE and archetype_id in IPS_NOT_IN_MIRROR:
            continue
        assert archetype_id in manifest["archetypes"], f"{archetype_id} is not in the mirror"
        in_mirror = manifest["archetypes"][archetype_id]
        assert recorded[archetype_id]["revision"] == in_mirror["revision"], archetype_id
        assert recorded[archetype_id]["lifecycle_state"] == in_mirror["lifecycle_state"]
        assert recorded[archetype_id]["path"] == in_mirror["path"], archetype_id


def test_ehrbase_test_template_is_not_ckm_content(repo_root: Path) -> None:
    # The EHRbase test template stays outside third_party/ckm/: its archetypes
    # are not in the mirror.
    manifest = load_manifest(repo_root)
    path = repo_root / "third_party/ehrbase/test-templates/minimal_observation.opt"
    template = parse_opt(path.read_bytes())
    assert not set(template.archetypes) & set(manifest["archetypes"])


# --- #121: the SECTION templates are dropped -----------------------------------


@pytest.mark.parametrize(
    "document",
    [
        "third_party/ckm/ATTRIBUTION.md",
        "NOTICE",
        "templates/README.md",
    ],
)
def test_no_dropped_template_is_still_distributed_or_attributed(
    repo_root: Path, document: str
) -> None:
    text = (repo_root / document).read_text(encoding="utf-8")
    for name, (template_id, ckm_id) in DROPPED_TEMPLATES.items():
        assert not (repo_root / TEMPLATES / name).exists(), name
        assert name not in text, (document, name)
        assert ckm_id not in text, (document, ckm_id)
        assert f"`{template_id}`" not in text, (document, template_id)


def test_the_drop_is_recorded_in_adr_0024_and_pointed_to_from_adr_0005(repo_root: Path) -> None:
    adr = (repo_root / ADR).read_text(encoding="utf-8")
    assert "#121" in adr
    for _name, (template_id, ckm_id) in DROPPED_TEMPLATES.items():
        assert ckm_id in adr, template_id
    pointer = (repo_root / "docs/adr/0005-templates.md").read_text(encoding="utf-8")
    assert "#121" in pointer
    assert "ADR-0024" in pointer
