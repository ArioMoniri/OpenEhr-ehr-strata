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
from ehr_strata.contracts.links import SYMMETRIC_EDGE_TYPES
from support.fake_link_source import FakeSharedCodeSource, shared_code_example
from support.link_source_suite import (
    LinkExample,
    LinkSourceSuite,
    check_deterministic,
    check_edges_keep_the_contract,
    check_example_yields_edges,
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
        (3, 7, "local:x1"),
        (4, 7, "local:x1"),
        (6, 7, "local:x2"),
    }
    assert pairs == one_way | {(b, a, code) for a, b, code in one_way}
    assert example.in_tier2() == {ids[3]}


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


# (source, check, part of the message the check must fail with)
BROKEN: list[Any] = [
    pytest.param(Altered(change_each(), name="  "), check_is_a_link_source, "name is blank"),
    pytest.param(Altered(nothing), check_example_yields_edges, "yields no edge"),
    pytest.param(
        Altered(change_each(source="other")), check_edges_keep_the_contract, "names source"
    ),
    pytest.param(Altered(first_edge_dangling), check_edges_keep_the_contract, "not a record"),
    pytest.param(Altered(first_edge_to_itself), check_edges_keep_the_contract, "to itself"),
    pytest.param(
        Altered(change_each(evidence={"code": " "})),
        check_edges_keep_the_contract,
        "blank evidence",
    ),
    pytest.param(
        Altered(change_each(evidence={"": "local:x1"})),
        check_edges_keep_the_contract,
        "blank evidence",
    ),
    pytest.param(Altered(twice), check_edges_keep_the_contract, "more than once"),
    pytest.param(Altered(one_way), check_edges_keep_the_contract, "without its reverse"),
    pytest.param(Altered(always_one), check_no_records_no_edges, "from no records"),
    pytest.param(Altered(counted()), check_deterministic, "another call"),
    pytest.param(Altered(by_position), check_order_independent, "in order"),
    pytest.param(Altered(mutating), check_inputs_unchanged, "records were changed"),
    pytest.param(Unchecked(), check_unassigned_records_get_no_edge, "unassigned record"),
    pytest.param(Altered(by_code_count), check_tier2_does_not_reach_other_edges, "Tier 2"),
]


@pytest.mark.parametrize(
    ("source", "check", "message"),
    BROKEN,
    ids=[
        "blank name",
        "vacuous example",
        "wrong source",
        "end not given",
        "self edge",
        "blank evidence value",
        "blank evidence key",
        "same edge twice",
        "one direction",
        "edge from nothing",
        "changes between calls",
        "order dependent",
        "changes its input",
        "unassigned",
        "tier 2 in the weight",
    ],
)
def test_each_check_catches_a_source_that_breaks_it(
    source: LinkSource, check: Callable[..., None], message: str
) -> None:
    takes_example = len(inspect.signature(check).parameters) == 2
    with pytest.raises(AssertionError, match=message):
        if takes_example:
            check(source, shared_code_example())
        else:
            check(source)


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
