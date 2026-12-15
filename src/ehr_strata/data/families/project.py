"""A family's entries on the project template (issue 125, ADR-0012, ADR-0026).

The project template ``ehr_strata.project_summary.v0`` holds
``EVALUATION.family_history.v2`` and ``CLUSTER.genomic_variant_result.v1``
inside a laboratory analyte, which the 2020 IPS draft template does not. So,
unlike ``load`` (the IPS path, kept for the first recipes):

- every member who carries the variant gets a variant result in their own
  EHR (:func:`variant_result`): the catalogue row's ``name`` verbatim at
  ELEMENT at0101, and an allelic state of the template's list that follows
  from the genotype (one allele of an X-linked locus is "Hemizygous", two
  variant alleles "Homozygous", one of two "Heterozygous");
- every affected member gets a problem about themself
  (:func:`condition_problem`) coded with the locus's condition, the MONDO
  identifier of the catalogue's per-condition table (GenCC), so that
  ``condition_to_variant`` can match it to their variant result;
- the proband gets one ``EVALUATION.family_history`` entry per affected
  relative (:func:`family_history_entry`), whose subject is that relative
  (``PARTY_RELATED``, rule T2-FAMILY-HISTORY and T2-RELATIVE-SUBJECT), with
  the same code, so the relative links can name it.

Every code and variant string is copied from the committed catalogue; none
is made up. Free texts are marked synthetic. The problem of an affected
member is recorded as Chronic and Ongoing, a modelling choice of the
generator, which puts it in Tier 1.
"""

from __future__ import annotations

from datetime import datetime

from ehr_strata.data.builders import FamilyHistory, QualifiedProblem, Relative, VariantResult
from ehr_strata.data.families.inheritance import Family

__all__ = [
    "MONDO",
    "condition_problem",
    "family_history_entry",
    "variant_result",
]

MONDO = "MONDO"
"""Terminology of the condition codes, as ``ConditionVariantLinkSource`` reads it."""


def _condition_code(family: Family) -> tuple[str, str]:
    return (MONDO, family.locus.condition.disease_curie)


def _allelic_state(alleles: tuple[int, ...]) -> str:
    if len(alleles) == 1:
        return "Hemizygous"
    return "Homozygous" if sum(alleles) == len(alleles) else "Heterozygous"


def variant_result(family: Family, member_id: str, time: datetime) -> VariantResult | None:
    """The variant result of ``member_id``, or ``None`` if they carry no variant allele."""
    alleles = family.genotypes[member_id].alleles
    if sum(alleles) == 0:
        return None
    variant = family.locus.variant
    return VariantResult(
        test_name=f"SYNTHETIC {variant.gene_symbol} sequencing",
        analyte_name=f"SYNTHETIC {variant.gene_symbol} variant",
        allelic_state=_allelic_state(alleles),
        time=time,
        variant=variant.name,
    )


def condition_problem(family: Family, member_id: str, onset: datetime) -> QualifiedProblem | None:
    """The affected member's own problem coded with the locus's condition, or ``None``."""
    if not family.is_affected(member_id):
        return None
    condition = family.locus.condition
    return QualifiedProblem(
        f"SYNTHETIC {condition.disease_title}",
        code=_condition_code(family),
        onset=onset,
        active="Active",
        course_label="Chronic",
        episodicity="Ongoing",
    )


def family_history_entry(family: Family, member_id: str) -> FamilyHistory:
    """The proband's family history entry about relative ``member_id``.

    Raises:
        ValueError: ``member_id`` is the proband.
    """
    relationship = family.relationship_to_proband(member_id)
    condition = family.locus.condition
    return FamilyHistory(
        f"SYNTHETIC family history: {condition.disease_title} ({condition.disease_curie})",
        code=_condition_code(family),
        about=Relative(relationship, name=f"SYNTHETIC {relationship}"),
    )
