"""Behaviour every ``LinkSource`` must show (ADR-0020).

Subclass :class:`LinkSourceSuite` in a test module and provide two fixtures:
``source``, the source under test, and ``example``, an input on which it
proposes at least one edge::

    class TestMySource(LinkSourceSuite):
        @pytest.fixture
        def source(self) -> LinkSource:
            return MySource(...)

        @pytest.fixture
        def example(self) -> LinkExample:
            return LinkExample(records=..., assignments=...)

The example must have a record in Tier 2 and, unless the source proposes only
hereditary edges, an edge with no end in Tier 2; the Tier 2 check fails
otherwise, because it would compare nothing. A record in Tier 2 is in no
other tier (``LinkExample`` refuses it). The suite adds unassigned records
of its own.

Each test calls one of the ``check_*`` functions, which raise
``AssertionError`` when the source breaks the contract. The contract tests in
``tests/contract/test_links_contract.py`` run the suite against
``support.fake_link_source`` and show that each check catches a source that
breaks it.

The suite checks what can be checked from the outside. ADR-0020 lists the
obligations it cannot check in general (no I/O, evidence only from the two
ends, distinct names, directed types one way, evidence never a cause, the
Tier 2 property beyond the example, configuration not derived from Tier 2);
issues 28 to 30 test those in their own unit tests.

Building an edge from another with ``edge.model_copy(update={"evidence":
...})`` skips the validator that freezes the evidence; build a new
``Edge(...)`` instead.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from ehr_strata.contracts import CanonicalRecord, Edge, LinkSource, TierAssignment
from ehr_strata.contracts.links import HEREDITARY_EDGE_TYPES, SYMMETRIC_EDGE_TYPES
from support.index_examples import record_id_for

PERMUTATION_SEEDS = range(5)
"""Seeds of the shuffles the order check runs, besides the reversal."""


@dataclass(frozen=True)
class LinkExample:
    """One input of ``LinkSource.propose`` that meets its preconditions.

    Raises:
        ValueError: if two records share a record ID, or the assignments are
            not keyed by exactly the records' IDs with matching
            ``TierAssignment.record_id``, or a record is in Tier 2 and
            another tier (the tier engine never assigns that, ADR-0016).
    """

    records: tuple[CanonicalRecord, ...]
    assignments: Mapping[str, TierAssignment] = field(repr=False)

    def __post_init__(self) -> None:
        ids = [r.record_id for r in self.records]
        if len(set(ids)) != len(ids):
            raise ValueError("two records share a record ID")
        if set(self.assignments) != set(ids):
            raise ValueError("assignments must be keyed by exactly the records' IDs")
        for key, assignment in self.assignments.items():
            if assignment.record_id != key:
                raise ValueError(f"the assignment under {key} is for {assignment.record_id}")
            if 2 in assignment.tiers and len(assignment.tiers) > 1:
                raise ValueError(f"{key} is in Tier 2 and another tier; Tier 2 only is the rule")
        object.__setattr__(self, "assignments", MappingProxyType(dict(self.assignments)))

    def reordered(self, order: Sequence[int]) -> LinkExample:
        """Return the same input with the records, and the mapping, in ``order``."""
        records = tuple(self.records[i] for i in order)
        return LinkExample(records, {r.record_id: self.assignments[r.record_id] for r in records})

    def without(self, record_ids: set[str]) -> LinkExample:
        """Return the input without the records in ``record_ids``."""
        records = tuple(r for r in self.records if r.record_id not in record_ids)
        return LinkExample(records, {r.record_id: self.assignments[r.record_id] for r in records})

    def in_tier2(self) -> set[str]:
        """Return the IDs of the records assigned to Tier 2."""
        return {key for key, a in self.assignments.items() if 2 in a.tiers}


def propose(source: LinkSource, example: LinkExample) -> list[Edge]:
    """Call ``source.propose`` on ``example`` and return the edges as a list."""
    return list(source.propose(list(example.records), dict(example.assignments)))


def identity(edge: Edge) -> tuple[object, ...]:
    """Return what identifies an edge in the store: everything but its weight."""
    return (
        edge.src_record_id,
        edge.dst_record_id,
        edge.edge_type,
        edge.source,
        tuple(sorted(edge.evidence.items())),
    )


def unassigned_copies(example: LinkExample) -> LinkExample:
    """Return ``example`` plus an unassigned copy of every record.

    A copy is the record in a composition of its own (another versioned
    object ID, so another record ID), with the same content otherwise. Its
    assignment has no tiers.
    """
    records = list(example.records)
    assignments = dict(example.assignments)
    for n, record in enumerate(example.records):
        object_id = f"ffffffff-ffff-4fff-8fff-{n:012x}"
        _, rest = record.provenance.composition_uid.split("::", 1)
        provenance = record.provenance.model_copy(
            update={"composition_uid": f"{object_id}::{rest}"}
        )
        copy = record.model_copy(
            update={
                "record_id": record_id_for(object_id, record.provenance.entry_path),
                "provenance": provenance,
            }
        )
        records.append(copy)
        assignments[copy.record_id] = assignments[record.record_id].model_copy(
            update={"record_id": copy.record_id, "tiers": frozenset(), "band": None}
        )
    return LinkExample(tuple(records), assignments)


# --- the checks ----------------------------------------------------------------


def check_is_a_link_source(source: LinkSource) -> None:
    """The source has the Protocol's members and a non-blank name."""
    assert isinstance(source, LinkSource), "not a LinkSource"
    assert isinstance(source.name, str), "name is not a str"
    assert source.name.strip(), "name is blank"


