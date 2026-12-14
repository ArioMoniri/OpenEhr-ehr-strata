"""Write a generated family to EHRbase (issue 12, ADR-0012).

Each member becomes a separate EHR. The proband's EHR gets one family
history entry per affected relative: a problem/diagnosis whose subject is the
relative (``PARTY_RELATED``) and whose name states the locus's condition,
title and MONDO CURIE from the GenCC per-condition table. The tier model puts
it in Tier 2 (rule T2-RELATIVE-SUBJECT). Each entry is in its own "International
Patient Summary" composition, so every composition's one relative entry is
told apart without relying on names.

The only committable template, the 2020 IPS draft (ADR-0024), holds neither
``EVALUATION.family_history`` nor ``CLUSTER.genomic_variant_result``. So the
family history entry is the IPS ``problem_diagnosis`` about the relative, and
no variant result is written to any EHR: the variant, and who carries it, is
in the ground truth only. The template's mandatory sections are filled with
the fixed medication absence statement and an allergy entry whose substance
is ``SYNTHETIC no allergy recorded``.

One ``RelativeLink`` is returned per relative with an entry, naming that entry
by ``EntryRef`` and carrying the relative's disclosure flag.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from ehr_strata.canonical import flatten
from ehr_strata.contracts.links import EntryRef, RelativeLink
from ehr_strata.data.builders import (
    Allergy,
    Problem,
    Relative,
    WebTemplate,
    build_international_patient_summary,
)
from ehr_strata.data.builders.terminology import OPENEHR, RELATIONSHIPS
from ehr_strata.data.families.inheritance import Family
from ehr_strata.openehr import OpenEhrClient

NO_ALLERGY = "SYNTHETIC no allergy recorded"
"""Substance of the allergy entry the template's mandatory section needs."""


@dataclass(frozen=True)
class LoadedFamily:
    """What loading a family wrote."""

    ehr_ids: Mapping[str, UUID]
    """Member ID to EHR ID; one EHR per member."""
    proband_compositions: tuple[str, ...]
    """Version UIDs of the proband's family history compositions."""
    links: tuple[RelativeLink, ...]
    ground_truth: dict[str, Any]


def family_history_problem(family: Family, member_id: str) -> Problem:
    """The proband's family history entry about relative ``member_id``."""
    relationship = family.relationship_to_proband(member_id)
    condition = family.locus.condition
    return Problem(
        f"SYNTHETIC family history: {condition.disease_title} ({condition.disease_curie})",
        about=Relative(relationship, name=f"SYNTHETIC {relationship}"),
    )


async def load_family(
    client: OpenEhrClient,
    template: WebTemplate,
    family: Family,
    *,
    start_time: datetime,
    territory: str,
) -> LoadedFamily:
    """Create the family's EHRs and the proband's family history entries.

    Args:
        client: an open client of the CDR.
        template: the web template of "International Patient Summary".
        family: from :func:`generate_family`.
        start_time: ``context/start_time`` of every composition.
        territory: ISO 3166-1 alpha-2 code.
    """
    ehr_ids = {member.member_id: (await client.create_ehr()).ehr_id for member in family.members}
    proband_ehr = ehr_ids[family.proband_id]
    uids: list[str] = []
    links: list[RelativeLink] = []
    for member in family.members:
        if member.member_id == family.proband_id or not family.is_affected(member.member_id):
            continue
        composition = build_international_patient_summary(
            template,
            start_time=start_time,
            problems=[family_history_problem(family, member.member_id)],
            allergies=[Allergy(NO_ALLERGY)],
            territory=territory,
        )
        created = await client.create_composition(proband_ehr, composition)
        uids.append(created.uid)
        version = await client.get_version(proband_ehr, created.uid)
        if version.data is None:
            raise RuntimeError(f"composition {created.uid} has no data")
        result = flatten(version.data, ehr_id=proband_ehr, time_committed=version.time_committed)
        entries = frozenset(
            EntryRef.of_record(record) for record in result.records if record.subject_is_relative
        )
        links.append(
            RelativeLink(
                link_id=f"{family.family_id}:{member.member_id}",
                proband_ehr_id=proband_ehr,
                relative_ehr_id=ehr_ids[member.member_id],
                proband_entries=entries,
                relationship_terminology=OPENEHR,
                relationship_code=RELATIONSHIPS[family.relationship_to_proband(member.member_id)],
                disclosure_allowed=family.disclosure_allowed[member.member_id],
            )
        )
    return LoadedFamily(
        ehr_ids=ehr_ids,
        proband_compositions=tuple(uids),
        links=tuple(links),
        ground_truth=family.ground_truth(),
    )
