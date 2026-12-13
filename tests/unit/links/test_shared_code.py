"""The shared-code link source (issue 28, criteria 2 and 3, ADR-0020).

Criterion 2: an acute diagnosis and a problem-list entry that carry the same
code (terminology and code, compared exactly) get a ``shared_code`` edge in
each direction; entries in the same tiers do not. "Different tiers" means
different sets of tiers (ADR-0020, amendment of 2026-12-13). Only entries of
one EHR are linked.

Criterion 3: codes on the common-code stop list, which is configuration given
at construction, produce no edge.

The source also passes the conformance suite of ``support.link_source_suite``
with an example that has Tier 2 records, decoys and edges with no end in
Tier 2. Nothing here is patient data; ``SNOMED-CT`` ``44054006`` is the code
the serialiser tests already use, the other codes are placeholders.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from uuid import UUID

import pytest

from ehr_strata.contracts import (
    CanonicalRecord,
    Coded,
    Edge,
    LinkSource,
    Tier,
    TierAssignment,
)
from ehr_strata.links.shared_code import (
    DEFAULT_COMMON_CODES,
    DEFAULT_IGNORED_TERMINOLOGIES,
    SharedCodeSource,
)
from support.index_examples import EHR_A, EHR_B, coded, make_assignment, make_record, quantity
from support.link_source_suite import LinkExample, LinkSourceSuite

SNOMED = "SNOMED-CT"
DIABETES = coded("44054006", SNOMED)
OTHER = coded("x-other", "test-terminology")
COMMON = coded("x-common", "test-terminology")

DIAGNOSIS = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]"
PROBLEM = (
    "/content[openEHR-EHR-SECTION.adhoc.v1]/items[openEHR-EHR-EVALUATION.problem_diagnosis.v1]"
)
FAMILY = "/content[openEHR-EHR-EVALUATION.family_history.v2]"


def entry(
    n: int, codes: Sequence[Coded], *, path: str = DIAGNOSIS, ehr_id: UUID = EHR_A
) -> CanonicalRecord:
    """Return the entry at ``path`` of composition number ``n`` with ``codes``."""
    return make_record(n, entry_path=path, ehr_id=ehr_id, codes=codes)


def example_of(layout: Iterable[tuple[CanonicalRecord, Iterable[Tier]]]) -> LinkExample:
    records: list[CanonicalRecord] = []
    assignments: dict[str, TierAssignment] = {}
    for record, tiers in layout:
        records.append(record)
        assignments[record.record_id] = make_assignment(record, tiers)
    return LinkExample(records=tuple(records), assignments=assignments)


def pairs(edges: Iterable[Edge]) -> set[tuple[str, str]]:
    return {(e.src_record_id, e.dst_record_id) for e in edges}


def both_ways(a: CanonicalRecord, b: CanonicalRecord) -> set[tuple[str, str]]:
    return {(a.record_id, b.record_id), (b.record_id, a.record_id)}


def propose(source: SharedCodeSource, example: LinkExample) -> list[Edge]:
    return list(source.propose(list(example.records), dict(example.assignments)))


# --- the conformance suite ------------------------------------------------------


class TestSharedCodeSourceConforms(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return SharedCodeSource(common_codes=[("test-terminology", "x-common")])

    @pytest.fixture
    def example(self) -> LinkExample:
        """EHR A: the diabetes code on entries in Tiers 0, 1, {0, 1}, 1 and 2;
        another code on a Tier 0 and a Tier 1 entry; a common code and a
        ``local`` code on entries in different tiers; an unassigned entry
        with the diabetes code. EHR B: the diabetes code in Tier 1 and in
        Tier 0, and in Tier 2."""
        local = coded("at0026")
        return example_of(
            [
                (entry(1, [DIABETES, COMMON, local]), {0}),
                (entry(2, [DIABETES], path=PROBLEM), {1}),
                (entry(3, [DIABETES, OTHER]), {0, 1}),
                (entry(4, [DIABETES, OTHER], path=PROBLEM), {1}),
                (entry(5, [DIABETES], path=FAMILY), {2}),
                (entry(6, [OTHER, COMMON, local]), {1}),
                (entry(7, [DIABETES]), set()),
                (entry(8, [DIABETES], ehr_id=EHR_B), {1}),
                (entry(9, [DIABETES], ehr_id=EHR_B), {0}),
                (entry(10, [DIABETES], path=FAMILY, ehr_id=EHR_B), {2}),
            ]
        )


# --- criterion 2 ----------------------------------------------------------------


def test_an_acute_diagnosis_and_a_problem_list_entry_with_the_same_code_are_linked() -> None:
    acute, chronic = entry(1, [DIABETES]), entry(2, [DIABETES], path=PROBLEM)
    example = example_of([(acute, {0}), (chronic, {1})])

    edges = propose(SharedCodeSource(), example)

    assert pairs(edges) == both_ways(acute, chronic)
    for edge in edges:
        assert edge.edge_type == "shared_code"
        assert edge.source == "shared_code"
        assert dict(edge.evidence) == {"terminology": SNOMED, "code": "44054006"}
        assert edge.weight == 1.0


def test_entries_in_the_same_tiers_are_not_linked() -> None:
    first, second = entry(1, [DIABETES]), entry(2, [DIABETES], path=PROBLEM)
    for tiers in ({0}, {1}, {0, 1}, {2}):
        assert propose(SharedCodeSource(), example_of([(first, tiers), (second, tiers)])) == [], (
            tiers
        )


def test_overlapping_but_different_tier_sets_count_as_different_tiers() -> None:
    both, chronic = entry(1, [DIABETES]), entry(2, [DIABETES], path=PROBLEM)
    example = example_of([(both, {0, 1}), (chronic, {1})])
    assert pairs(propose(SharedCodeSource(), example)) == both_ways(both, chronic)


def test_only_the_pairs_across_tiers_are_linked_in_a_group() -> None:
    a, b, c = entry(1, [DIABETES]), entry(2, [DIABETES]), entry(3, [DIABETES])
    example = example_of([(a, {0}), (b, {1}), (c, {1})])

    assert pairs(propose(SharedCodeSource(), example)) == both_ways(a, b) | both_ways(a, c)


def test_a_code_shared_by_n_entries_in_n_tier_sets_gives_n_times_n_minus_1_edges() -> None:
    """The size of a group (ADR-0020 amendment): the edges grow with its square."""
    layout = [(entry(n, [DIABETES]), tiers) for n, tiers in enumerate([{0}, {1}, {0, 1}], 1)]
    assert len(propose(SharedCodeSource(), example_of(layout))) == 3 * 2


def test_a_tier2_entry_is_linked_to_entries_in_other_tiers() -> None:
    chronic, family = entry(1, [DIABETES], path=PROBLEM), entry(2, [DIABETES], path=FAMILY)
    example = example_of([(chronic, {1}), (family, {2})])
    assert pairs(propose(SharedCodeSource(), example)) == both_ways(chronic, family)


def test_entries_of_different_ehrs_are_not_linked() -> None:
    acute, chronic = entry(1, [DIABETES]), entry(2, [DIABETES], ehr_id=EHR_B)
    assert propose(SharedCodeSource(), example_of([(acute, {0}), (chronic, {1})])) == []


def test_an_unassigned_entry_is_not_linked() -> None:
    acute, unassigned = entry(1, [DIABETES]), entry(2, [DIABETES])
    assert propose(SharedCodeSource(), example_of([(acute, {0}), (unassigned, set())])) == []


def test_each_shared_code_gives_its_own_edge() -> None:
    acute, chronic = entry(1, [DIABETES, OTHER]), entry(2, [OTHER, DIABETES])

    edges = propose(SharedCodeSource(), example_of([(acute, {0}), (chronic, {1})]))

    assert sorted((e.src_record_id, e.evidence["code"]) for e in edges) == sorted(
        [
            (acute.record_id, "44054006"),
            (acute.record_id, "x-other"),
            (chronic.record_id, "44054006"),
            (chronic.record_id, "x-other"),
        ]
    )


def test_a_code_carried_twice_by_one_entry_gives_one_edge_each_way() -> None:
    twice = [DIABETES, coded("44054006", SNOMED, path="/data/items[at0005]")]
    acute, chronic = entry(1, twice), entry(2, [DIABETES])
    edges = propose(SharedCodeSource(), example_of([(acute, {0}), (chronic, {1})]))
    assert len(edges) == 2


@pytest.mark.parametrize(
    "other",
    [
        coded("44054006", "SNOMED CT"),
        coded("44054006", "snomed-ct"),
        coded("44054006 ", SNOMED),
        coded(" 44054006", SNOMED),
        coded("44054007", SNOMED),
        coded("44054006", "LOINC"),
    ],
)
def test_terminology_and_code_are_compared_exactly(other: Coded) -> None:
    acute, chronic = entry(1, [DIABETES]), entry(2, [other])
    assert propose(SharedCodeSource(), example_of([(acute, {0}), (chronic, {1})])) == []


def test_display_and_path_of_a_code_are_not_compared() -> None:
    renamed = Coded(terminology=SNOMED, code="44054006", display=None, path="/data/items[at9]")
    acute, chronic = entry(1, [DIABETES]), entry(2, [renamed])
    assert len(propose(SharedCodeSource(), example_of([(acute, {0}), (chronic, {1})]))) == 2


def test_codes_of_quantities_are_not_compared() -> None:
    analyte = coded("x-analyte", "test-terminology")
    acute = make_record(1, quantities=[quantity(5.0, code=analyte)])
    chronic = make_record(2, quantities=[quantity(6.0, code=analyte)])
    assert propose(SharedCodeSource(), example_of([(acute, {0}), (chronic, {1})])) == []


def test_local_codes_are_ignored_by_default() -> None:
    """At-codes are local to their archetype: the same at-code in two
    archetypes is not the same code."""
    assert "local" in DEFAULT_IGNORED_TERMINOLOGIES
    acute, chronic = entry(1, [coded("at0026")]), entry(2, [coded("at0026")])
    example = example_of([(acute, {0}), (chronic, {1})])

    assert propose(SharedCodeSource(), example) == []
    assert pairs(propose(SharedCodeSource(ignored_terminologies=()), example)) == both_ways(
        acute, chronic
    )


# --- criterion 3 ----------------------------------------------------------------


def test_a_code_on_the_common_code_list_gives_no_edge() -> None:
    acute, chronic = entry(1, [COMMON]), entry(2, [COMMON])
    example = example_of([(acute, {0}), (chronic, {1})])
    source = SharedCodeSource(common_codes=[("test-terminology", "x-common")])

    assert pairs(propose(SharedCodeSource(), example)) == both_ways(acute, chronic)
    assert propose(source, example) == []


def test_other_codes_of_the_same_entries_still_give_edges() -> None:
    acute, chronic = entry(1, [COMMON, DIABETES]), entry(2, [DIABETES, COMMON])
    source = SharedCodeSource(common_codes=[("test-terminology", "x-common")])

    edges = propose(source, example_of([(acute, {0}), (chronic, {1})]))

    assert {e.evidence["code"] for e in edges} == {"44054006"}
    assert pairs(edges) == both_ways(acute, chronic)


def test_the_common_code_list_matches_terminology_and_code_exactly() -> None:
    acute, chronic = entry(1, [COMMON]), entry(2, [COMMON])
    example = example_of([(acute, {0}), (chronic, {1})])
    for listed in [("other-terminology", "x-common"), ("test-terminology", "X-COMMON")]:
        assert len(propose(SharedCodeSource(common_codes=[listed]), example)) == 2, listed


def test_the_default_common_code_list_is_empty() -> None:
    """No list of common codes has been sourced; the caller passes one (#31)."""
    assert isinstance(DEFAULT_COMMON_CODES, frozenset)
    assert not DEFAULT_COMMON_CODES


@pytest.mark.parametrize("listed", [("", "x"), ("t", ""), (" ", "x"), ("t", "\t")])
def test_a_blank_common_code_is_refused(listed: tuple[str, str]) -> None:
    with pytest.raises(ValueError, match="common"):
        SharedCodeSource(common_codes=[listed])


def test_a_blank_ignored_terminology_is_refused() -> None:
    with pytest.raises(ValueError, match="terminolog"):
        SharedCodeSource(ignored_terminologies=[" "])


# --- what the suite cannot check (ADR-0020) -------------------------------------


def test_evidence_and_weight_do_not_depend_on_other_entries_with_the_code() -> None:
    acute, chronic = entry(1, [DIABETES]), entry(2, [DIABETES], path=PROBLEM)
    small = example_of([(acute, {0}), (chronic, {1})])
    crowded = example_of(
        [
            (acute, {0}),
            (chronic, {1}),
            (entry(3, [DIABETES], path=FAMILY), {2}),
            (entry(4, [DIABETES], path=FAMILY), {2}),
            (entry(5, [DIABETES]), {0, 1}),
        ]
    )
    source = SharedCodeSource(weight=0.5)

    in_small = set(propose(source, small))
    in_crowded = {
        e for e in propose(source, crowded) if (e.src_record_id, e.dst_record_id) in pairs(in_small)
    }

    assert in_small == in_crowded
    assert {e.weight for e in in_small} == {0.5}


def test_name_and_weight_are_configuration() -> None:
    acute, chronic = entry(1, [DIABETES]), entry(2, [DIABETES])
    edges = propose(
        SharedCodeSource(name="codes", weight=2), example_of([(acute, {0}), (chronic, {1})])
    )
    assert {(e.source, e.weight) for e in edges} == {("codes", 2.0)}


@pytest.mark.parametrize("weight", [math.inf, -math.inf, math.nan])
def test_a_weight_that_is_not_finite_is_refused(weight: float) -> None:
    with pytest.raises(ValueError, match="weight"):
        SharedCodeSource(weight=weight)


def test_a_blank_name_is_refused() -> None:
    with pytest.raises(ValueError, match="name"):
        SharedCodeSource(name=" ")


# --- review of #89 --------------------------------------------------------------


@pytest.mark.parametrize("terminology", [" SNOMED-CT", "SNOMED-CT ", "\tSNOMED-CT", "SNOMED-CT\n"])
def test_a_terminology_with_surrounding_white_space_does_not_match(terminology: str) -> None:
    acute, chronic = entry(1, [DIABETES]), entry(2, [coded("44054006", terminology)])
    assert propose(SharedCodeSource(), example_of([(acute, {0}), (chronic, {1})])) == []


def test_a_bare_string_of_common_codes_is_refused() -> None:
    with pytest.raises(TypeError, match="common_codes"):
        SharedCodeSource(common_codes="SNOMED-CT")  # type: ignore[arg-type]


@pytest.mark.parametrize("listed", ["ab", ("SNOMED-CT", 44054006), ("a", "b", "c"), [b"a", "b"]])
def test_a_common_code_that_is_not_a_pair_of_strings_is_refused(listed: object) -> None:
    with pytest.raises(TypeError, match="common"):
        SharedCodeSource(common_codes=[listed])  # type: ignore[list-item]


def test_a_bare_string_of_ignored_terminologies_is_refused() -> None:
    with pytest.raises(TypeError, match="ignored_terminologies"):
        SharedCodeSource(ignored_terminologies="local")


def test_an_ignored_terminology_that_is_not_a_string_is_refused() -> None:
    with pytest.raises(TypeError, match="ignored"):
        SharedCodeSource(ignored_terminologies=[1])  # type: ignore[list-item]


def test_a_common_code_may_be_a_two_item_list_as_yaml_gives_it() -> None:
    acute, chronic = entry(1, [COMMON]), entry(2, [COMMON])
    source = SharedCodeSource(common_codes=[["test-terminology", "x-common"]])  # type: ignore[list-item]
    assert propose(source, example_of([(acute, {0}), (chronic, {1})])) == []
