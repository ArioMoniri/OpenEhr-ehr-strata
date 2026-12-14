"""The composition builders against the real EHRbase 2.40.0 (issue 8).

The web template is fetched from the running server after the project's
templates are uploaded; the builder reads every path from it. Compositions
are committed with EHRbase's default validation settings
(``ehrbase.validation.*`` all on, see ADR-0004) and read back. Every text
value is synthetic and marked so.

Of the three project templates only "International Patient Summary" can hold
a composition with clinical content on EHRbase 2.40.0 (``templates/README.md``),
so that is the one committed here; the two SECTION templates are refused by
``builder_for`` with the reason (see the unit tests).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.canonical import flatten
from ehr_strata.data.builders import (
    IPS_TEMPLATE_ID,
    Allergy,
    BodyWeight,
    Problem,
    Relative,
    TemplateViolation,
    WebTemplate,
    build_international_patient_summary,
)
from ehr_strata.data.templates import find_templates, upload_templates
from ehr_strata.openehr import Ehr, OpenEhrClient
from ehr_strata.tiers import assign, load_rules

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATES = Path("third_party/ckm/templates")
NOW = datetime.now(UTC).replace(microsecond=0)
ALLERGY = "openEHR-EHR-EVALUATION.adverse_reaction_risk.v1"


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def template(client: OpenEhrClient, repo_root: Path) -> WebTemplate:
    await upload_templates(client, find_templates(repo_root / TEMPLATES))
    return WebTemplate.from_json(await client.get_web_template(IPS_TEMPLATE_ID))


@pytest.fixture
async def ehr(client: OpenEhrClient) -> Ehr:
    return await client.create_ehr()


def _summary(template: WebTemplate, **overrides: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "start_time": NOW - timedelta(days=1),
        "problems": [
            Problem("SYNTHETIC essential hypertension", onset=NOW - timedelta(days=3)),
            Problem(
                "SYNTHETIC familial hypercholesterolaemia",
                about=Relative("mother"),
                section="past_history_of_illnesses",
            ),
        ],
        "allergies": [Allergy("SYNTHETIC penicillin", criticality="High")],
        "body_weight": BodyWeight(72.5, "kg", NOW - timedelta(hours=2)),
        "territory": "GB",
    }
    arguments.update(overrides)
    return build_international_patient_summary(template, **arguments)


def _written_paths(node: Any, known: frozenset[str], path: str = "") -> Iterator[str]:
    """The path of every LOCATABLE in ``node``, as the web template writes it.

    A step carries the node's name where the web template's path does
    (siblings of one archetype, such as the IPS sections), else the node id
    alone. A step that matches neither is written with its name, which then
    is in no web template path.
    """
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        for child in value if isinstance(value, list) else [value]:
            if not isinstance(child, dict):
                continue
            if "archetype_node_id" not in child:
                yield from _written_paths(child, known, f"{path}/{key}")
                continue
            node_id = child["archetype_node_id"]
            name = child["name"]["value"].replace("'", "\\'")
            named = f"{path}/{key}[{node_id} and name/value='{name}']"
            plain = f"{path}/{key}[{node_id}]"
            child_path = named if named in known or plain not in known else plain
            yield child_path
            yield from _written_paths(child, known, child_path)


async def test_ehrbase_accepts_the_ips_builder_output(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate
) -> None:
    composition = _summary(template)

    created = await client.create_composition(ehr.ehr_id, composition)

    stored = (await client.get_composition(ehr.ehr_id, created.uid)).body
    assert stored is not None
    assert stored["category"]["defining_code"]["code_string"] == "433"
    assert stored["context"]["start_time"]["value"].startswith(
        (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    )


async def test_values_read_back_at_the_web_template_paths(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate
) -> None:
    created = await client.create_composition(ehr.ehr_id, _summary(template))
    paths = {
        ("problem_list", "problem_diagnosis", "problem_diagnosis_name"): (
            "SYNTHETIC essential hypertension"
        ),
        ("allergies_intolerances", "allergy_intolerance", "substance"): "SYNTHETIC penicillin",
    }
    for ids, expected in paths.items():
        aql_path = template.node(*ids).aql_path
        result = await client.query(
            f"SELECT c{aql_path}/value FROM EHR e CONTAINS COMPOSITION c WHERE c/uid/value = $uid",
            {"uid": created.uid},
        )
        assert [row[0] for row in result.rows] == [expected]

    weight_path = template.node("vital_signs", "body_weight", "any_event", "weight").aql_path
    result = await client.query(
        f"SELECT c{weight_path}/magnitude, c{weight_path}/units "
        "FROM EHR e CONTAINS COMPOSITION c WHERE c/uid/value = $uid",
        {"uid": created.uid},
    )
    assert [list(row) for row in result.rows] == [[72.5, "kg"]]


async def test_the_relative_entry_is_stored_with_party_related(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate
) -> None:
    created = await client.create_composition(ehr.ehr_id, _summary(template))
    path = template.node("past_history_of_illnesses", "problem_diagnosis").aql_path
    result = await client.query(
        f"SELECT c{path}/subject FROM EHR e CONTAINS COMPOSITION c WHERE c/uid/value = $uid",
        {"uid": created.uid},
    )
    ((subject,),) = result.rows
    assert subject["_type"] == "PARTY_RELATED"
    assert subject["relationship"]["defining_code"]["code_string"] == "10"
    assert subject["relationship"]["defining_code"]["terminology_id"]["value"] == "openehr"


async def test_every_archetype_path_written_is_from_the_web_template(
    template: WebTemplate,
) -> None:
    composition = _summary(template)
    known = template.locatable_paths()

    written = list(_written_paths(composition, known))
    assert len(written) > 10
    for path in written:
        assert path in known, path
    # The sections are told apart by name, and each name is the web template's.
    sections = {path for path in written if "]/" not in path}
    assert sections == {
        template.node(section).aql_path
        for section in (
            "medication_summary",
            "allergies_intolerances",
            "problem_list",
            "past_history_of_illnesses",
            "vital_signs",
        )
    }


async def test_one_committed_composition_reaches_tiers_0_1_and_2(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate
) -> None:
    created = await client.create_composition(ehr.ehr_id, _summary(template))
    version = await client.get_version(ehr.ehr_id, created.uid)
    assert version.data is not None
    result = flatten(version.data, ehr_id=ehr.ehr_id, time_committed=version.time_committed)
    rules = load_rules()
    tiers_by_archetype: dict[str, set[int]] = {}
    for record in result.records:
        assignment = assign(record, rules, NOW)
        tiers = {int(tier) for tier in assignment.tiers}
        tiers_by_archetype.setdefault(record.provenance.archetype_node_id, set()).update(tiers)
        if record.subject_is_relative:
            assert tiers == {2}
        if record.provenance.archetype_node_id == ALLERGY:
            # Tier 1 by its archetype (issue 120), no longer an unknown one.
            assert "T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY" in assignment.rules_fired
            assert not any(r.startswith("UNKNOWN-ARCHETYPE") for r in assignment.rules_fired)

    assert set().union(*tiers_by_archetype.values()) == {0, 1, 2}
    assert 1 in tiers_by_archetype[ALLERGY]
    # No problem reaches Tier 1: the template's problem_qualifier.v1 carries
    # no course label (at0077) and no episodicity (at0001), ADR-0016.
    assert 1 not in tiers_by_archetype["openEHR-EHR-EVALUATION.problem_diagnosis.v1"]


async def test_wrong_units_raise_before_anything_is_sent(template: WebTemplate) -> None:
    with pytest.raises(TemplateViolation, match="unit"):
        _summary(template, body_weight=BodyWeight(72.5, "cm", NOW))


async def test_a_missing_mandatory_section_raises_before_anything_is_sent(
    template: WebTemplate,
) -> None:
    with pytest.raises(TemplateViolation, match="mandatory"):
        _summary(template, allergies=[])


async def test_two_problems_in_one_section_raise(template: WebTemplate) -> None:
    with pytest.raises(TemplateViolation, match="already"):
        _summary(
            template,
            problems=[Problem("SYNTHETIC one"), Problem("SYNTHETIC two")],
        )


async def test_the_ips_builder_refuses_an_absence_text_that_is_not_fixed(
    client: OpenEhrClient, template: WebTemplate
) -> None:
    document = await client.get_web_template(template.template_id)
    node = _child(document["tree"], "medication_summary", "absence_of_information")
    statement = _child(node, "absence_statement")
    statement["inputs"][0]["listOpen"] = True
    with pytest.raises(TemplateViolation, match="absence statement"):
        _summary(WebTemplate.from_json(document))


async def test_onset_criticality_and_the_allergy_relative_are_stored(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate
) -> None:
    onset = NOW - timedelta(days=3)
    created = await client.create_composition(
        ehr.ehr_id,
        _summary(
            template,
            allergies=[
                Allergy("SYNTHETIC penicillin", criticality="High", about=Relative("father"))
            ],
        ),
    )
    selects = {
        "onset": template.node("problem_list", "problem_diagnosis", "date_time_of_onset"),
        "criticality": template.node(
            "allergies_intolerances", "allergy_intolerance", "criticality"
        ),
    }
    entry = template.node("allergies_intolerances", "allergy_intolerance").aql_path
    result = await client.query(
        f"SELECT c{selects['onset'].aql_path}/value, "
        f"c{selects['criticality'].aql_path}/value, "
        f"c{selects['criticality'].aql_path}/defining_code/code_string, "
        f"c{entry}/subject "
        "FROM EHR e CONTAINS COMPOSITION c WHERE c/uid/value = $uid",
        {"uid": created.uid},
    )
    ((onset_value, label, code, subject),) = result.rows
    assert datetime.fromisoformat(onset_value) == onset
    assert label == "High"
    criticality_codes = selects["criticality"].inputs[0]["list"]
    assert code == next(item["value"] for item in criticality_codes if item["label"] == "High")
    assert subject["_type"] == "PARTY_RELATED"
    assert subject["relationship"]["defining_code"]["code_string"] == "9"
    assert subject["relationship"]["value"] == "father"


def _child(node: dict[str, Any], *ids: str) -> dict[str, Any]:
    for child_id in ids:
        node = next(c for c in node["children"] if c["id"] == child_id)
    return node
