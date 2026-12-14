"""Unit tests for ``ehr_strata.data.templates`` (issue 5).

The upload logic is tested here against a small in-memory stand-in that
answers like EHRbase 2.40.0 does (201, then 409 for a known template ID, and
the stored OPT re-serialised). The real server is exercised by
``tests/integration/test_templates.py``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ehr_strata.data.templates import (
    InvalidTemplateError,
    UploadOutcome,
    canonical_xml,
    find_templates,
    parse_opt,
    upload_templates,
)
from ehr_strata.openehr import ConflictError, ValidationError

pytestmark = pytest.mark.anyio

IPS_DRAFT = Path("third_party/ckm/templates/international_patient_summary.opt")
MINIMAL = Path("third_party/ehrbase/test-templates/minimal_observation.opt")


def _opt(template_id: str, concept: str = "Synthetic") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<template xmlns="http://schemas.openehr.org/v1" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
        "  <language><terminology_id><value>ISO_639-1</value></terminology_id>"
        "<code_string>en</code_string></language>\n"
        '  <description><other_details id="licence">none</other_details></description>\n'
        f"  <uid><value>uid-{template_id}</value></uid>\n"
        f"  <template_id><value>{template_id}</value></template_id>\n"
        f"  <concept>{concept}</concept>\n"
        "  <definition><rm_type_name>COMPOSITION</rm_type_name>"
        "<node_id>at0000</node_id>"
        "<archetype_id><value>openEHR-EHR-COMPOSITION.minimal.v1</value></archetype_id>"
        '<term_definitions code="at0000"><items id="text">Minimal</items></term_definitions>'
        "</definition>\n"
        "</template>\n"
    )


class FakeServer:
    """Answers upload and fetch like EHRbase 2.40.0, with no network."""

    def __init__(self) -> None:
        self.stored: dict[str, str] = {}
        self.uploads = 0

    async def upload_template(self, opt_xml: str | bytes) -> str:
        self.uploads += 1
        text = opt_xml.decode("utf-8") if isinstance(opt_xml, bytes) else opt_xml
        template_id = parse_opt(text).template_id
        if template_id in self.stored:
            raise ConflictError(
                "POST /rest/openehr/v1/definition/template/adl1.4 -> 409 Conflict",
                status=409,
                method="POST",
                path_template="/rest/openehr/v1/definition/template/adl1.4",
                url="http://example.invalid/",
                server_error="Conflict",
                server_message="exists",
            )
        # EHRbase stores the document re-serialised: no XML declaration, no
        # comments, other namespace prefixes. The meaning is unchanged.
        self.stored[template_id] = ET.tostring(ET.fromstring(text.encode()), encoding="unicode")
        return template_id

    async def get_template_opt(self, template_id: str) -> str:
        return self.stored[template_id]


# --- parse_opt ------------------------------------------------------------------


def test_parse_opt_reads_identity_root_and_archetypes(repo_root: Path) -> None:
    # Read from the CKM IPS draft, the one template of the set since the two
    # SECTION templates were dropped (#121, ADR-0024).
    template = parse_opt((repo_root / IPS_DRAFT).read_bytes())
    assert template.template_id == "International Patient Summary"
    assert template.concept == "International Patient Summary"
    assert template.uid == "937fca6c-ec24-4c0f-8986-623843b6ebca"
    assert template.root_archetype_id == "openEHR-EHR-COMPOSITION.health_summary.v1"
    assert template.root_rm_type == "COMPOSITION"
    assert len(template.archetypes) == 40
    assert {
        "openEHR-EHR-COMPOSITION.health_summary.v1",
        "openEHR-EHR-SECTION.adhoc.v1",
        "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
        "openEHR-EHR-EVALUATION.adverse_reaction_risk.v1",
        "openEHR-EHR-EVALUATION.absence.v2",
    } <= set(template.archetypes)
    assert "at0002" in template.archetypes["openEHR-EHR-EVALUATION.problem_diagnosis.v1"]


def test_parse_opt_reads_a_composition_template(repo_root: Path) -> None:
    template = parse_opt((repo_root / MINIMAL).read_text(encoding="utf-8"))
    assert template.template_id == "minimal_observation.en.v1"
    assert template.root_rm_type == "COMPOSITION"
    assert template.root_archetype_id == "openEHR-EHR-COMPOSITION.minimal.v1"


@pytest.mark.parametrize(
    "document",
    [
        "not xml",
        "<template/>",
        '<other xmlns="http://schemas.openehr.org/v1"/>',
        '<template xmlns="http://schemas.openehr.org/v1"><template_id/></template>',
    ],
)
def test_parse_opt_refuses_what_is_not_an_operational_template(document: str) -> None:
    with pytest.raises(InvalidTemplateError):
        parse_opt(document)


# --- canonical_xml -----------------------------------------------------------------


def test_canonical_xml_ignores_declaration_comments_indentation_and_attribute_order() -> None:
    a = '<?xml version="1.0"?>\n<!-- generated -->\n<a x="1" y="2">\n  <b>t</b>\n</a>\n'
    b = '<a y="2" x="1"><b>t</b></a>'
    assert canonical_xml(a) == canonical_xml(b)


def test_canonical_xml_sees_a_changed_text() -> None:
    assert canonical_xml("<a><b>t</b></a>") != canonical_xml("<a><b>u</b></a>")


def test_canonical_xml_of_the_stored_form_equals_the_file(repo_root: Path) -> None:
    # Re-serialised as EHRbase does: declaration and comment gone, prefixes
    # changed (ElementTree writes ns0:). Text content, multi-line text included,
    # is kept as it is.
    data = (repo_root / IPS_DRAFT).read_bytes()
    reserialised = ET.tostring(ET.fromstring(data), encoding="unicode")
    assert reserialised != data.decode("utf-8")
    assert "<!--" not in reserialised
    assert canonical_xml(reserialised) == canonical_xml(data)


# --- find_templates ------------------------------------------------------------------


def test_find_templates_returns_the_opt_files_sorted(tmp_path: Path) -> None:
    for name in ["b.opt", "a.opt", "notes.md"]:
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert find_templates(tmp_path) == [tmp_path / "a.opt", tmp_path / "b.opt"]


def test_find_templates_refuses_an_empty_or_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        find_templates(tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        find_templates(tmp_path)


# --- upload_templates ----------------------------------------------------------------


async def test_upload_then_upload_again_reports_already_present(tmp_path: Path) -> None:
    (tmp_path / "one.opt").write_text(_opt("one.v1"), encoding="utf-8")
    (tmp_path / "two.opt").write_text(_opt("two.v1"), encoding="utf-8")
    server = FakeServer()
    first = await upload_templates(server, find_templates(tmp_path))
    assert [(r.template_id, r.outcome) for r in first] == [
        ("one.v1", UploadOutcome.UPLOADED),
        ("two.v1", UploadOutcome.UPLOADED),
    ]
    second = await upload_templates(server, find_templates(tmp_path))
    assert [r.outcome for r in second] == [UploadOutcome.ALREADY_PRESENT] * 2
    assert [r.path for r in second] == [tmp_path / "one.opt", tmp_path / "two.opt"]


async def test_a_different_template_under_a_known_id_is_a_conflict(tmp_path: Path) -> None:
    server = FakeServer()
    (tmp_path / "one.opt").write_text(_opt("one.v1", concept="First"), encoding="utf-8")
    await upload_templates(server, [tmp_path / "one.opt"])
    stored = server.stored["one.v1"]
    (tmp_path / "one.opt").write_text(_opt("one.v1", concept="Changed"), encoding="utf-8")
    (tmp_path / "two.opt").write_text(_opt("two.v1"), encoding="utf-8")
    results = await upload_templates(server, find_templates(tmp_path))
    assert [r.outcome for r in results] == [UploadOutcome.CONFLICT, UploadOutcome.UPLOADED]
    # Nothing was overwritten, and the other file was still uploaded.
    assert server.stored["one.v1"] == stored
    assert "two.v1" in server.stored


async def test_an_invalid_file_stops_before_anything_is_sent(tmp_path: Path) -> None:
    (tmp_path / "a.opt").write_text(_opt("a.v1"), encoding="utf-8")
    (tmp_path / "b.opt").write_text("<template/>", encoding="utf-8")
    server = FakeServer()
    with pytest.raises(InvalidTemplateError, match=r"b\.opt"):
        await upload_templates(server, find_templates(tmp_path))
    assert server.uploads == 0


async def test_a_server_refusal_is_not_hidden(tmp_path: Path) -> None:
    class Refusing(FakeServer):
        async def upload_template(self, opt_xml: str | bytes) -> str:
            raise ValidationError(
                "POST /rest/openehr/v1/definition/template/adl1.4 -> 400 Bad Request",
                status=400,
                method="POST",
                path_template="/rest/openehr/v1/definition/template/adl1.4",
                url="http://example.invalid/",
                server_error="Bad Request",
                server_message="no",
            )

    (tmp_path / "a.opt").write_text(_opt("a.v1"), encoding="utf-8")
    with pytest.raises(ValidationError):
        await upload_templates(Refusing(), find_templates(tmp_path))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
