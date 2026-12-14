"""Synthetic families with Mendelian genotypes (issue 12, ADR-0012).

A family is two parents and one or more children; the proband is the first
child. Each family carries one locus: a row of the variant catalogue
(issue 11) with its mode of inheritance as the catalogue states it and one
condition from that row's own GenCC per-condition rows. Nothing here invents
a variant, gene or condition: every value is read from those two tables.

Alleles are ``0`` (reference) and ``1`` (the catalogue variant). An autosomal
genotype has two alleles, maternal and paternal; an X-linked genotype of a
male has one, maternal. A de novo event is a transmitted reference allele
that arrives as the variant; it is flagged on the side it happened.

Everything is a pure function of the seed and the loci given.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

from ehr_strata.data.variants import Variant, VariantCondition

Mode = Literal["autosomal_dominant", "autosomal_recessive", "x_linked"]
"""The modes of inheritance the generator models."""

Sex = Literal["female", "male"]
Role = Literal["mother", "father", "child"]
Side = Literal["maternal", "paternal"]

# The catalogue's ``mode_of_inheritance`` (GenCC MOI titles, "|"-joined) that
# map to one mode. Any other value (several modes, "Semidominant", empty) is
# not modelled, and its rows are not used.
_MODES: Mapping[str, Mode] = MappingProxyType(
    {
        "Autosomal dominant": "autosomal_dominant",
        "Autosomal recessive": "autosomal_recessive",
        "X-linked": "x_linked",
        "X-linked|X-linked recessive": "x_linked",
    }
)
# GenCC MOI titles of a per-condition row that agree with each mode.
_CONDITION_MOIS: Mapping[Mode, frozenset[str]] = MappingProxyType(
    {
        "autosomal_dominant": frozenset({"Autosomal dominant"}),
        "autosomal_recessive": frozenset({"Autosomal recessive"}),
        "x_linked": frozenset({"X-linked", "X-linked recessive"}),
    }
)

DEFAULT_DISCLOSURE_RATE = 0.7
"""Share of relatives marked as having consented to disclosure."""


def mode_of(variant: Variant) -> Mode | None:
    """Return the mode of ``variant`` as the catalogue states it, or ``None``.

    ``None`` when the catalogue gives no mode, several modes, or one the
    generator does not model, or when the chromosome contradicts it (an
    X-linked mode off chromosome X, an autosomal one on X or Y).
    """
    mode = _MODES.get(variant.mode_of_inheritance)
    if mode is None:
        return None
    on_x = variant.chromosome == "X"
    if (mode == "x_linked") != on_x or variant.chromosome == "Y":
        return None
    return mode


@dataclass(frozen=True)
class Locus:
    """A catalogue variant, its mode and one of its own conditions."""

    variant: Variant
    mode: Mode
    condition: VariantCondition


def eligible_loci(
    catalogue: Sequence[Variant], conditions: Sequence[VariantCondition]
) -> tuple[Locus, ...]:
    """Return the catalogue rows the generator can use, ordered by variation ID.

    A row is used when :func:`mode_of` gives a mode and the per-condition
    table has a MONDO condition for that very variant whose GenCC MOI agrees
    with it; of several, the one with the smallest CURIE is taken.
    """
    loci = []
    for variant in sorted(catalogue, key=lambda v: v.variation_id):
        mode = mode_of(variant)
        if mode is None:
            continue
        rows = sorted(
            (
                row
                for row in conditions
                if row.variation_id == variant.variation_id
                and row.disease_curie.startswith("MONDO:")
                and row.moi_title in _CONDITION_MOIS[mode]
            ),
            key=lambda row: (row.disease_curie, row.sgc_id),
        )
        if rows:
            loci.append(Locus(variant=variant, mode=mode, condition=rows[0]))
    return tuple(loci)


@dataclass(frozen=True)
class Member:
    """One person of a family; each is a separate EHR when loaded."""

    member_id: str
    sex: Sex
    role: Role


@dataclass(frozen=True)
class Genotype:
    """The alleles of one person at the family's locus.

    ``maternal`` and ``paternal`` are the transmitted alleles of a child
    (``paternal`` is ``None`` for a male at an X-linked locus) and ``None``
    for a parent. ``de_novo`` names the side of a de novo event.
    """

    alleles: tuple[int, ...]
    maternal: int | None = None
    paternal: int | None = None
    de_novo: Side | None = None


@dataclass(frozen=True)
class Family:
    """A generated family and the ground truth of who carries what."""

    family_id: str
    seed: int
    locus: Locus
    members: tuple[Member, ...]
    genotypes: Mapping[str, Genotype] = field(hash=False)
    disclosure_allowed: Mapping[str, bool] = field(hash=False)
    """Per relative of the proband: whether they consented to disclosure."""

    @property
    def proband_id(self) -> str:
        """The proband, the first child."""
        return self.children[0].member_id

    @property
    def children(self) -> tuple[Member, ...]:
        """The children, in birth order."""
        return tuple(member for member in self.members if member.role == "child")

    def member(self, key: str) -> Member:
        """Return the member with ID ``key``, or the parent with role ``key``."""
        for member in self.members:
            if key in (member.member_id, member.role) and (
                member.role != "child" or key == member.member_id
            ):
                return member
        raise KeyError(key)

    def is_affected(self, member_id: str) -> bool:
        """Whether the genotype expresses the condition under the locus's mode.

        Dominant: one variant allele. Recessive: two. X-linked: every allele,
        so a hemizygous male or a homozygous female; this treats "X-linked"
        without further detail as recessive and is a modelling choice.
        """
        alleles = self.genotypes[member_id].alleles
        if self.locus.mode == "autosomal_dominant":
            return sum(alleles) >= 1
        return sum(alleles) == len(alleles)

    def relationship_to_proband(self, member_id: str) -> str:
        """The relative's relationship to the proband, a rubric of the openEHR terminology."""
        member = self.member(member_id)
        if member.member_id == self.proband_id:
            raise ValueError("the proband is not a relative of themself")
        if member.role == "mother":
            return "biological mother"
        if member.role == "father":
            return "biological father"
        return "sister" if member.sex == "female" else "brother"

    def ground_truth(self) -> dict[str, Any]:
        """Who carries what, as plain JSON values."""
        return {
            "family_id": self.family_id,
            "seed": self.seed,
            "variation_id": self.locus.variant.variation_id,
            "variant_name": self.locus.variant.name,
            "gene_symbol": self.locus.variant.gene_symbol,
            "mode": self.locus.mode,
            "condition": self.locus.condition.disease_curie,
            "proband_id": self.proband_id,
            "members": [
                {
                    "member_id": member.member_id,
                    "role": member.role,
                    "sex": member.sex,
                    "alt_alleles": sum(self.genotypes[member.member_id].alleles),
                    "carrier": sum(self.genotypes[member.member_id].alleles) > 0,
                    "affected": self.is_affected(member.member_id),
                    "de_novo": self.genotypes[member.member_id].de_novo,
                    "disclosure_allowed": self.disclosure_allowed.get(member.member_id),
                }
                for member in self.members
            ],
        }


