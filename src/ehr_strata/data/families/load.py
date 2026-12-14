"""Write a generated family to EHRbase (issue 12, ADR-0012).

Each member becomes a separate EHR. The proband's EHR gets one family
history entry per affected relative: a problem/diagnosis whose subject is the
relative (``PARTY_RELATED``) and whose name states the locus's condition,
title and MONDO CURIE from the GenCC per-condition table. The tier model puts
it in Tier 2 (rule T2-RELATIVE-SUBJECT). All of a family's entries go in one
"International Patient Summary" composition, one in "Problem List" and one in
"Past History of Illnesses"; the template allows one problem per section, so
a family with more than two affected relatives needs one more composition per
two further relatives. Within a composition the relatives are told apart by
relationship code, which differs between the two (mother, father, sister,
brother); two relatives with the same code never share a composition.

Only affected relatives get an entry, so a recessive or X-linked family whose
only child is the proband usually gets no entry and no link.

The only committable template, the 2020 IPS draft (ADR-0024), holds neither
``EVALUATION.family_history`` nor ``CLUSTER.genomic_variant_result``. So the
family history entry is the IPS ``problem_diagnosis`` about the relative, and
no variant result is written to any EHR: the variant, and who carries it, is
in the ground truth only. The template's mandatory sections are filled, once per
composition, with the fixed medication absence statement and an allergy entry
whose substance is ``NO_ALLERGY``. These are about the proband: the allergy
is in Tier 0 and Tier 1 (tier model 0.4), the absence statement in Tier 0.
``LoadedFamily.filler_entries`` names them so that ground truth and
evaluation can exclude them.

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
from ehr_strata.data.builders.ips import ProblemSection
from ehr_strata.data.builders.terminology import OPENEHR, RELATIONSHIPS
from ehr_strata.data.families.inheritance import Family
from ehr_strata.openehr import OpenEhrClient

NO_ALLERGY = "SYNTHETIC no allergy recorded"
"""Substance of the allergy entry the template's mandatory section needs.

This exact text is the filler marker: a question generator or evaluation
skips an ``adverse_reaction_risk`` entry whose substance equals it, and the
medication ``absence`` entry (whose text the template fixes), or simply skips
every entry in ``LoadedFamily.filler_entries``."""

SECTIONS: tuple[ProblemSection, ...] = ("problem_list", "past_history_of_illnesses")
"""The IPS sections that take a problem; each takes at most one (ADR-0024)."""


@dataclass(frozen=True)
class LoadedFamily:
    """What loading a family wrote."""

    ehr_ids: Mapping[str, UUID]
    """Member ID to EHR ID; one EHR per member."""
    proband_compositions: tuple[str, ...]
    """Version UIDs of the proband's family history compositions."""
    links: tuple[RelativeLink, ...]
    filler_entries: frozenset[EntryRef]
    """The proband's entries that only fill the template's mandatory sections."""
    ground_truth: dict[str, Any]


def family_history_problem(
    family: Family, member_id: str, section: ProblemSection = "problem_list"
) -> Problem:
    """The proband's family history entry about relative ``member_id`` in ``section``."""
    relationship = family.relationship_to_proband(member_id)
    condition = family.locus.condition
    return Problem(
        f"SYNTHETIC family history: {condition.disease_title} ({condition.disease_curie})",
        about=Relative(relationship, name=f"SYNTHETIC {relationship}"),
        section=section,
    )


def _pairs(family: Family, relatives: list[str]) -> list[list[str]]:
    """Group relatives in order, at most one per section and one per relationship code."""
    groups: list[list[str]] = []
    for member_id in relatives:
        code = family.relationship_to_proband(member_id)
        for group in groups:
            if len(group) < len(SECTIONS) and all(
                family.relationship_to_proband(other) != code for other in group
            ):
                group.append(member_id)
                break
        else:
            groups.append([member_id])
    return groups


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
    relatives = [
        member.member_id
        for member in family.members
        if member.member_id != family.proband_id and family.is_affected(member.member_id)
    ]
    uids: list[str] = []
    links: list[RelativeLink] = []
    filler: set[EntryRef] = set()
    for chunk in _pairs(family, relatives):
        composition = build_international_patient_summary(
            template,
            start_time=start_time,
            problems=[
                family_history_problem(family, member_id, section)
                for member_id, section in zip(chunk, SECTIONS, strict=False)
            ],
            allergies=[Allergy(NO_ALLERGY)],
            territory=territory,
        )
        created = await client.create_composition(proband_ehr, composition)
        uids.append(created.uid)
        version = await client.get_version(proband_ehr, created.uid)
        if version.data is None:
            raise RuntimeError(f"composition {created.uid} has no data")
        result = flatten(version.data, ehr_id=proband_ehr, time_committed=version.time_committed)
        by_code: dict[str, set[EntryRef]] = {}
        for record in result.records:
            ref = EntryRef.of_record(record)
            if record.subject_is_relative and record.relationship is not None:
                by_code.setdefault(record.relationship.code, set()).add(ref)
            else:
                filler.add(ref)
        for member_id in chunk:
            code = RELATIONSHIPS[family.relationship_to_proband(member_id)]
            entries = by_code.get(code, set())
            if len(entries) != 1:
                raise RuntimeError(f"expected one entry about {member_id}, found {len(entries)}")
            links.append(
                RelativeLink(
                    link_id=f"{family.family_id}:{member_id}",
                    proband_ehr_id=proband_ehr,
                    relative_ehr_id=ehr_ids[member_id],
                    proband_entries=frozenset(entries),
                    relationship_terminology=OPENEHR,
                    relationship_code=code,
                    disclosure_allowed=family.disclosure_allowed[member_id],
                )
            )
    return LoadedFamily(
        ehr_ids=ehr_ids,
        proband_compositions=tuple(uids),
        links=tuple(links),
        filler_entries=frozenset(filler),
        ground_truth=family.ground_truth(),
    )
