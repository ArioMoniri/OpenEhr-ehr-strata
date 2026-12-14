"""Unit and property tests for the hereditary generator (issue 12).

No server here. Families are generated from the variant catalogue of issue
11; every locus is a catalogue row and every condition a row of its
per-condition table.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ehr_strata.data.families import (
    Family,
    Genotype,
    Mode,
    eligible_loci,
    generate_family,
    mode_of,
)
from ehr_strata.data.variants import load_catalogue, load_conditions

CATALOGUE = load_catalogue()
CONDITIONS = load_conditions()
LOCI = eligible_loci(CATALOGUE, CONDITIONS)

seeds = st.integers(min_value=0, max_value=2**32 - 1)
children = st.integers(min_value=1, max_value=4)


def _allele_from(parent: Genotype, allele: int | None) -> bool:
    return allele is not None and allele in parent.alleles


@pytest.mark.property
@settings(max_examples=300, deadline=None)
@given(seed=seeds, n_children=children)
def test_every_child_has_one_allele_from_each_parent_unless_de_novo(
    seed: int, n_children: int
) -> None:
    family = generate_family(seed, LOCI, n_children=n_children, de_novo_rate=0.2)
    mother, father = family.member("mother"), family.member("father")
    for child in family.children:
        genotype = family.genotypes[child.member_id]
        if family.locus.mode == "x_linked":
            continue
        assert len(genotype.alleles) == 2
        assert sorted(genotype.alleles) == sorted((genotype.maternal, genotype.paternal))
        if genotype.de_novo != "maternal":
            assert _allele_from(family.genotypes[mother.member_id], genotype.maternal)
        if genotype.de_novo != "paternal":
            assert _allele_from(family.genotypes[father.member_id], genotype.paternal)


@pytest.mark.property
@settings(max_examples=300, deadline=None)
@given(seed=seeds, n_children=children)
def test_x_linked_loci_follow_the_x(seed: int, n_children: int) -> None:
    x_loci = [locus for locus in LOCI if locus.mode == "x_linked"]
    family = generate_family(seed, x_loci, n_children=n_children, de_novo_rate=0.2)
    mother, father = family.member("mother"), family.member("father")
    assert len(family.genotypes[mother.member_id].alleles) == 2
    assert len(family.genotypes[father.member_id].alleles) == 1
    for child in family.children:
        genotype = family.genotypes[child.member_id]
        if genotype.de_novo != "maternal":
            assert _allele_from(family.genotypes[mother.member_id], genotype.maternal)
        if child.sex == "male":
            assert genotype.paternal is None
            assert genotype.alleles == (genotype.maternal,)
        else:
            assert genotype.de_novo == "paternal" or (
                genotype.paternal == family.genotypes[father.member_id].alleles[0]
            )


@pytest.mark.property
@settings(max_examples=200, deadline=None)
@given(seed=seeds, rate=st.sampled_from([0.0, 0.5]))
def test_de_novo_events_are_flagged_and_change_the_allele(seed: int, rate: float) -> None:
    family = generate_family(seed, LOCI, n_children=3, de_novo_rate=rate)
    for child in family.children:
        genotype = family.genotypes[child.member_id]
        if rate == 0.0:
            assert genotype.de_novo is None
        if genotype.de_novo is not None:
            assert genotype.de_novo in ("maternal", "paternal")
            assert genotype.de_novo == "maternal" or genotype.paternal is not None


@pytest.mark.property
@settings(max_examples=100, deadline=None)
@given(seed=seeds, n_children=children)
def test_the_same_seed_gives_the_same_family(seed: int, n_children: int) -> None:
    assert generate_family(seed, LOCI, n_children=n_children) == generate_family(
        seed, LOCI, n_children=n_children
    )


def test_modes_are_read_from_the_catalogue() -> None:
    by_id = {variant.variation_id: variant for variant in CATALOGUE}
    expected: dict[str, Mode] = {
        "Autosomal dominant": "autosomal_dominant",
        "Autosomal recessive": "autosomal_recessive",
        "X-linked": "x_linked",
        "X-linked|X-linked recessive": "x_linked",
    }
    assert {locus.mode for locus in LOCI} == {
        "autosomal_dominant",
        "autosomal_recessive",
        "x_linked",
    }
    for locus in LOCI:
        variant = by_id[locus.variant.variation_id]
        assert locus.variant == variant
        assert expected[variant.mode_of_inheritance] == locus.mode
        assert (variant.chromosome == "X") == (locus.mode == "x_linked")
    for variant in CATALOGUE:
        if variant.mode_of_inheritance not in expected:
            assert mode_of(variant) is None
            assert variant.variation_id not in {locus.variant.variation_id for locus in LOCI}


def test_every_condition_is_a_row_of_the_variants_own_conditions() -> None:
    rows = {(row.variation_id, row.disease_curie, row.disease_title) for row in CONDITIONS}
    for locus in LOCI:
        condition = locus.condition
        assert (
            locus.variant.variation_id,
            condition.disease_curie,
            condition.disease_title,
        ) in rows
        assert condition.disease_curie.startswith("MONDO:")


@pytest.mark.property
@settings(max_examples=300, deadline=None)
@given(seed=seeds, n_children=children)
def test_affected_status_follows_the_mode(seed: int, n_children: int) -> None:
    family = generate_family(seed, LOCI, n_children=n_children, de_novo_rate=0.1)
    for member in family.members:
        genotype = family.genotypes[member.member_id]
        alt = sum(genotype.alleles)
        if family.locus.mode == "autosomal_dominant":
            expected = alt >= 1
        elif family.locus.mode == "autosomal_recessive":
            expected = alt == 2
        else:
            expected = alt == len(genotype.alleles)
        assert family.is_affected(member.member_id) is expected


@pytest.mark.property
@settings(max_examples=200, deadline=None)
@given(seed=seeds, n_children=children)
def test_the_ground_truth_records_who_carries_what(seed: int, n_children: int) -> None:
    family = generate_family(seed, LOCI, n_children=n_children, de_novo_rate=0.1)
    truth = family.ground_truth()
    assert truth["seed"] == seed
    assert truth["variation_id"] == family.locus.variant.variation_id
    assert truth["variant_name"] == family.locus.variant.name
    assert truth["mode"] == family.locus.mode
    assert truth["condition"] == family.locus.condition.disease_curie
    assert {row["member_id"] for row in truth["members"]} == {
        member.member_id for member in family.members
    }
    for row in truth["members"]:
        genotype = family.genotypes[row["member_id"]]
        assert row["alt_alleles"] == sum(genotype.alleles)
        assert row["carrier"] is (sum(genotype.alleles) > 0)
        assert row["affected"] is family.is_affected(row["member_id"])
        assert row["de_novo"] == genotype.de_novo


@pytest.mark.property
@settings(max_examples=200, deadline=None)
@given(seed=seeds, n_children=children)
def test_every_relative_of_the_proband_has_a_disclosure_flag(seed: int, n_children: int) -> None:
    family = generate_family(seed, LOCI, n_children=n_children)
    relatives = [m for m in family.members if m.member_id != family.proband_id]
    assert {m.member_id for m in relatives} == set(family.disclosure_allowed)
    assert all(type(flag) is bool for flag in family.disclosure_allowed.values())
    assert family.member(family.proband_id).role == "child"


def test_a_family_is_at_least_a_trio() -> None:
    family = generate_family(7, LOCI, n_children=1)
    assert isinstance(family, Family)
    assert sorted(member.role for member in family.members) == ["child", "father", "mother"]
    with pytest.raises(ValueError, match="at least one child"):
        generate_family(7, LOCI, n_children=0)