def check_example_yields_edges(source: LinkSource, example: LinkExample) -> None:
    """The example is not vacuous: the source proposes at least one edge on it."""
    assert propose(source, example), "the example yields no edge; the other checks prove nothing"


def check_edges_keep_the_contract(source: LinkSource, example: LinkExample) -> None:
    """Every edge is well formed for the source and its input (ADR-0020)."""
    edges = propose(source, example)
    given = {r.record_id for r in example.records}
    for edge in edges:
        assert isinstance(edge, Edge), f"not an Edge: {edge!r}"
        assert edge.source == source.name, f"edge names source {edge.source!r}"
        for end in (edge.src_record_id, edge.dst_record_id):
            assert end in given, f"edge end {end} is not a record that was given"
            assert example.assignments[end].tiers, f"edge end {end} is unassigned"
        assert edge.src_record_id != edge.dst_record_id, "edge from a record to itself"
        for key, value in edge.evidence.items():
            assert key.strip() and value.strip(), f"blank evidence {key!r}: {value!r}"
    counts = Counter(identity(e) for e in edges)
    twice = [i for i, n in counts.items() if n > 1]
    assert not twice, f"the same edge is proposed more than once: {twice}"
    for edge in edges:
        if edge.edge_type in SYMMETRIC_EDGE_TYPES:
            reverse = edge.model_copy(
                update={"src_record_id": edge.dst_record_id, "dst_record_id": edge.src_record_id}
            )
            assert reverse in edges, f"{edge.edge_type} edge without its reverse: {edge!r}"


def check_hereditary_edges_reach_tier2(source: LinkSource, example: LinkExample) -> None:
    """Every edge of a hereditary type has an end assigned to Tier 2 (ADR-0012)."""
    tier2 = example.in_tier2()
    for edge in propose(source, example):
        if edge.edge_type in HEREDITARY_EDGE_TYPES:
            assert edge.src_record_id in tier2 or edge.dst_record_id in tier2, (
                f"{edge.edge_type} edge with no end in Tier 2: {edge!r}"
            )


def check_no_records_no_edges(source: LinkSource) -> None:
    """An empty input gives no edge."""
    assert propose(source, LinkExample((), {})) == [], "edges from no records"


def check_deterministic(source: LinkSource, example: LinkExample) -> None:
    """The same input gives the same edges, call after call."""
    first = Counter(propose(source, example))
    for _ in range(3):
        assert Counter(propose(source, example)) == first, "another call gave other edges"


