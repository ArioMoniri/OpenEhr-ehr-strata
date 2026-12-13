"""The composition context link source (issue 29, criterion 1, ADR-0020).

Criterion 1: entries in the same composition get ``same_composition`` edges
only across tiers, that is, only when the two entries are assigned to
different sets of tiers. Two entries of one composition in the same tiers get
no edge, and neither do entries of different compositions.

The source also passes the conformance suite of ``support.link_source_suite``
with an example that has Tier 2 records and edges with no end in Tier 2.
Nothing here is patient data; records come from ``support.index_examples``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from uuid import UUID

import pytest

from ehr_strata.contracts import CanonicalRecord, Edge, LinkSource, Tier, TierAssignment
from ehr_strata.links.context import SameCompositionSource
from support.index_examples import EHR_A, EHR_B, make_assignment, make_record
from support.link_source_suite import LinkExample, LinkSourceSuite

PROBLEM = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]"
SECOND_PROBLEM = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1 and name/value='Second']"
MEDICATION = "/content[openEHR-EHR-INSTRUCTION.medication_order.v3]"
FAMILY = "/content[openEHR-EHR-EVALUATION.family_history.v2]"


def entry(n: int, path: str, *, ehr_id: UUID = EHR_A) -> CanonicalRecord:
    """Return the entry at ``path`` of composition number ``n``."""
    return make_record(n, entry_path=path, ehr_id=ehr_id)


def example_of(layout: Iterable[tuple[CanonicalRecord, Iterable[Tier]]]) -> LinkExample:
    records: list[CanonicalRecord] = []
    assignments: dict[str, TierAssignment] = {}
    for record, tiers in layout:
        records.append(record)
        assignments[record.record_id] = make_assignment(record, tiers)
    return LinkExample(records=tuple(records), assignments=assignments)


def pairs(edges: Iterable[Edge]) -> set[tuple[str, str]]:
    return {(e.src_record_id, e.dst_record_id) for e in edges}


def propose(source: SameCompositionSource, example: LinkExample) -> list[Edge]:
    return list(source.propose(list(example.records), dict(example.assignments)))


# --- the conformance suite ------------------------------------------------------


class TestSameCompositionSourceConforms(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return SameCompositionSource()

    @pytest.fixture
    def example(self) -> LinkExample:
        """Composition 1 has entries in Tiers 0, 1, 1 and {0, 1}; composition 2
        has one in Tier 0 and one in Tier 2; composition 3, in EHR B, one in
        Tier 1 and one unassigned."""
        return example_of(
            [
                (entry(1, PROBLEM), {0}),
                (entry(1, SECOND_PROBLEM), {1}),
                (entry(1, MEDICATION), {1}),
                (entry(1, FAMILY), {0, 1}),
                (entry(2, PROBLEM), {0}),
                (entry(2, FAMILY), {2}),
                (entry(3, PROBLEM, ehr_id=EHR_B), {1}),
                (entry(3, MEDICATION, ehr_id=EHR_B), set()),
            ]
        )


# --- criterion 1 ----------------------------------------------------------------


def test_entries_of_one_composition_in_different_tiers_are_linked_both_ways() -> None:
    acute, chronic = entry(1, PROBLEM), entry(1, MEDICATION)
    example = example_of([(acute, {0}), (chronic, {1})])

    edges = propose(SameCompositionSource(), example)

    assert pairs(edges) == {
        (acute.record_id, chronic.record_id),
        (chronic.record_id, acute.record_id),
    }
    uid = acute.provenance.composition_uid
    for edge in edges:
        assert edge.edge_type == "same_composition"
        assert edge.source == "same_composition"
        assert dict(edge.evidence) == {"composition_uid": uid}
        assert edge.weight == 1.0


def test_entries_of_one_composition_in_the_same_tier_are_not_linked() -> None:
    first, second = entry(1, PROBLEM), entry(1, SECOND_PROBLEM)
    for tiers in ({0}, {1}, {0, 1}, {2}):
        example = example_of([(first, tiers), (second, tiers)])
        assert propose(SameCompositionSource(), example) == [], tiers


def test_only_the_pairs_across_tiers_are_linked_in_a_mixed_composition() -> None:
    a, b, c = entry(1, PROBLEM), entry(1, SECOND_PROBLEM), entry(1, MEDICATION)
    example = example_of([(a, {0}), (b, {1}), (c, {1})])

    got = pairs(propose(SameCompositionSource(), example))

    assert got == {
        (a.record_id, b.record_id),
        (b.record_id, a.record_id),
        (a.record_id, c.record_id),
        (c.record_id, a.record_id),
    }
    assert (b.record_id, c.record_id) not in got


def test_overlapping_but_different_tier_sets_count_as_different_tiers() -> None:
    both, chronic = entry(1, PROBLEM), entry(1, MEDICATION)
    example = example_of([(both, {0, 1}), (chronic, {1})])

    assert pairs(propose(SameCompositionSource(), example)) == {
        (both.record_id, chronic.record_id),
        (chronic.record_id, both.record_id),
    }


def test_entries_of_different_compositions_are_not_linked() -> None:
    acute, chronic = entry(1, PROBLEM), entry(2, MEDICATION)
    example = example_of([(acute, {0}), (chronic, {1})])

    assert propose(SameCompositionSource(), example) == []


def test_a_tier2_entry_is_linked_to_the_other_entries_of_its_composition() -> None:
    acute, family = entry(1, PROBLEM), entry(1, FAMILY)
    example = example_of([(acute, {0}), (family, {2})])

    assert pairs(propose(SameCompositionSource(), example)) == {
        (acute.record_id, family.record_id),
        (family.record_id, acute.record_id),
    }


def test_an_unassigned_entry_is_not_linked() -> None:
    acute, unassigned = entry(1, PROBLEM), entry(1, MEDICATION)
    example = example_of([(acute, {0}), (unassigned, set())])

    assert propose(SameCompositionSource(), example) == []


# --- what the suite cannot check (ADR-0020) -------------------------------------


def test_evidence_and_weight_do_not_depend_on_the_other_entries_of_the_composition() -> None:
    """Weight is configuration, not a count of entries, Tier 2 ones included."""
    acute, chronic = entry(1, PROBLEM), entry(1, MEDICATION)
    small = example_of([(acute, {0}), (chronic, {1})])
    crowded = example_of(
        [(acute, {0}), (chronic, {1}), (entry(1, FAMILY), {2}), (entry(1, SECOND_PROBLEM), {2})]
    )
    pair = {(acute.record_id, chronic.record_id), (chronic.record_id, acute.record_id)}

    source = SameCompositionSource(weight=0.5)
    in_small = {e for e in propose(source, small)}
    in_crowded = {e for e in propose(source, crowded) if (e.src_record_id, e.dst_record_id) in pair}

    assert in_small == in_crowded
    assert {e.weight for e in in_small} == {0.5}


def test_name_and_weight_are_configuration() -> None:
    acute, chronic = entry(1, PROBLEM), entry(1, MEDICATION)
    example = example_of([(acute, {0}), (chronic, {1})])

    edges = propose(SameCompositionSource(name="context", weight=2), example)

    assert {(e.source, e.weight) for e in edges} == {("context", 2.0)}


@pytest.mark.parametrize("weight", [math.inf, -math.inf, math.nan])
def test_a_weight_that_is_not_finite_is_refused(weight: float) -> None:
    with pytest.raises(ValueError, match="weight"):
        SameCompositionSource(weight=weight)


def test_a_blank_name_is_refused() -> None:
    with pytest.raises(ValueError, match="name"):
        SameCompositionSource(name=" ")
