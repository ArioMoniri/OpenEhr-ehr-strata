"""Contract tests for the index store (issue 20, SPEC sections 7 and 8, ADR-0017).

Criterion 4: the ``IndexStore`` method signatures are pinned.

Beyond that criterion this file pins the models the signatures name (``Edge``,
``StructuredFilter`` and the three the spec leaves undefined: ``TierQuery``,
``Hit``, ``EdgeHit``), the reference meaning of a structured filter, and runs
the conformance suite of ``support.index_store_suite`` against the in-memory
reference store.
"""

from __future__ import annotations

import inspect
import math
import operator
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, get_args, get_type_hints
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from ehr_strata.contracts import (
    CanonicalRecord,
    Coded,
    Edge,
    EdgeHit,
    EdgeType,
    Hit,
    IndexDimensionError,
    IndexStore,
    Provenance,
    Quantity,
    QuantityOperator,
    QuantityPredicate,
    StructuredFilter,
    Tier,
    TierAccessError,
    TierAssignment,
    TierQuery,
)
from support.index_examples import (
    AS_OF,
    DIM,
    EHR_A,
    ENTRY_TIME,
    coded,
    make_record,
    quantity,
    unit_vector,
)
from support.index_store_suite import IndexStoreSuite, StorePair
from support.memory_index_store import MemoryIndexStore

pytestmark = pytest.mark.contract

BandType = Literal["current", "past"]
TierType = Literal[0, 1, 2]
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

# --- Criterion 4: the IndexStore signatures ----------------------------------

EXPECTED_METHODS: dict[str, dict[str, Any]] = {
    "upsert": {
        "rec": CanonicalRecord,
        "asg": TierAssignment,
        "text": str,
        "vector": Sequence[float],
        "return": type(None),
    },
    "delete_composition": {"versioned_object_id": str, "return": int},
    "replace_edges": {"ehr_id": UUID, "edges": Iterable[Edge], "return": type(None)},
    "search": {"tier": TierType, "q": TierQuery, "return": list[Hit]},
    "neighbours": {
        "record_ids": Sequence[str],
        "to_tier": TierType,
        "edge_types": Collection[EdgeTypeType] | None,
        "return": list[EdgeHit],
    },
    "fingerprint": {"return": str},
}


def test_index_store_has_exactly_the_methods_of_the_spec() -> None:
    public = {name for name in vars(IndexStore) if not name.startswith("_")}
    assert public == set(EXPECTED_METHODS)


@pytest.mark.parametrize("name", sorted(EXPECTED_METHODS))
def test_index_store_method_signature_is_pinned(name: str) -> None:
    method = getattr(IndexStore, name)
    assert inspect.iscoroutinefunction(method), f"{name} must be async"

    parameters = list(inspect.signature(method).parameters.values())
    assert parameters[0].name == "self"
    expected = EXPECTED_METHODS[name]
    assert [p.name for p in parameters[1:]] == [k for k in expected if k != "return"]
    for parameter in parameters[1:]:
        assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
        assert parameter.default is inspect.Parameter.empty, f"{name}({parameter.name}) default"
    assert get_type_hints(method) == expected


def test_index_store_can_be_checked_at_runtime() -> None:
    assert isinstance(MemoryIndexStore(DIM), IndexStore)
    assert not isinstance(object(), IndexStore)


def test_the_errors_are_the_builtin_kinds() -> None:
    # Callers may catch the built-in type without importing the contract.
    assert issubclass(IndexDimensionError, ValueError)
    assert issubclass(TierAccessError, PermissionError)


# --- The models the signatures name --------------------------------------------