def check_order_independent(source: LinkSource, example: LinkExample) -> None:
    """The order of the records and of the mapping does not change the edges.

    The records and the mapping are reordered together, and then the mapping
    alone, so a source that pairs them by position rather than by key fails.
    """
    expected = Counter(propose(source, example))
    n = len(example.records)
    orders = [list(reversed(range(n)))]
    for seed in PERMUTATION_SEEDS:
        order = list(range(n))
        random.Random(seed).shuffle(order)
        orders.append(order)
    for order in orders:
        got = Counter(propose(source, example.reordered(order)))
        assert got == expected, f"records in order {order} gave other edges"
    for order in orders:
        keys = [example.records[i].record_id for i in order]
        mapping = {key: example.assignments[key] for key in keys}
        got = Counter(source.propose(list(example.records), mapping))
        assert got == expected, f"the mapping in order {order} gave other edges"


def check_inputs_unchanged(source: LinkSource, example: LinkExample) -> None:
    """``propose`` changes neither the sequence nor the mapping it is given."""
    records = list(example.records)
    assignments = dict(example.assignments)
    list(source.propose(records, assignments))
    assert records == list(example.records), "the records were changed"
    assert assignments == dict(example.assignments), "the assignments were changed"
    assert list(assignments) == list(example.assignments), "the mapping was reordered"


def check_unassigned_records_get_no_edge(source: LinkSource, example: LinkExample) -> None:
    """A record without tiers is the end of no edge, whatever it carries.

    The store refuses an edge to a record it does not hold, and an unassigned
    record is held in no tier.
    """
    padded = unassigned_copies(example)
    unassigned = {key for key, a in padded.assignments.items() if not a.tiers}
    for edge in propose(source, padded):
        assert edge.src_record_id not in unassigned, f"edge from unassigned record: {edge!r}"
        assert edge.dst_record_id not in unassigned, f"edge to unassigned record: {edge!r}"


def check_tier2_does_not_reach_other_edges(source: LinkSource, example: LinkExample) -> None:
    """Edges with no end in Tier 2 are the same with the Tier 2 records left out.

    Such edges are stored where a reader without the Tier 2 scope sees them,
    so nothing in them, not even their weight, may depend on a Tier 2 record
    (project rule 6, invariant I4).

    The example must have a Tier 2 record, and unless the source proposes
    only hereditary edges, which always have an end in Tier 2, at least one
    edge with no end in Tier 2; otherwise the check would compare nothing.
    It covers only the example given.
    """
    tier2 = example.in_tier2()
    assert tier2, "the example has no Tier 2 record; this check would prove nothing"
    edges = propose(source, example)
    outside = Counter(
        e for e in edges if e.src_record_id not in tier2 and e.dst_record_id not in tier2
    )
    if not all(e.edge_type in HEREDITARY_EDGE_TYPES for e in edges):
        assert outside, (
            "the example gives no edge with no end in Tier 2; this check would prove nothing"
        )
    assert Counter(propose(source, example.without(tier2))) == outside, (
        "edges outside Tier 2 change when Tier 2 records are left out"
    )


# --- the suite -----------------------------------------------------------------


class LinkSourceSuite:
    """The conformance tests. See the module docstring for how to use them."""

    def test_the_source_is_a_link_source(self, source: LinkSource) -> None:
        check_is_a_link_source(source)

    def test_the_example_yields_edges(self, source: LinkSource, example: LinkExample) -> None:
        check_example_yields_edges(source, example)

    def test_every_edge_keeps_the_contract(self, source: LinkSource, example: LinkExample) -> None:
        check_edges_keep_the_contract(source, example)

    def test_hereditary_edges_reach_tier2(self, source: LinkSource, example: LinkExample) -> None:
        check_hereditary_edges_reach_tier2(source, example)

    def test_no_records_give_no_edges(self, source: LinkSource) -> None:
        check_no_records_no_edges(source)

    def test_the_same_input_gives_the_same_edges(
        self, source: LinkSource, example: LinkExample
    ) -> None:
        check_deterministic(source, example)

    def test_the_order_of_the_input_does_not_matter(
        self, source: LinkSource, example: LinkExample
    ) -> None:
        check_order_independent(source, example)

    def test_the_input_is_not_changed(self, source: LinkSource, example: LinkExample) -> None:
        check_inputs_unchanged(source, example)

    def test_unassigned_records_get_no_edge(self, source: LinkSource, example: LinkExample) -> None:
        check_unassigned_records_get_no_edge(source, example)

    def test_tier2_records_do_not_change_other_edges(
        self, source: LinkSource, example: LinkExample
    ) -> None:
        check_tier2_does_not_reach_other_edges(source, example)
