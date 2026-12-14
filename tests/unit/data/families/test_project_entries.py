"""Family entries on the project template (issue 125), no services.

Criteria:

1. Every member who carries the variant gets a variant result, and only
   they: the catalogue ``name`` verbatim for ELEMENT at0101, and an allelic
   state of the template's list that agrees with the genotype.
2. The proband's family history entry about an affected relative is an
   ``EVALUATION.family_history`` entry whose subject is the relative, coded
   with the locus's MONDO condition from the catalogue.
3. An affected member's own problem carries the same MONDO code, so that
   ``condition_to_variant`` can match it to the variant result.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ehr_strata.data.builders.terminology import RELATIONSHIPS
from ehr_strata.data.families import eligible_loci, generate_family
from ehr_strata.data.families.project import (
    MONDO,
    condition_problem,
    family_history_entry,
    variant_result,
)
from ehr_strata.data.variants import load_catalogue, load_conditions

CATALOGUE = load_catalogue()
LOCI = eligible_loci(CATALOGUE, load_conditions())
NAMES = {variant.name for variant in CATALOGUE}
WHEN = datetime(2026, 11, 1, 9, tzinfo=UTC)

seeds = st.integers(min_value=0, max_value=2**32 - 1)
children = st.integers(min_value=1, max_value=4)


@pytest.mark.property
@settings(max_examples=200, deadline=None)
@given(seed=seeds, n_children=children)
def test_carriers_and_only_carriers_get_the_catalogue_variant(seed: int, n_children: int) -> None:
    family = generate_family(seed, LOCI, n_children=n_children)
    for member in family.members:
        alleles = family.genotypes[member.member_id].alleles
        result = variant_result(family, member.member_id, WHEN)
        if sum(alleles) == 0:
            assert result is None
            continue
        assert result is not None
        assert result.variant == family.locus.variant.name
        assert result.variant in NAMES
        assert result.time == WHEN
        if len(alleles) == 1:
            assert result.allelic_state == "Hemizygous"
        elif sum(alleles) == 2:
            assert result.allelic_state == "Homozygous"
        else:
            assert result.allelic_state == "Heterozygous"


@pytest.mark.property
@settings(max_examples=200, deadline=None)
@given(seed=seeds, n_children=children)
def test_affected_members_get_a_problem_coded_with_the_catalogue_condition(
    seed: int, n_children: int
) -> None:
    family = generate_family(seed, LOCI, n_children=n_children)
    condition = family.locus.condition
    for member in family.members:
        problem = condition_problem(family, member.member_id, WHEN)
        if not family.is_affected(member.member_id):
            assert problem is None
            continue
        assert problem is not None
        assert problem.code == (MONDO, condition.disease_curie)
        assert problem.name.startswith("SYNTHETIC")
        assert condition.disease_title in problem.name
        assert problem.about is None


def test_the_family_history_entry_is_about_the_relative_with_the_catalogue_condition() -> None:
    family = next(
        f
        for f in (generate_family(seed, LOCI, n_children=2) for seed in range(200))
        if any(
            family_member.member_id != f.proband_id and f.is_affected(family_member.member_id)
            for family_member in f.members
        )
    )
    relative = next(
        m.member_id
        for m in family.members
        if m.member_id != family.proband_id and family.is_affected(m.member_id)
    )
    entry = family_history_entry(family, relative)
    assert entry.about is not None
    assert entry.about.relationship == family.relationship_to_proband(relative)
    assert entry.about.relationship in RELATIONSHIPS
    assert entry.code == (MONDO, family.locus.condition.disease_curie)
    assert entry.problem.startswith("SYNTHETIC")
    with pytest.raises(ValueError):
        family_history_entry(family, family.proband_id)