EXPECTED_FIELDS: dict[type[BaseModel], dict[str, Any]] = {
    Edge: {
        "src_record_id": str,
        "dst_record_id": str,
        "edge_type": EdgeTypeType,
        "source": str,
        "evidence": Mapping[str, str],
        "weight": float,
    },
    QuantityPredicate: {
        "name": str | None,
        "code": Coded | None,
        "operator": Literal["<", "<=", "=", ">=", ">", "between"],
        "magnitude": float,
        "magnitude_to": float | None,
        "units": str,
    },
    StructuredFilter: {
        "code": Coded | None,
        "archetype_node_id": str | None,
        "quantity": QuantityPredicate | None,
        "time_from": datetime | None,
        "time_to": datetime | None,
    },
    TierQuery: {
        "ehr_id": UUID,
        "vector": tuple[float, ...] | None,
        "text": str | None,
        "filters": tuple[StructuredFilter, ...],
        "k": int,
        "include_past": bool,
    },
    Hit: {
        "record_id": str,
        "tier": TierType,
        "band": BandType | None,
        "text": str,
        "codes": tuple[Coded, ...],
        "quantities": tuple[Quantity, ...],
        "entry_time": datetime | None,
        "rules_fired": tuple[str, ...],
        "as_of": datetime,
        "provenance": Provenance,
        "distance": float | None,
        "rank": float | None,
    },
    EdgeHit: {"edge": Edge, "hit": Hit},
}

EXPECTED_DEFAULTS: dict[type[BaseModel], dict[str, Any]] = {
    Edge: {},
    QuantityPredicate: {"name": None, "code": None, "magnitude_to": None},
    # Exactly the defaults SPEC section 7 gives.
    StructuredFilter: {
        "code": None,
        "archetype_node_id": None,
        "quantity": None,
        "time_from": None,
        "time_to": None,
    },
    TierQuery: {"vector": None, "text": None, "filters": (), "include_past": False},
    Hit: {},
    EdgeHit: {},
}


def edge_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "src_record_id": "a" * 64,
        "dst_record_id": "b" * 64,
        "edge_type": "shared_code",
        "source": "shared_codes",
        "evidence": {"code": "local:x1"},
        "weight": 1.0,
    }
    return base | changes


def predicate_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "Result",
        "operator": ">",
        "magnitude": 7.0,
        "units": "mmol/L",
    }
    return base | changes


def hit_kwargs(**changes: Any) -> dict[str, Any]:
    record = make_record(1, codes=[coded("x1")], quantities=[quantity(7.5)])
    base: dict[str, Any] = {
        "record_id": record.record_id,
        "tier": 1,
        "band": None,
        "text": "Entry 1",
        "codes": record.codes,
        "quantities": record.quantities,
        "entry_time": record.entry_time,
        "rules_fired": ("T-TEST",),
        "as_of": AS_OF,
        "provenance": record.provenance,
        "distance": 0.25,
        "rank": None,
    }
    return base | changes


@pytest.mark.parametrize("model", EXPECTED_FIELDS, ids=lambda m: m.__name__)
def test_field_names_and_types_are_pinned(model: type[BaseModel]) -> None:
    assert {n: f.annotation for n, f in model.model_fields.items()} == EXPECTED_FIELDS[model]


@pytest.mark.parametrize("model", EXPECTED_FIELDS, ids=lambda m: m.__name__)
def test_defaults_are_pinned(model: type[BaseModel]) -> None:
    defaults = {n: f.default for n, f in model.model_fields.items() if not f.is_required()}
    assert defaults == EXPECTED_DEFAULTS[model]


@pytest.mark.parametrize("model", EXPECTED_FIELDS, ids=lambda m: m.__name__)
def test_models_are_frozen_and_forbid_unknown_fields(model: type[BaseModel]) -> None:
    assert model.model_config.get("frozen") is True
    assert model.model_config.get("extra") == "forbid"


def test_tier_and_edge_type_values_are_pinned() -> None:
    assert get_args(Tier) == (0, 1, 2)
    assert get_args(EdgeType) == get_args(EdgeTypeType)
    assert get_args(QuantityOperator) == ("<", "<=", "=", ">=", ">", "between")


# --- Edge ------------------------------------------------------------------------


def test_an_edge_names_its_source_and_carries_evidence() -> None:
    edge = Edge(**edge_kwargs())
    assert edge.source == "shared_codes"
    assert dict(edge.evidence) == {"code": "local:x1"}
    assert hash(edge) == hash(Edge(**edge_kwargs()))


