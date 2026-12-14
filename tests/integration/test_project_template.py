"""The generated project template against the real EHRbase 2.40.0 (issue 134).

``third_party/ckm/templates/ehr_strata_project_summary.opt`` is generated from
the CKM mirror by ``scripts/build_project_template.py`` (ADR-0026). Here it is
uploaded with the template set, a minimal composition holding one entry of
each type is committed with EHRbase's default validation, read back,
flattened, and given to the tier rules of ``rules/tier_model.yaml`` (0.4).
Each composition holds only the entry under test: no filler entry makes a
rule fire. Every text value is synthetic and marked so.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.canonical import flatten
from ehr_strata.data.builders import (
    PROJECT_TEMPLATE_ID,
    AdverseReaction,
    BodyWeight,
    FamilyHistory,
    MedicationOrder,
    MedicationStatement,
    QualifiedProblem,
    VariantResult,
    WebTemplate,
    build_project_summary,
)
from ehr_strata.data.templates import find_templates, upload_templates
from ehr_strata.openehr import Ehr, OpenEhrClient
from ehr_strata.tiers import assign, load_rules

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATES = Path("third_party/ckm/templates")
NOW = datetime.now(UTC).replace(microsecond=0)
OLD = NOW - timedelta(days=400)


@dataclass(frozen=True)
class Case:
    """One entry, the archetype it is written as, and what the tier rules must do with it."""

    entry: dict[str, Any]
    archetype: str
    rule: str
    tier: int
    only: frozenset[int] | None = None
    qualifiers: dict[str, str] = field(default_factory=dict)


CASES = {
    "acute problem": Case(
        {"problem": QualifiedProblem("SYNTHETIC acute bronchitis", active="Active")},
        "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
        "T0-ACTIVE-PROBLEM",
        0,
        qualifiers={"active": "at0026"},
    ),
    "chronic problem": Case(
        {
            "problem": QualifiedProblem(
                "SYNTHETIC asthma", course_label="Chronic", episodicity="Ongoing"
            )
        },
        "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
        "T1-CHRONIC-OR-ONGOING-PROBLEM",
        1,
        qualifiers={"course_label": "at0079", "episodicity": "at0035"},
    ),
    "allergy": Case(
        {"adverse_reaction": AdverseReaction("SYNTHETIC penicillin", criticality="High")},
        "openEHR-EHR-EVALUATION.adverse_reaction_risk.v2",
        "T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY",
        1,
    ),
    "medication summary": Case(
        {"medication_statement": MedicationStatement("SYNTHETIC salbutamol")},
        "openEHR-EHR-EVALUATION.medication_summary.v1",
        "T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY",
        1,
    ),
    "indefinite order": Case(
        {
            "medication_order": MedicationOrder(
                "SYNTHETIC salbutamol inhaler", direction_duration="Indefinite"
            )
        },
        "openEHR-EHR-INSTRUCTION.medication_order.v3",
        "T1-LONG-TERM-MEDICATION",
        1,
        qualifiers={"direction_duration": "at0067"},
    ),
    "body weight": Case(
        {"body_weight": BodyWeight(70.5, "kg", NOW - timedelta(hours=2))},
        "openEHR-EHR-OBSERVATION.body_weight.v2",
        "T0-RECENT-OBSERVATION-OR-INSTRUCTION",
        0,
    ),
    "family history": Case(
        {"family_history": FamilyHistory("SYNTHETIC familial condition")},
        "openEHR-EHR-EVALUATION.family_history.v2",
        "T2-FAMILY-HISTORY",
        2,
        only=frozenset({2}),
    ),
    "variant result": Case(
        {
            "variant_result": VariantResult(
                "SYNTHETIC gene panel",
                "SYNTHETIC gene",
                "Heterozygous",
                NOW - timedelta(hours=3),
            )
        },
        "openEHR-EHR-OBSERVATION.laboratory_test_result.v1",
        "T2-GENOMIC-VARIANT",
        2,
        only=frozenset({2}),
    ),
}


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def template(client: OpenEhrClient, repo_root: Path) -> WebTemplate:
    await upload_templates(client, find_templates(repo_root / TEMPLATES))
    return WebTemplate.from_json(await client.get_web_template(PROJECT_TEMPLATE_ID))


@pytest.fixture
async def ehr(client: OpenEhrClient) -> Ehr:
    return await client.create_ehr()


async def _commit(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate, start_time: datetime, **entries: Any
) -> list[Any]:
    composition = build_project_summary(template, start_time=start_time, territory="GB", **entries)
    created = await client.create_composition(ehr.ehr_id, composition)
    version = await client.get_version(ehr.ehr_id, created.uid)
    assert version.data is not None
    result = flatten(version.data, ehr_id=ehr.ehr_id, time_committed=version.time_committed)
    return list(result.records)


async def test_ehrbase_accepts_the_template_with_every_entry_in_content(
    template: WebTemplate,
) -> None:
    assert template.root.node_id == "openEHR-EHR-COMPOSITION.health_summary.v1"
    content = {
        child.node_id: child
        for child in template.root.children
        if child.aql_path.startswith("/content")
    }
    assert set(content) == {case.archetype for case in CASES.values()}
    for child in content.values():
        assert (child.min, child.max) == (0, -1)
    # The filled slots are in the web template at the slot's path.
    paths = {node.aql_path for _, node in template.walk()}
    for path in (
        "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]/data[at0001]"
        "/items[openEHR-EHR-CLUSTER.problem_qualifier.v2]",
        "/content[openEHR-EHR-INSTRUCTION.medication_order.v3]/activities[at0001]"
        "/description[at0002]/items[openEHR-EHR-CLUSTER.therapeutic_direction.v1]",
        "/content[openEHR-EHR-OBSERVATION.laboratory_test_result.v1]/data[at0001]"
        "/events[at0002]/data[at0003]/items[openEHR-EHR-CLUSTER.laboratory_test_analyte.v1]"
        "/items[openEHR-EHR-CLUSTER.genomic_variant_result.v1]",
    ):
        assert path in paths, path


@pytest.mark.parametrize("name", sorted(CASES))
async def test_a_minimal_composition_of_each_entry_commits_and_reaches_its_tier(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate, name: str
) -> None:
    case = CASES[name]
    # Composition start long ago, so only the entry's own content can make
    # it current; T0-PAST-EVENT applies to every known entry in an event
    # composition outside the episode window.
    records = await _commit(client, ehr, template, OLD, **case.entry)

    (record,) = records
    assert record.provenance.archetype_node_id == case.archetype
    for key, code in case.qualifiers.items():
        assert record.qualifiers[key] == code, key
    assignment = assign(record, load_rules(), NOW)
    tiers = {int(tier) for tier in assignment.tiers}
    assert case.rule in assignment.rules_fired
    assert case.tier in tiers
    assert not any(rule.startswith("UNKNOWN-ARCHETYPE") for rule in assignment.rules_fired)
    if case.only is not None:
        assert tiers == case.only
    if name == "acute problem":
        assert 1 not in tiers
        assert assignment.band == "current"
    if name == "chronic problem":
        assert "T0-ACTIVE-PROBLEM" not in assignment.rules_fired


async def test_one_composition_with_every_entry_commits_and_reaches_tiers_0_1_and_2(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate
) -> None:
    entries: dict[str, Any] = {}
    for name, case in CASES.items():
        if name != "acute problem":
            entries.update(case.entry)
    records = await _commit(client, ehr, template, NOW - timedelta(days=1), **entries)

    archetypes = sorted(record.provenance.archetype_node_id for record in records)
    assert archetypes == sorted(
        case.archetype for name, case in CASES.items() if name != "acute problem"
    )
    rules = load_rules()
    tiers: set[int] = set()
    for record in records:
        tiers |= {int(tier) for tier in assign(record, rules, NOW).tiers}
    assert tiers == {0, 1, 2}


async def test_the_values_read_back_at_the_web_template_paths(
    client: OpenEhrClient, ehr: Ehr, template: WebTemplate
) -> None:
    composition = build_project_summary(
        template,
        start_time=NOW,
        territory="GB",
        **CASES["chronic problem"].entry,
        **CASES["indefinite order"].entry,
    )
    created = await client.create_composition(ehr.ehr_id, composition)
    selects = {
        ("problem_diagnosis", "problem_diagnosis_qualifier", "course_label"): "at0079",
        ("problem_diagnosis", "problem_diagnosis_qualifier", "episodicity"): "at0035",
        (
            "medication_order",
            "order",
            "therapeutic_direction",
            "direction_duration",
            "coded_text_value",
        ): "at0067",
    }
    for ids, code in selects.items():
        path = template.node(*ids).aql_path
        result = await client.query(
            f"SELECT c{path}/defining_code/code_string FROM EHR e CONTAINS COMPOSITION c "
            "WHERE c/uid/value = $uid",
            {"uid": created.uid},
        )
        assert [row[0] for row in result.rows] == [code], ids