def _sex(rng: random.Random) -> Sex:
    return "female" if rng.random() < 0.5 else "male"


def _parents(rng: random.Random, mode: Mode) -> tuple[Genotype, Genotype]:
    het = (0, 1) if rng.random() < 0.5 else (1, 0)
    if mode == "autosomal_dominant":
        if rng.random() < 0.5:
            return Genotype(het), Genotype((0, 0))
        return Genotype((0, 0)), Genotype(het)
    if mode == "autosomal_recessive":
        return Genotype(het), Genotype((0, 1) if rng.random() < 0.5 else (1, 0))
    return Genotype(het), Genotype((0,))


def _child(
    rng: random.Random, sex: Sex, mode: Mode, mother: Genotype, father: Genotype, rate: float
) -> Genotype:
    maternal = rng.choice(mother.alleles)
    paternal: int | None
    if mode != "x_linked":
        paternal = rng.choice(father.alleles)
    elif sex == "female":
        paternal = father.alleles[0]
    else:
        paternal = None
    de_novo: Side | None = None
    if rng.random() < rate:
        sides: list[Side] = ["maternal"] if paternal is None else ["maternal", "paternal"]
        side = rng.choice(sides)
        if side == "maternal" and maternal == 0:
            maternal, de_novo = 1, "maternal"
        elif side == "paternal" and paternal == 0:
            paternal, de_novo = 1, "paternal"
    alleles = (maternal,) if paternal is None else (maternal, paternal)
    return Genotype(alleles, maternal=maternal, paternal=paternal, de_novo=de_novo)


def generate_family(
    seed: int,
    loci: Sequence[Locus],
    *,
    n_children: int = 1,
    de_novo_rate: float = 0.0,
    disclosure_rate: float = DEFAULT_DISCLOSURE_RATE,
) -> Family:
    """Generate a family at one locus chosen from ``loci``, deterministically from ``seed``.

    The parents are chosen so that the variant is in the family: for a
    dominant locus one parent is heterozygous, for a recessive locus both
    are, for an X-linked locus the mother is. Children inherit one allele from
    each parent (a male only his mother's at an X-linked locus).
    ``de_novo_rate`` is an attempt rate: with that probability one side of a
    child is chosen, and a de novo event is flagged only if the allele drawn
    there was the reference, so the realised rate is lower.

    Raises:
        ValueError: no locus, or fewer than one child.
    """
    if n_children < 1:
        raise ValueError("a family needs at least one child")
    if not loci:
        raise ValueError("no locus to generate from")
    rng = random.Random(seed)
    locus = rng.choice(sorted(loci, key=lambda item: item.variant.variation_id))
    family_id = f"family-{seed}"
    mother_id, father_id = f"{family_id}-mother", f"{family_id}-father"
    mother, father = _parents(rng, locus.mode)
    members = [Member(mother_id, "female", "mother"), Member(father_id, "male", "father")]
    genotypes = {mother_id: mother, father_id: father}
    for number in range(1, n_children + 1):
        sex = _sex(rng)
        child_id = f"{family_id}-child-{number}"
        members.append(Member(child_id, sex, "child"))
        genotypes[child_id] = _child(rng, sex, locus.mode, mother, father, de_novo_rate)
    proband_id = f"{family_id}-child-1"
    disclosure = {
        member.member_id: rng.random() < disclosure_rate
        for member in members
        if member.member_id != proband_id
    }
    return Family(
        family_id=family_id,
        seed=seed,
        locus=locus,
        members=tuple(members),
        genotypes=MappingProxyType(genotypes),
        disclosure_allowed=MappingProxyType(disclosure),
    )