@pytest.mark.parametrize(
    "changes",
    [
        {"evidence": {}},
        {"source": ""},
        {"src_record_id": ""},
        {"dst_record_id": ""},
        {"edge_type": "made_up"},
        {"weight": math.nan},
        {"weight": math.inf},
        {"weight": "1"},
    ],
    ids=lambda c: next(iter(c)),
)
def test_edge_rejects(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Edge(**edge_kwargs(**changes))


def test_edge_evidence_is_read_only() -> None:
    evidence = {"code": "local:x1"}
    edge = Edge(**edge_kwargs(evidence=evidence))
    evidence["code"] = "changed"
    assert edge.evidence["code"] == "local:x1"
    with pytest.raises(TypeError):
        edge.evidence["code"] = "changed"  # type: ignore[index]


# --- Hit: provenance is never optional (invariant I2) ---------------------------------


@pytest.mark.parametrize("change", [{"provenance": None}, "missing"])
def test_a_hit_cannot_exist_without_provenance(change: Any) -> None:
    kwargs = hit_kwargs()
    if change == "missing":
        del kwargs["provenance"]
    else:
        kwargs |= change
    with pytest.raises(ValidationError) as excinfo:
        Hit(**kwargs)
    assert [e["loc"] for e in excinfo.value.errors()] == [("provenance",)]


def test_a_hit_carries_uid_and_path() -> None:
    hit = Hit(**hit_kwargs())
    assert hit.provenance.composition_uid.count("::") == 2
    assert hit.provenance.entry_path


@pytest.mark.parametrize(
    "changes",
    [
        {"tier": 0, "band": None},
        {"tier": 1, "band": "current"},
        {"tier": 2, "band": "past"},
        {"tier": 3},
        {"record_id": ""},
        {"as_of": datetime(2026, 12, 1)},
        {"entry_time": datetime(2026, 12, 1)},
        {"distance": math.nan},
    ],
    ids=str,
)
def test_hit_rejects(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Hit(**hit_kwargs(**changes))


def test_a_tier0_hit_has_a_band() -> None:
    assert Hit(**hit_kwargs(tier=0, band="past")).band == "past"


# --- TierQuery ---------------------------------------------------------------------------


def test_a_query_is_semantic_lexical_or_filter_only() -> None:
    semantic = TierQuery(ehr_id=EHR_A, vector=tuple(unit_vector(0)), k=5)
    lexical = TierQuery(ehr_id=EHR_A, text="metformin", k=5)
    filter_only = TierQuery(ehr_id=EHR_A, k=5)
    assert (semantic.text, lexical.vector, filter_only.vector, filter_only.text) == (None,) * 4
    with pytest.raises(ValidationError, match="vector or text"):
        TierQuery(ehr_id=EHR_A, vector=tuple(unit_vector(0)), text="metformin", k=5)


@pytest.mark.parametrize(
    "changes",
    [
        {"k": 0},
        {"k": -1},
        {"vector": ()},
        {"vector": (math.nan, 1.0)},
        {"vector": (0.0, 0.0)},
        {"text": "  "},
        # ADR-0013: the past band is never a semantic entry point.
        {"vector": (1.0, 0.0), "include_past": True},
    ],
    ids=str,
)
def test_tier_query_rejects(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TierQuery(**({"ehr_id": EHR_A, "k": 5} | changes))


def test_the_past_band_is_reached_by_text_or_filters() -> None:
    assert TierQuery(ehr_id=EHR_A, k=5, include_past=True).include_past
    assert TierQuery(ehr_id=EHR_A, k=5, text="fracture", include_past=True).include_past


# --- QuantityPredicate and StructuredFilter: shape ------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"name": None},  # neither name nor code
        {"name": ""},
        {"operator": "!="},
        {"operator": "between"},  # no upper bound
        {"operator": "between", "magnitude_to": 6.0},  # upper below lower
        {"operator": ">", "magnitude_to": 9.0},  # upper bound without between
        {"magnitude": "7"},
        {"magnitude": True},
        {"magnitude": math.nan},
        {"magnitude": math.inf},
    ],
    ids=str,
)
def test_quantity_predicate_rejects(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        QuantityPredicate(**predicate_kwargs(**changes))


def test_quantity_predicate_may_name_the_analyte_by_code_alone() -> None:
    by_code = QuantityPredicate(**predicate_kwargs(name=None, code=coded("q1")))
    assert by_code.name is None


@pytest.mark.parametrize("field", ["time_from", "time_to"])
def test_filter_rejects_naive_datetimes(field: str) -> None:
    with pytest.raises(ValidationError):
        StructuredFilter(**{field: datetime(2026, 12, 1)})


def test_filter_rejects_an_empty_time_range() -> None:
    with pytest.raises(ValidationError):
        StructuredFilter(time_from=ENTRY_TIME, time_to=ENTRY_TIME)


# --- The reference meaning of a filter (invariant I3) ---------------------------------------

OPERATORS: dict[str, Callable[[float, float], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    "=": operator.eq,
    ">=": operator.ge,
    ">": operator.gt,
}


def test_ten_is_greater_than_nine() -> None:
    above_nine = QuantityPredicate(**predicate_kwargs(operator=">", magnitude=9.0))
    assert above_nine.matches(quantity(10.0))
    assert above_nine.matches(quantity(100.0))
    assert not above_nine.matches(quantity(9.0))
    # The string "10" sorts before the string "9"; a text comparison would get this wrong.
    assert "10" < "9"


def test_at_least_includes_the_bound() -> None:
    at_least = QuantityPredicate(**predicate_kwargs(operator=">=", magnitude=7.0))
    assert at_least.matches(quantity(7.0))
    assert not at_least.matches(quantity(6.999))


def test_between_includes_both_bounds() -> None:
    between = QuantityPredicate(
        **predicate_kwargs(operator="between", magnitude=4.0, magnitude_to=6.0)
    )
    assert [between.matches(quantity(m)) for m in (3.9, 4.0, 5.0, 6.0, 6.1)] == [
        False,
        True,
        True,
        True,
        False,
    ]


def test_other_units_never_match() -> None:
    above_seven = QuantityPredicate(**predicate_kwargs())
    assert above_seven.matches(quantity(8.0, "mmol/L"))
    assert not above_seven.matches(quantity(144.0, "mg/dL"))
    assert not above_seven.matches(quantity(8.0, "MMOL/L"))


def test_name_and_code_must_both_match_when_both_are_given() -> None:
    analyte = coded("q1")
    predicate = QuantityPredicate(**predicate_kwargs(code=analyte))
    assert predicate.matches(quantity(8.0, code=analyte))
    # Only terminology and code identify a code.
    elsewhere = Coded(terminology="local", code="q1", display=None, path="/other")
    assert predicate.matches(quantity(8.0, code=elsewhere))
    assert not predicate.matches(quantity(8.0, code=coded("q2")))
    assert not predicate.matches(quantity(8.0, code=None))
    assert not predicate.matches(quantity(8.0, code=analyte, name="Other"))


FINITE = st.floats(allow_nan=False, allow_infinity=False, width=64)
UNITS = st.sampled_from(["mmol/L", "mg/dL", "mm[Hg]", ""])


@pytest.mark.property
@given(op=st.sampled_from(sorted(OPERATORS)), bound=FINITE, value=FINITE, units=UNITS, other=UNITS)
def test_predicate_agrees_with_float_comparison(
    op: str, bound: float, value: float, units: str, other: str
) -> None:
    predicate = QuantityPredicate(name="Result", operator=op, magnitude=bound, units=units)  # type: ignore[arg-type]
    expected = units == other and OPERATORS[op](value, bound)
    assert predicate.matches(quantity(value, other)) is expected


@pytest.mark.property
@given(low=FINITE, high=FINITE, value=FINITE)
def test_between_agrees_with_float_comparison(low: float, high: float, value: float) -> None:
    low, high = min(low, high), max(low, high)
    predicate = QuantityPredicate(
        name="Result", operator="between", magnitude=low, magnitude_to=high, units="mmol/L"
    )
    assert predicate.matches(quantity(value)) is (low <= value <= high)


def test_an_empty_filter_matches_everything() -> None:
    assert StructuredFilter().matches(make_record(1))


def test_code_filter_looks_at_codes_and_at_quantity_codes() -> None:
    wanted = StructuredFilter(code=Coded(terminology="local", code="x1", display=None, path="/p"))
    assert wanted.matches(make_record(1, codes=[coded("x1")]))
    assert wanted.matches(make_record(1, quantities=[quantity(1.0, code=coded("x1"))]))
    assert not wanted.matches(make_record(1, codes=[coded("x2")]))
    assert not wanted.matches(make_record(1, codes=[coded("x1", terminology="LOINC")]))


def test_archetype_filter_is_exact() -> None:
    record = make_record(1)
    archetype = record.provenance.archetype_node_id
    assert StructuredFilter(archetype_node_id=archetype).matches(record)
    assert not StructuredFilter(archetype_node_id=archetype[:-1]).matches(record)


def test_time_range_is_half_open_and_needs_an_entry_time() -> None:
    day = timedelta(days=1)
    record = make_record(1, entry_time=ENTRY_TIME)
    assert StructuredFilter(time_from=ENTRY_TIME).matches(record)
    assert not StructuredFilter(time_to=ENTRY_TIME).matches(record)
    assert StructuredFilter(time_from=ENTRY_TIME - day, time_to=ENTRY_TIME + day).matches(record)
    assert not StructuredFilter(time_from=ENTRY_TIME + day).matches(record)
    # Another offset, the same instant.
    elsewhere = ENTRY_TIME.astimezone(timezone(timedelta(hours=2)))
    assert StructuredFilter(time_from=elsewhere).matches(record)
    undated = make_record(1, entry_time=None)
    assert not StructuredFilter(time_from=ENTRY_TIME - day).matches(undated)
    assert not StructuredFilter(time_to=ENTRY_TIME + day).matches(undated)


def test_the_parts_of_a_filter_combine_with_and() -> None:
    record = make_record(1, codes=[coded("x1")], quantities=[quantity(8.0)])
    code = Coded(terminology="local", code="x1", display=None, path="/p")
    above = QuantityPredicate(**predicate_kwargs())
    below = QuantityPredicate(**predicate_kwargs(operator="<"))
    assert StructuredFilter(code=code, quantity=above).matches(record)
    assert not StructuredFilter(code=code, quantity=below).matches(record)


# --- JSON round trips ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "instance",
    [
        Edge(**edge_kwargs()),
        QuantityPredicate(**predicate_kwargs(operator="between", magnitude_to=9.5)),
        StructuredFilter(
            code=coded("x1"),
            archetype_node_id="openEHR-EHR-EVALUATION.problem_diagnosis.v1",
            quantity=QuantityPredicate(**predicate_kwargs()),
            time_from=ENTRY_TIME,
            time_to=ENTRY_TIME + timedelta(days=1),
        ),
        TierQuery(ehr_id=EHR_A, vector=(0.5, 0.5), filters=(StructuredFilter(),), k=3),
        Hit(**hit_kwargs()),
        EdgeHit(edge=Edge(**edge_kwargs()), hit=Hit(**hit_kwargs())),
    ],
    ids=lambda i: type(i).__name__,
)
def test_models_round_trip_through_json(instance: BaseModel) -> None:
    payload = instance.model_dump_json()
    restored = type(instance).model_validate_json(payload)
    assert restored == instance
    assert restored.model_dump_json() == payload


def test_numbers_stay_numbers_in_json() -> None:
    dumped = Hit(**hit_kwargs()).model_dump(mode="json")
    assert type(dumped["quantities"][0]["magnitude"]) is float
    assert type(dumped["distance"]) is float
    predicate = QuantityPredicate(**predicate_kwargs()).model_dump(mode="json")
    assert type(predicate["magnitude"]) is float


# --- The conformance suite against the in-memory reference ---------------------------------


class TestMemoryIndexStore(IndexStoreSuite):
    """Checks the suite itself: the reference store passes every test in it."""

    @pytest.fixture
    def stores(self) -> StorePair:
        full = MemoryIndexStore(DIM)
        return StorePair(full=full, restricted=full.without_tier2())
