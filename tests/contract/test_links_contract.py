"""Contract tests for edges and link sources (issue 27, SPEC section 7, ADR-0020).

Criterion 1: ``Edge`` and the ``EdgeType`` values, as the link contract
imports them from the index contract, and the shape of ``LinkSource`` are
pinned.

Criterion 2: an edge names its source and carries evidence; one without is
rejected.

Criterion 3: a fake source passes the conformance suite of
``support.link_source_suite``. The suite is also run against sources that
break one rule each, to show that every check catches what it is for.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any, Literal, get_args, get_type_hints

import pytest
from pydantic import ValidationError

from ehr_strata import contracts
from ehr_strata.contracts import CanonicalRecord, Edge, EdgeType, LinkSource, TierAssignment
from ehr_strata.contracts import index as index_contract
from ehr_strata.contracts import links as links_contract
from ehr_strata.contracts.links import (
    DIRECTED_EDGE_TYPES,
    HEREDITARY_EDGE_TYPES,
    SYMMETRIC_EDGE_TYPES,
)
from support.fake_link_source import FakeSharedCodeSource, shared_code_example
from support.index_examples import make_assignment
from support.link_source_suite import (
    LinkExample,
    LinkSourceSuite,
    check_deterministic,
    check_edges_keep_the_contract,
    check_example_yields_edges,
    check_hereditary_edges_reach_tier2,
    check_inputs_unchanged,
    check_is_a_link_source,
    check_no_records_no_edges,
    check_order_independent,
    check_tier2_does_not_reach_other_edges,
    check_unassigned_records_get_no_edge,
)

pytestmark = pytest.mark.contract

EdgeTypeType = Literal[
    "rm_link",
    "shared_code",
    "same_composition",
    "same_folder",
    "item_tag",
    "condition_to_family_history",
    "condition_to_variant",
    "drug_to_variant",
    "patient_to_relative",
]

# --- Criterion 1: Edge, EdgeType and the LinkSource shape ------------------------


def test_the_link_contract_imports_edge_and_edge_type_from_the_index_contract() -> None:
    # One definition, not two that could drift apart (issue 27, note after #20).
    assert links_contract.Edge is index_contract.Edge
    assert links_contract.EdgeType is index_contract.EdgeType
    assert inspect.getmodule(links_contract.Edge) is index_contract


def test_link_source_is_exported_from_the_contracts_package() -> None:
    assert "LinkSource" in contracts.__all__
    assert contracts.LinkSource is links_contract.LinkSource


def test_edge_type_values_are_pinned() -> None:
    assert get_args(EdgeType) == get_args(EdgeTypeType)


def test_edge_fields_are_pinned() -> None:
    assert {n: f.annotation for n, f in Edge.model_fields.items()} == {
        "src_record_id": str,
        "dst_record_id": str,
        "edge_type": EdgeTypeType,
        "source": str,
        "evidence": Mapping[str, str],
        "weight": float,
    }
    assert all(f.is_required() for f in Edge.model_fields.values())
    assert Edge.model_config.get("frozen") is True
    assert Edge.model_config.get("extra") == "forbid"


def test_symmetric_edge_types_are_pinned() -> None:
    assert (
        frozenset({"shared_code", "same_composition", "same_folder", "item_tag"})
        == SYMMETRIC_EDGE_TYPES
    )
    assert set(get_args(EdgeType)) >= SYMMETRIC_EDGE_TYPES


def test_directed_and_hereditary_edge_types_are_pinned() -> None:
    assert (
        frozenset(
            {
                "rm_link",
                "condition_to_family_history",
                "condition_to_variant",
                "drug_to_variant",
                "patient_to_relative",
            }
        )
        == DIRECTED_EDGE_TYPES
    )
    assert (
        frozenset(
            {
                "condition_to_family_history",
                "condition_to_variant",
                "drug_to_variant",
                "patient_to_relative",
            }
        )
        == HEREDITARY_EDGE_TYPES
    )


def test_every_edge_type_is_either_symmetric_or_directed() -> None:
    # A new edge type fails here until someone decides which it is.
    assert not SYMMETRIC_EDGE_TYPES & DIRECTED_EDGE_TYPES
    assert frozenset(get_args(EdgeType)) == SYMMETRIC_EDGE_TYPES | DIRECTED_EDGE_TYPES
    assert HEREDITARY_EDGE_TYPES <= DIRECTED_EDGE_TYPES


def test_the_constants_are_exported_from_the_contracts_package() -> None:
    for name in ("SYMMETRIC_EDGE_TYPES", "DIRECTED_EDGE_TYPES", "HEREDITARY_EDGE_TYPES"):
        assert name in contracts.__all__
        assert getattr(contracts, name) is getattr(links_contract, name)


def test_link_source_has_exactly_a_name_and_propose() -> None:
    assert get_type_hints(LinkSource) == {"name": str}
    methods = {n for n, v in vars(LinkSource).items() if not n.startswith("_") and callable(v)}
    assert methods == {"propose"}


def test_propose_signature_is_pinned() -> None:
    propose = LinkSource.propose
    assert not inspect.iscoroutinefunction(propose), "propose is synchronous"
    parameters = list(inspect.signature(propose).parameters.values())
    assert [p.name for p in parameters] == ["self", "records", "assignments"]
    for parameter in parameters[1:]:
        assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
        assert parameter.default is inspect.Parameter.empty
    assert get_type_hints(propose) == {
        "records": Sequence[CanonicalRecord],
        "assignments": Mapping[str, TierAssignment],
        "return": Iterable[Edge],
    }


def test_link_source_can_be_checked_at_runtime() -> None:
    assert isinstance(FakeSharedCodeSource(), LinkSource)
    assert not isinstance(object(), LinkSource)


# --- Criterion 2: a source and evidence, or no edge ---------------------------------


def edge_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "src_record_id": "a" * 64,
        "dst_record_id": "b" * 64,
        "edge_type": "shared_code",
        "source": "fake_shared_code",
        "evidence": {"code": "local:x1"},
        "weight": 1.0,
    }
    return base | changes


def test_an_edge_names_its_source_and_carries_evidence() -> None:
    edge = Edge(**edge_kwargs())
    assert edge.source == "fake_shared_code"
    assert dict(edge.evidence) == {"code": "local:x1"}


@pytest.mark.parametrize("missing", ["source", "evidence"])
def test_an_edge_without_source_or_evidence_is_rejected(missing: str) -> None:
    kwargs = edge_kwargs()
    del kwargs[missing]
    with pytest.raises(ValidationError):
        Edge(**kwargs)


@pytest.mark.parametrize(
    "changes",
    [{"evidence": {}}, {"source": ""}, {"evidence": None}, {"source": None}],
    ids=["empty evidence", "empty source", "null evidence", "null source"],
)
def test_an_edge_with_empty_source_or_evidence_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Edge(**edge_kwargs(**changes))


# --- Criterion 3: a fake source passes the conformance suite ------------------------


class TestFakeSharedCodeSource(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return FakeSharedCodeSource()

    @pytest.fixture
    def example(self) -> LinkExample:
        return shared_code_example()


def test_the_fake_proposes_what_its_example_says() -> None:
    # The suite is only as good as its example: pin what the fake gives on it.
    example = shared_code_example()
    ids = [r.record_id for r in example.records]
    pairs = {
        (ids.index(e.src_record_id) + 1, ids.index(e.dst_record_id) + 1, e.evidence["code"])
        for e in FakeSharedCodeSource().propose(example.records, example.assignments)
    }
    one_way = {
        (1, 2, "local:x1"),
        (1, 3, "local:x1"),
        (1, 4, "local:x1"),
        (1, 7, "local:x1"),
        (2, 4, "local:x1"),
        (2, 7, "local:x1"),
        (3, 4, "local:x1"),
        (3, 6, "local:x2"),
        (3, 7, "local:x1"),
        (3, 7, "local:x2"),
        (4, 7, "local:x1"),
        (6, 7, "local:x2"),
    }
    assert pairs == one_way | {(b, a, code) for a, b, code in one_way}
    assert example.in_tier2() == {ids[3]}
    # Records 3 and 7 share two codes: two edges each way, told apart by evidence.
    both = [
        e
        for e in FakeSharedCodeSource().propose(example.records, example.assignments)
        if {e.src_record_id, e.dst_record_id} == {ids[2], ids[6]}
    ]
    assert len(both) == 4


# --- every check catches a source that breaks it ------------------------------------

Transform = Callable[
    [list[Edge], Sequence[CanonicalRecord], Mapping[str, TierAssignment]], list[Edge]
]


class Altered:
    """The fake source with its output, or its input, changed by ``transform``."""

    def __init__(
        self,
        transform: Transform,
        *,
        name: str = "fake_shared_code",
        inner: LinkSource | None = None,
    ) -> None:
        self.name = name
        self._transform = transform
        self._inner = inner or FakeSharedCodeSource()

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[Edge]:
        edges = list(self._inner.propose(records, assignments))
        yield from self._transform(edges, records, assignments)


def change_each(**update: Any) -> Transform:
    return lambda edges, _r, _a: [e.model_copy(update=update) for e in edges]


class Unchecked:
    """Treats every record as assigned, alternating Tier 0 and Tier 1."""

    name = "fake_shared_code"

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[Edge]:
        pretended = {
            key: assignments[key].model_copy(update={"tiers": frozenset({i % 2})})
            for i, key in enumerate(sorted(assignments))
        }
        yield from FakeSharedCodeSource().propose(records, pretended)


def counted() -> Transform:
    calls = iter(range(1_000_000))
    return lambda edges, _r, _a: [
        e.model_copy(update={"weight": float(next(calls))}) for e in edges
    ]


def by_position(edges: list[Edge], records: Sequence[CanonicalRecord], _a: object) -> list[Edge]:
    position = {r.record_id: float(i) for i, r in enumerate(records)}
    return [e.model_copy(update={"weight": position[e.src_record_id]}) for e in edges]


def by_code_count(edges: list[Edge], records: Sequence[CanonicalRecord], _a: object) -> list[Edge]:
    # The weight counts every record with the code, Tier 2 included.
    count = {
        f"{c.terminology}:{c.code}": float(sum(c in r.codes for r in records))
        for r in records
        for c in r.codes
    }
    return [e.model_copy(update={"weight": count[e.evidence["code"]]}) for e in edges]


def mutating(edges: list[Edge], records: Sequence[CanonicalRecord], _a: object) -> list[Edge]:
    if isinstance(records, list):
        records.reverse()
    return edges


def first_edge_dangling(edges: list[Edge], _r: object, _a: object) -> list[Edge]:
    return [edges[0].model_copy(update={"dst_record_id": "f" * 64}), *edges[1:]]


def first_edge_to_itself(edges: list[Edge], _r: object, _a: object) -> list[Edge]:
    return [edges[0].model_copy(update={"dst_record_id": edges[0].src_record_id}), *edges[1:]]


def one_way(edges: list[Edge], _r: object, _a: object) -> list[Edge]:
    return [e for e in edges if e.src_record_id < e.dst_record_id]


def twice(edges: list[Edge], _r: object, _a: object) -> list[Edge]:
    return [*edges, *(e.model_copy(update={"weight": 2.0}) for e in edges)]


def always_one(_e: object, _r: object, _a: object) -> list[Edge]:
    return [Edge(**edge_kwargs())]


def nothing(_e: object, _r: object, _a: object) -> list[Edge]:
    return []


class PositionalZip:
    """Pairs ``records[i]`` with the i-th assignment in mapping order, not by key."""

    name = "fake_shared_code"

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[Edge]:
        paired = {
            r.record_id: a.model_copy(update={"record_id": r.record_id})
            for r, a in zip(records, assignments.values(), strict=True)
        }
        yield from FakeSharedCodeSource().propose(records, paired)


class Tier2CountWeight:
    """Weight is 1 + the number of Tier 2 records given: Tier 2 leaks into every edge."""

    name = "fake_shared_code"

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[Edge]:
        in_tier2 = sum(2 in assignments[r.record_id].tiers for r in records)
        for edge in FakeSharedCodeSource().propose(records, assignments):
            yield edge.model_copy(update={"weight": 1.0 + in_tier2})


class NoPropose:
    name = "fake_shared_code"


class NumberName:
    name = 3

    def propose(self, records: object, assignments: object) -> list[Edge]:
        return []


def as_dicts(edges: list[Edge], _r: object, _a: object) -> list[Any]:
    return [e.model_dump() for e in edges]


def reverse_weighs_more(edges: list[Edge], _r: object, _a: object) -> list[Edge]:
    return [
        e.model_copy(update={"weight": 2.0}) if e.src_record_id > e.dst_record_id else e
        for e in edges
    ]


def drops_an_assignment(
    edges: list[Edge], _r: object, assignments: Mapping[str, TierAssignment]
) -> list[Edge]:
    if isinstance(assignments, dict):
        assignments.pop(next(iter(assignments)))
    return edges


def reorders_the_mapping(
    edges: list[Edge], _r: object, assignments: Mapping[str, TierAssignment]
) -> list[Edge]:
    if isinstance(assignments, dict):
        first = next(iter(assignments))
        assignments[first] = assignments.pop(first)
    return edges


def from_unassigned(
    edges: list[Edge], _r: object, assignments: Mapping[str, TierAssignment]
) -> list[Edge]:
    return [
        e
        for e in edges
        if not assignments[e.src_record_id].tiers and assignments[e.dst_record_id].tiers
    ]


def to_unassigned(
    edges: list[Edge], _r: object, assignments: Mapping[str, TierAssignment]
) -> list[Edge]:
    return [
        e
        for e in edges
        if assignments[e.src_record_id].tiers and not assignments[e.dst_record_id].tiers
    ]


def as_type(edge_type: str) -> Transform:
    # A directed type, one way, between records that may all be outside Tier 2.
    return lambda edges, _r, _a: [
        e.model_copy(update={"edge_type": edge_type})
        for e in edges
        if e.src_record_id < e.dst_record_id
    ]


def without_tier2() -> LinkExample:
    example = shared_code_example()
    return example.without(example.in_tier2())


def only_edges_into_tier2() -> LinkExample:
    # Records 1 (Tier 0) and 4 (Tier 2): every shared_code edge has an end in Tier 2.
    example = shared_code_example()
    keep = {example.records[0].record_id, example.records[3].record_id}
    return example.without({r.record_id for r in example.records} - keep)


def without_unassigned() -> LinkExample:
    # Only the suite's own unassigned copies are left to catch a source that links them.
    example = shared_code_example()
    return example.without({k for k, a in example.assignments.items() if not a.tiers})


# (id, source, check, part of the message the check must fail with, example)
BROKEN: list[tuple[str, Any, Callable[..., None], str, Callable[[], LinkExample]]] = [
    (
        "blank name",
        Altered(change_each(), name="  "),
        check_is_a_link_source,
        "name is blank",
        shared_code_example,
    ),
    ("no propose", NoPropose(), check_is_a_link_source, "not a LinkSource", shared_code_example),
    ("name not a str", NumberName(), check_is_a_link_source, "not a str", shared_code_example),
    (
        "vacuous example",
        Altered(nothing),
        check_example_yields_edges,
        "yields no edge",
        shared_code_example,
    ),
    (
        "not an Edge",
        Altered(as_dicts),
        check_edges_keep_the_contract,
        "not an Edge",
        shared_code_example,
    ),
    (
        "wrong source",
        Altered(change_each(source="other")),
        check_edges_keep_the_contract,
        "names source",
        shared_code_example,
    ),
    (
        "end not given",
        Altered(first_edge_dangling),
        check_edges_keep_the_contract,
        "not a record",
        shared_code_example,
    ),
    (
        "self edge",
        Altered(first_edge_to_itself),
        check_edges_keep_the_contract,
        "to itself",
        shared_code_example,
    ),
    (
        "blank evidence value",
        Altered(change_each(evidence={"code": " "})),
        check_edges_keep_the_contract,
        "blank evidence",
        shared_code_example,
    ),
    (
        "blank evidence key",
        Altered(change_each(evidence={"": "local:x1"})),
        check_edges_keep_the_contract,
        "blank evidence",
        shared_code_example,
    ),
    (
        "same edge twice",
        Altered(twice),
        check_edges_keep_the_contract,
        "more than once",
        shared_code_example,
    ),
    (
        "one direction",
        Altered(one_way),
        check_edges_keep_the_contract,
        "without its reverse",
        shared_code_example,
    ),
    (
        "reverse with another weight",
        Altered(reverse_weighs_more),
        check_edges_keep_the_contract,
        "without its reverse",
        shared_code_example,
    ),
    *(
        (
            f"{t} outside tier 2",
            Altered(as_type(t)),
            check_hereditary_edges_reach_tier2,
            "no end in Tier 2",
            shared_code_example,
        )
        for t in sorted(HEREDITARY_EDGE_TYPES)
    ),
    (
        "edge from nothing",
        Altered(always_one),
        check_no_records_no_edges,
        "from no records",
        shared_code_example,
    ),
    (
        "changes between calls",
        Altered(counted()),
        check_deterministic,
        "another call",
        shared_code_example,
    ),
    (
        "order dependent",
        Altered(by_position),
        check_order_independent,
        "in order",
        shared_code_example,
    ),
    (
        "mapping order dependent",
        PositionalZip(),
        check_order_independent,
        "mapping",
        shared_code_example,
    ),
    (
        "changes its records",
        Altered(mutating),
        check_inputs_unchanged,
        "records were changed",
        shared_code_example,
    ),
    (
        "changes its assignments",
        Altered(drops_an_assignment),
        check_inputs_unchanged,
        "assignments were changed",
        shared_code_example,
    ),
    (
        "reorders its assignments",
        Altered(reorders_the_mapping),
        check_inputs_unchanged,
        "mapping was reordered",
        shared_code_example,
    ),
    (
        "edge end unassigned",
        Unchecked(),
        check_edges_keep_the_contract,
        "is unassigned",
        shared_code_example,
    ),
    (
        "unassigned",
        Unchecked(),
        check_unassigned_records_get_no_edge,
        "unassigned record",
        shared_code_example,
    ),
    (
        "from unassigned copies",
        Altered(from_unassigned, inner=Unchecked()),
        check_unassigned_records_get_no_edge,
        "from unassigned record",
        without_unassigned,
    ),
    (
        "to unassigned copies",
        Altered(to_unassigned, inner=Unchecked()),
        check_unassigned_records_get_no_edge,
        "to unassigned record",
        without_unassigned,
    ),
    (
        "tier 2 in the weight",
        Altered(by_code_count),
        check_tier2_does_not_reach_other_edges,
        "Tier 2",
        shared_code_example,
    ),
    (
        "tier 2 count, example without tier 2",
        Tier2CountWeight(),
        check_tier2_does_not_reach_other_edges,
        "no Tier 2 record",
        without_tier2,
    ),
    (
        "example with no edge outside tier 2",
        FakeSharedCodeSource(),
        check_tier2_does_not_reach_other_edges,
        "no edge with no end in Tier 2",
        only_edges_into_tier2,
    ),
]


@pytest.mark.parametrize(
    ("source", "check", "message", "example"),
    [pytest.param(*case[1:], id=case[0]) for case in BROKEN],
)
def test_each_check_catches_a_source_that_breaks_it(
    source: LinkSource,
    check: Callable[..., None],
    message: str,
    example: Callable[[], LinkExample],
) -> None:
    takes_example = len(inspect.signature(check).parameters) == 2
    with pytest.raises(AssertionError, match=message):
        if takes_example:
            check(source, example())
        else:
            check(source)


def test_the_tier2_check_passes_a_hereditary_source_with_no_edge_outside_tier2() -> None:
    # A hereditary source has no edge without a Tier 2 end; that is not a vacuous example.
    def hereditary(edges: list[Edge], _r: object, a: Mapping[str, TierAssignment]) -> list[Edge]:
        return [
            e.model_copy(update={"edge_type": "condition_to_family_history"})
            for e in edges
            if 2 in a[e.dst_record_id].tiers
        ]

    check_tier2_does_not_reach_other_edges(Altered(hereditary), only_edges_into_tier2())
    check_hereditary_edges_reach_tier2(Altered(hereditary), only_edges_into_tier2())


def test_an_example_that_breaks_the_preconditions_is_refused() -> None:
    example = shared_code_example()
    first = example.records[0]
    with pytest.raises(ValueError, match="share a record ID"):
        LinkExample((first, first), example.assignments)
    with pytest.raises(ValueError, match="keyed by exactly"):
        LinkExample(example.records[:1], example.assignments)
    wrong = {first.record_id: example.assignments[example.records[1].record_id]}
    with pytest.raises(ValueError, match="is for"):
        LinkExample((first,), wrong)
    in_two = {first.record_id: make_assignment(first, {1, 2})}
    with pytest.raises(ValueError, match="Tier 2 only"):
        LinkExample((first,), in_two)
