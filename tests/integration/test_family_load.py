"""The hereditary generator against the real EHRbase 2.40.0 (issue 12).

A family is generated from the variant catalogue and loaded: one EHR per
member, and in the proband's EHR one family history entry per affected
relative, whose subject is that relative (``PARTY_RELATED``). The entries are
read back, flattened and tiered, and the relative links are checked against
them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.canonical import flatten
from ehr_strata.contracts.links import EntryRef
from ehr_strata.data.builders import IPS_TEMPLATE_ID, WebTemplate
from ehr_strata.data.builders.terminology import RELATIONSHIPS
from ehr_strata.data.families import eligible_loci, generate_family, load_family
from ehr_strata.data.templates import find_templates, upload_templates
from ehr_strata.data.variants import load_catalogue, load_conditions
from ehr_strata.openehr import OpenEhrClient
from ehr_strata.tiers import assign, load_rules

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEMPLATES = Path("third_party/ckm/templates")
NOW = datetime.now(UTC).replace(microsecond=0)
DOMINANT = [
    locus
    for locus in eligible_loci(load_catalogue(), load_conditions())
    if locus.mode == "autosomal_dominant"
]


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def template(client: OpenEhrClient, repo_root: Path) -> WebTemplate:
    await upload_templates(client, find_templates(repo_root / TEMPLATES))
    return WebTemplate.from_json(await client.get_web_template(IPS_TEMPLATE_ID))


async def test_a_family_loads_as_separate_ehrs_with_relative_entries(
    client: OpenEhrClient, template: WebTemplate
) -> None:
    family = generate_family(12, DOMINANT, n_children=2, de_novo_rate=0.0)
    affected = {
        member.member_id
        for member in family.members
        if member.member_id != family.proband_id and family.is_affected(member.member_id)
    }
    assert affected, "the seed must give an affected relative"

    loaded = await load_family(
        client, template, family, start_time=NOW - timedelta(days=1), territory="GB"
    )

    # Each member is a separate EHR.
    assert set(loaded.ehr_ids) == {member.member_id for member in family.members}
    assert len(set(loaded.ehr_ids.values())) == len(family.members)
    for ehr_id in loaded.ehr_ids.values():
        assert (await client.get_ehr(ehr_id)).ehr_id == ehr_id

    proband_ehr = loaded.ehr_ids[family.proband_id]
    # All of the relative entries (at most two here) are in one composition.
    assert len(loaded.proband_compositions) == 1
    rules = load_rules()
    relative_records = {}
    filler_tiers: dict[EntryRef, set[int]] = {}
    filler_archetypes: dict[str, set[int]] = {}
    for uid in loaded.proband_compositions:
        version = await client.get_version(proband_ehr, uid)
        assert version.data is not None
        result = flatten(version.data, ehr_id=proband_ehr, time_committed=version.time_committed)
        for record in result.records:
            tiers = {int(t) for t in assign(record, rules, NOW).tiers}
            ref = EntryRef.of_record(record)
            if record.subject_is_relative:
                assert tiers == {2}
                relative_records[ref] = record
            else:
                filler_tiers[ref] = tiers
                filler_archetypes[record.provenance.archetype_node_id] = tiers
    # Every other record is the template's mandatory filler, marked as such,
    # about the proband: the allergy reaches Tier 0 and Tier 1 (tier model
    # 0.4), the medication absence statement Tier 0 only.
    assert set(filler_tiers) == set(loaded.filler_entries)
    assert len(filler_tiers) == 2
    assert filler_archetypes == {
        "openEHR-EHR-EVALUATION.adverse_reaction_risk.v1": {0, 1},
        "openEHR-EHR-EVALUATION.absence.v2": {0},
    }, filler_archetypes

    # One link per affected relative, naming exactly that relative's entry.
    assert {link.relative_ehr_id for link in loaded.links} == {
        loaded.ehr_ids[member_id] for member_id in affected
    }
    named = [ref for link in loaded.links for ref in link.proband_entries]
    assert sorted(named, key=str) == sorted(relative_records, key=str)
    for link in loaded.links:
        member_id = next(m for m, e in loaded.ehr_ids.items() if e == link.relative_ehr_id)
        assert link.proband_ehr_id == proband_ehr
        assert link.disclosure_allowed is family.disclosure_allowed[member_id]
        assert link.relationship_terminology == "openehr"
        assert link.relationship_code == RELATIONSHIPS[family.relationship_to_proband(member_id)]
        for ref in link.proband_entries:
            record = relative_records[ref]
            assert record.relationship is not None
            assert record.relationship.code == link.relationship_code
            assert family.locus.condition.disease_curie in str(record.model_dump())

    assert loaded.ground_truth == family.ground_truth()
