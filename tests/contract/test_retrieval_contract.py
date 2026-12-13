"""Contract tests for retrieval (issue 32, SPEC section 7, ADR-0021).

Criterion 1: the models of SPEC section 7 (``TimeWeighting``,
``RetrievalRequest``, ``ContextItem``, ``LayeredContext``, the ``Retriever``
Protocol) and the two the spec names without defining (``Scope``,
``IndexVersion``) are pinned. The filter, edge, provenance and tier types
are the ones of the other contracts, not copies.

Criterion 2: ``ContextItem.provenance`` is mandatory; neither an item nor a
result can be built without it.

Criterion 3: ``LayeredContext`` names withheld tiers explicitly, apart from
tiers that were not requested and tiers that were searched and gave nothing.

Beyond the criteria: two fakes, one tiered and one flat, pass the
conformance suite of ``support.retriever_suite``, and retrievers that break
one rule each are caught by the check meant for it.
"""

from __future__ import annotations

import inspect
import json
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Literal, get_args, get_type_hints
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from ehr_strata import contracts
from ehr_strata.contracts import (
    CanonicalRecord,
    Coded,
    ContextItem,
    Edge,
    EhrAccessError,
    IndexVersion,
    LayeredContext,
    Provenance,
    Quantity,
    QuantityPredicate,
    RetrievalRequest,
    Retriever,
    Scope,
    StructuredFilter,
    Tier,
    TierPlan,
    TimeWeighting,
    plan_tiers,
)
from ehr_strata.contracts import index as index_contract
from ehr_strata.contracts import records as records_contract
from ehr_strata.contracts import retrieval as retrieval_contract
from ehr_strata.contracts import tiers as tiers_contract
from support.fake_retriever import (
    FakeFlatRetriever,
    FakeTieredRetriever,
    standard_corpus,
    standard_filtered_request,
    standard_request,
)
from support.index_examples import AS_OF, EHR_A, EHR_B, make_record
from support.retriever_suite import (
    RetrievalCorpus,
    RetrieverCase,
    RetrieverSuite,
    check_deterministic,
    check_each_tier_is_bounded,
    check_ehr_outside_the_scope_is_refused,
    check_entry_items_answer_the_request,
    check_example_reaches_every_tier,
    check_is_a_retriever,
    check_items_are_true_to_the_data,
    check_other_modes_are_refused,
    check_result_answers_the_request,
    check_tier_statuses,
    check_withheld_tier2_reveals_nothing,
)

pytestmark = pytest.mark.contract

TierType = Literal[0, 1, 2]
BandType = Literal["current", "past"]
ModeType = Literal["tiered", "flat_aql", "flat_vector"]
AblationType = Literal["no_links", "no_time", "no_tier2"]

# --- Criterion 1: the models of SPEC section 7 are pinned ------------------------

EXPECTED_FIELDS: dict[type[BaseModel], dict[str, Any]] = {
    TimeWeighting: {"recency": float, "primacy": float, "half_life_days": float},
    Scope: {"tiers": frozenset[TierType], "ehr_ids": frozenset[UUID]},
    RetrievalRequest: {
        "ehr_id": UUID,
        "question": str,
        "mode": ModeType,
        "filters": tuple[StructuredFilter, ...],
        "time": TimeWeighting,
        "max_tier": TierType,
        "k_per_tier": int,
        "as_of": datetime | None,
        "ablations": frozenset[AblationType],
    },
    ContextItem: {
        "record_id": str,
        "tiers": frozenset[TierType],
        "band": BandType | None,
        "text": str,
        "codes": tuple[Coded, ...],
        "quantities": tuple[Quantity, ...],
        "entry_time": datetime | None,
        "score": float,
        "reached_by": tuple[Edge, ...],
        "rules_fired": tuple[str, ...],
        "provenance": Provenance,
    },
    IndexVersion: {
        "rules_version": str,
        "as_of": datetime,
        "embedding_model_id": str | None,
        "ingestion_watermark": datetime | None,
    },
    LayeredContext: {
        "ehr_id": UUID,
        "mode": ModeType,
        "as_of": datetime,
        "tier0": tuple[ContextItem, ...],
        "tier1": tuple[ContextItem, ...],
        "tier2": tuple[ContextItem, ...],
        "searched_tiers": tuple[TierType, ...],
        "withheld_tiers": tuple[TierType, ...],
        "not_requested_tiers": tuple[TierType, ...],
        "index_version": IndexVersion,
    },
}

EXPECTED_DEFAULTS: dict[type[BaseModel], dict[str, Any]] = {
    TimeWeighting: {"recency": 1.0, "primacy": 0.0, "half_life_days": 30.0},
    RetrievalRequest: {
        "mode": "tiered",
        "filters": (),
        "time": TimeWeighting(),
        "max_tier": 2,
        "k_per_tier": 10,
        "as_of": None,
        "ablations": frozenset(),
    },
}


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_model_fields_are_pinned(model: type[BaseModel]) -> None:
    assert {n: f.annotation for n, f in model.model_fields.items()} == EXPECTED_FIELDS[model]


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_models_are_frozen_and_closed(model: type[BaseModel]) -> None:
    assert model.model_config.get("frozen") is True
    assert model.model_config.get("extra") == "forbid"


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_defaults_are_pinned(model: type[BaseModel]) -> None:
    defaults = EXPECTED_DEFAULTS.get(model, {})
    for name, info in model.model_fields.items():
        if name in defaults:
            assert not info.is_required(), f"{model.__name__}.{name} has no default"
            assert info.get_default(call_default_factory=True) == defaults[name]
        else:
            assert info.is_required(), f"{model.__name__}.{name} must be required"


def test_the_literal_types_are_pinned() -> None:
    assert get_args(retrieval_contract.RetrievalMode) == get_args(ModeType)
    assert get_args(retrieval_contract.Ablation) == get_args(AblationType)
    assert get_args(retrieval_contract.TierStatus) == ("searched", "withheld", "not_requested")
    assert retrieval_contract.TIERS == (0, 1, 2)
    assert frozenset({"no_links", "no_time"}) == retrieval_contract.ABLATIONS_OF_THE_TIERED_MODE
    assert retrieval_contract.K_PER_TIER_MAX == 100


def test_the_other_contracts_types_are_reused_not_copied() -> None:
    # One filter model, one edge model, one provenance, one tier type (issue 32 note).
    assert retrieval_contract.StructuredFilter is index_contract.StructuredFilter
    assert retrieval_contract.QuantityPredicate is index_contract.QuantityPredicate
    assert retrieval_contract.Edge is index_contract.Edge
    assert retrieval_contract.EdgeType is index_contract.EdgeType
    assert retrieval_contract.Provenance is records_contract.Provenance
    assert retrieval_contract.Coded is records_contract.Coded
    assert retrieval_contract.Quantity is records_contract.Quantity
    assert retrieval_contract.Tier is tiers_contract.Tier
    assert retrieval_contract.Band is tiers_contract.Band
    assert inspect.getmodule(QuantityPredicate) is index_contract
    defined_here = {
        name
        for name, value in vars(retrieval_contract).items()
        if isinstance(value, type) and inspect.getmodule(value) is retrieval_contract
    }
    assert defined_here == {
        "ContextItem",
        "EhrAccessError",
        "IndexVersion",
        "LayeredContext",
        "RetrievalRequest",
        "Retriever",
        "Scope",
        "TierPlan",
        "TimeWeighting",
    }


def test_no_numeric_comparison_outside_the_structured_filter() -> None:
    # Project rule 5: numbers are compared through QuantityPredicate only; the
    # request has no free-text field besides the question.
    text_fields = {
        name
        for name, info in RetrievalRequest.model_fields.items()
        if info.annotation in (str, str | None)
    }
    assert text_fields == {"question"}
    assert RetrievalRequest.model_fields["filters"].annotation == tuple[StructuredFilter, ...]


def test_no_field_states_a_diagnosis_a_recommendation_or_a_risk() -> None:
    # Project rule 4: retrieval support only. The pin above fixes the fields;
    # this names the words that must never become one.
    forbidden = ("diagnos", "recommend", "risk", "cause", "probab", "suggest", "advice")
    for model in EXPECTED_FIELDS:
        for name in model.model_fields:
            assert not any(word in name for word in forbidden), f"{model.__name__}.{name}"


def test_the_retrieval_names_are_exported_from_the_contracts_package() -> None:
    for name in (
        "Ablation",
        "ContextItem",
        "EhrAccessError",
        "IndexVersion",
        "LayeredContext",
        "RetrievalMode",
        "RetrievalRequest",
        "Retriever",
        "Scope",
        "TierPlan",
        "TierStatus",
        "TimeWeighting",
        "plan_tiers",
    ):
        assert name in contracts.__all__, name
        assert getattr(contracts, name) is getattr(retrieval_contract, name)


def test_retriever_has_exactly_a_mode_and_retrieve() -> None:
    assert get_type_hints(Retriever) == {"mode": ModeType}
    methods = {n for n, v in vars(Retriever).items() if not n.startswith("_") and callable(v)}
    assert methods == {"retrieve"}


def test_retrieve_signature_is_pinned() -> None:
    retrieve = Retriever.retrieve
    assert inspect.iscoroutinefunction(retrieve), "retrieve is async, like the index store"
    parameters = list(inspect.signature(retrieve).parameters.values())
    assert [p.name for p in parameters] == ["self", "req", "scope"]
    for parameter in parameters[1:]:
        assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
        assert parameter.default is inspect.Parameter.empty
    assert get_type_hints(retrieve) == {
        "req": RetrievalRequest,
        "scope": Scope,
        "return": LayeredContext,
    }


def test_retriever_can_be_checked_at_runtime() -> None:
    assert isinstance(FakeTieredRetriever(standard_corpus()), Retriever)
    assert not isinstance(object(), Retriever)


def test_ehr_access_error_is_a_permission_error() -> None:
    assert issubclass(EhrAccessError, PermissionError)


# --- the request -----------------------------------------------------------------


def request(**changes: Any) -> RetrievalRequest:
    return RetrievalRequest(**({"ehr_id": EHR_A, "question": "chest pain"} | changes))


def test_a_minimal_request_takes_the_spec_defaults() -> None:
    req = request()
    assert req.mode == "tiered"
    assert req.time == TimeWeighting(recency=1.0, primacy=0.0, half_life_days=30.0)
    assert (req.max_tier, req.k_per_tier, req.as_of, req.ablations) == (2, 10, None, frozenset())


@pytest.mark.parametrize(
    "changes",
    [
        {"question": ""},
        {"question": "  \n"},
        {"max_tier": True},
        {"max_tier": 1.0},
        {"max_tier": 3},
        {"k_per_tier": 0},
        {"k_per_tier": 101},
        {"k_per_tier": True},
        {"k_per_tier": 10.0},
        {"mode": "hybrid"},
        {"as_of": datetime(2026, 12, 1)},
        {"ablations": {"no_rerank"}},
        {"mode": "flat_vector", "ablations": {"no_links"}},
        {"mode": "flat_aql", "ablations": {"no_time"}},
        {"scope": {"tiers": [0, 1, 2]}},
        {
            "filters": (
                {"quantity": {"name": "A", "operator": ">", "magnitude": "7", "units": "%"}},
            )
        },
    ],
    ids=[
        "empty question",
        "blank question",
        "bool max_tier",
        "float max_tier",
        "max_tier 3",
        "k 0",
        "k above the bound",
        "bool k",
        "float k",
        "unknown mode",
        "naive as_of",
        "unknown ablation",
        "no_links in a flat mode",
        "no_time in a flat mode",
        "scope in the request",
        "magnitude as text",
    ],
)
def test_a_malformed_request_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        request(**changes)


@pytest.mark.parametrize("mode", ["tiered", "flat_aql", "flat_vector"])
def test_no_tier2_is_an_ablation_of_every_mode(mode: str) -> None:
    assert request(mode=mode, ablations={"no_tier2"}).ablations == {"no_tier2"}


@pytest.mark.parametrize(
    "changes",
    [
        {"recency": -0.1},
        {"primacy": -1.0},
        {"half_life_days": 0.0},
        {"recency": float("inf")},
        {"primacy": float("nan")},
        {"recency": "1"},
        {"primacy": True},
    ],
    ids=["negative recency", "negative primacy", "zero half-life", "inf", "nan", "text", "bool"],
)
def test_a_malformed_time_weighting_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TimeWeighting(**changes)


def test_both_time_weights_may_be_zero() -> None:
    # Issue 34: with both zero the time term is constant.
    assert TimeWeighting(recency=0.0, primacy=0.0).recency == 0.0


def test_the_request_round_trips_through_json() -> None:
    req = standard_filtered_request().model_copy(update={"ablations": frozenset({"no_tier2"})})
    req = RetrievalRequest.model_validate(req.model_dump())
    assert RetrievalRequest.model_validate_json(req.model_dump_json()) == req


@pytest.mark.parametrize(
    "changes",
    [
        {"tiers": [True]},
        {"tiers": [1.0]},
        {"tiers": [3]},
        {"tiers": "012"},
        {"ehr_ids": ["not-a-uuid"]},
    ],
    ids=["bool tier", "float tier", "tier 3", "tiers as text", "bad uuid"],
)
def test_a_malformed_scope_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Scope(**({"tiers": [0], "ehr_ids": [EHR_A]} | changes))


def test_the_scope_serialises_in_a_fixed_order() -> None:
    scope = Scope(tiers=frozenset({2, 0, 1}), ehr_ids=frozenset({EHR_B, EHR_A}))
    assert json.loads(scope.model_dump_json()) == {
        "tiers": [0, 1, 2],
        "ehr_ids": [str(EHR_A), str(EHR_B)],
    }


# --- plan_tiers: one rule for every mode ------------------------------------------


@pytest.mark.parametrize(
    ("tiers", "changes", "plan"),
    [
        ({0, 1, 2}, {}, ((0, 1, 2), (), ())),
        ({0, 1}, {}, ((0, 1), (2,), ())),
        ({0, 1, 2}, {"max_tier": 1}, ((0, 1), (), (2,))),
        ({0, 1, 2}, {"ablations": {"no_tier2"}}, ((0, 1), (), (2,))),
        ({0, 1}, {"max_tier": 1}, ((0, 1), (2,), ())),
        ({0, 1}, {"ablations": {"no_tier2"}}, ((0, 1), (2,), ())),
        ({0, 1, 2}, {"max_tier": 0}, ((0,), (), (1, 2))),
        ({0}, {"max_tier": 0}, ((0,), (1, 2), ())),
        ({1, 2}, {}, ((1, 2), (0,), ())),
        (set(), {}, ((), (0, 1, 2), ())),
    ],
)
def test_plan_tiers_withholds_what_the_scope_does_not_allow_first(
    tiers: set[Tier], changes: dict[str, Any], plan: tuple[tuple[Tier, ...], ...]
) -> None:
    # Withheld wins over not requested: without the scope, a tier is withheld
    # whatever the request says, so its status says nothing about the request.
    scope = Scope(tiers=frozenset(tiers), ehr_ids=frozenset({EHR_A}))
    assert plan_tiers(request(**changes), scope) == TierPlan(*plan)


def test_plan_tiers_refuses_an_ehr_outside_the_scope() -> None:
    scope = Scope(tiers=frozenset({0, 1, 2}), ehr_ids=frozenset({EHR_B}))
    with pytest.raises(EhrAccessError):
        plan_tiers(request(), scope)


# --- Criterion 2: provenance is mandatory -------------------------------------------

RECORD = make_record(1)


def item_kwargs(record: CanonicalRecord = RECORD, **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "record_id": record.record_id,
        "tiers": frozenset({0}),
        "band": "current",
        "text": "chest pain",
        "codes": record.codes,
        "quantities": record.quantities,
        "entry_time": record.entry_time,
        "score": 1.0,
        "reached_by": (),
        "rules_fired": ("T-TEST",),
        "provenance": record.provenance,
    }
    return base | changes


def version(**changes: Any) -> IndexVersion:
    base: dict[str, Any] = {
        "rules_version": "test-0",
        "as_of": AS_OF,
        "embedding_model_id": "fake-model",
        "ingestion_watermark": AS_OF,
    }
    return IndexVersion(**(base | changes))


def context_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ehr_id": EHR_A,
        "mode": "tiered",
        "as_of": AS_OF,
        "tier0": (ContextItem(**item_kwargs()),),
        "tier1": (),
        "tier2": (),
        "searched_tiers": (0, 1, 2),
        "withheld_tiers": (),
        "not_requested_tiers": (),
        "index_version": version(),
    }
    return base | changes


def test_an_item_carries_the_composition_uid_and_entry_path() -> None:
    item = ContextItem(**item_kwargs())
    assert item.provenance.composition_uid == RECORD.provenance.composition_uid
    assert item.provenance.entry_path == RECORD.provenance.entry_path


def test_an_item_without_provenance_cannot_be_constructed() -> None:
    kwargs = item_kwargs()
    del kwargs["provenance"]
    with pytest.raises(ValidationError, match="provenance"):
        ContextItem(**kwargs)
    with pytest.raises(ValidationError, match="provenance"):
        ContextItem(**item_kwargs(provenance=None))


@pytest.mark.parametrize("missing", ["composition_uid", "entry_path"])
def test_an_item_with_incomplete_provenance_cannot_be_constructed(missing: str) -> None:
    provenance = RECORD.provenance.model_dump()
    del provenance[missing]
    with pytest.raises(ValidationError, match=missing):
        ContextItem(**item_kwargs(provenance=provenance))


def test_a_result_with_an_item_without_provenance_cannot_be_constructed() -> None:
    raw = ContextItem(**item_kwargs()).model_dump()
    del raw["provenance"]
    with pytest.raises(ValidationError, match="provenance"):
        LayeredContext(**context_kwargs(tier0=(raw,)))
    with pytest.raises(ValidationError, match="provenance"):
        LayeredContext.model_validate_json(
            LayeredContext(**context_kwargs()).model_dump_json().replace('"provenance"', '"x"')
        )


def test_an_item_reached_through_an_edge_shows_the_edge_and_its_evidence() -> None:
    entry = ContextItem(**item_kwargs())
    target = make_record(2)
    edge = Edge(
        src_record_id=RECORD.record_id,
        dst_record_id=target.record_id,
        edge_type="shared_code",
        source="fake_shared_code",
        evidence={"code": "local:x1"},
        weight=1.0,
    )
    reached = ContextItem(
        **item_kwargs(target, tiers=frozenset({1}), band=None, reached_by=(edge,), score=0.5)
    )
    ctx = LayeredContext(**context_kwargs(tier0=(entry,), tier1=(reached,)))
    assert ctx.tier1[0].reached_by[0].evidence == {"code": "local:x1"}
    assert not ctx.tier1[0].is_entry
    assert ctx.tier0[0].is_entry


def edge_to(dst: CanonicalRecord, src: CanonicalRecord = RECORD, **changes: Any) -> Edge:
    base: dict[str, Any] = {
        "src_record_id": src.record_id,
        "dst_record_id": dst.record_id,
        "edge_type": "shared_code",
        "source": "fake_shared_code",
        "evidence": {"code": "local:x1"},
        "weight": 1.0,
    }
    return Edge(**(base | changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"tiers": frozenset()},
        {"tiers": frozenset({0, 2}), "band": "current"},
        {"tiers": frozenset({1}), "band": "current"},
        {"tiers": frozenset({0}), "band": None},
        {"tiers": [True]},
        {"score": float("nan")},
        {"score": float("inf")},
        {"score": "1"},
        {"record_id": ""},
        {"entry_time": datetime(2026, 1, 1)},
        {"reached_by": (edge_to(make_record(2)),)},
        {"reached_by": (edge_to(RECORD),)},
        {"reached_by": (edge_to(RECORD, make_record(3)),) * 2},
        {"distance": 0.1},
    ],
    ids=[
        "no tier",
        "tier 2 with another",
        "band outside tier 0",
        "tier 0 without band",
        "bool tier",
        "nan score",
        "inf score",
        "text score",
        "empty record id",
        "naive entry time",
        "edge to another record",
        "edge to itself",
        "same edge twice",
        "unknown field",
    ],
)
def test_a_malformed_item_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ContextItem(**item_kwargs(**changes))


@pytest.mark.parametrize("missing", list(ContextItem.model_fields))
def test_every_item_field_is_required(missing: str) -> None:
    kwargs = item_kwargs()
    del kwargs[missing]
    with pytest.raises(ValidationError):
        ContextItem(**kwargs)


# --- Criterion 3: withheld tiers are named explicitly --------------------------------


def test_a_result_names_its_withheld_tiers() -> None:
    ctx = LayeredContext(**context_kwargs(searched_tiers=(0, 1), withheld_tiers=(2,)))
    assert ctx.withheld_tiers == (2,)
    assert ctx.status(2) == "withheld"
    assert ctx.status(0) == "searched"
    assert json.loads(ctx.model_dump_json())["withheld_tiers"] == [2]


def test_withheld_not_requested_and_nothing_found_are_told_apart() -> None:
    ctx = LayeredContext(
        **context_kwargs(searched_tiers=(0,), withheld_tiers=(2,), not_requested_tiers=(1,))
    )
    assert [ctx.status(t) for t in (0, 1, 2)] == ["searched", "not_requested", "withheld"]
    found_nothing = LayeredContext(**context_kwargs(tier0=()))
    assert found_nothing.status(0) == "searched"
    assert found_nothing.tier0 == ()


@pytest.mark.parametrize(
    "statuses",
    [
        {"searched_tiers": (0, 1), "withheld_tiers": (), "not_requested_tiers": ()},
        {"searched_tiers": (0, 1, 2), "withheld_tiers": (2,), "not_requested_tiers": ()},
        {"searched_tiers": (0, 1), "withheld_tiers": (2, 2), "not_requested_tiers": ()},
        {"searched_tiers": (1, 0), "withheld_tiers": (2,), "not_requested_tiers": ()},
        {"searched_tiers": (0, 1, 2, 3), "withheld_tiers": (), "not_requested_tiers": ()},
        {"searched_tiers": (0, 1), "withheld_tiers": (True,), "not_requested_tiers": ()},
    ],
    ids=["tier 2 unnamed", "tier 2 twice", "repeat", "unordered", "tier 3", "bool"],
)
def test_a_result_must_name_every_tier_exactly_once(statuses: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        LayeredContext(**context_kwargs(**statuses))


def test_a_result_requires_the_withheld_tiers() -> None:
    kwargs = context_kwargs()
    del kwargs["withheld_tiers"]
    with pytest.raises(ValidationError, match="withheld_tiers"):
        LayeredContext(**kwargs)


def tier2_item(record: CanonicalRecord | None = None, **changes: Any) -> ContextItem:
    record = record or make_record(7)
    return ContextItem(**item_kwargs(record, tiers=frozenset({2}), band=None, **changes))


def test_a_withheld_tier_holds_no_item() -> None:
    with pytest.raises(ValidationError, match="not searched"):
        LayeredContext(
            **context_kwargs(searched_tiers=(0, 1), withheld_tiers=(2,), tier2=(tier2_item(),))
        )


def test_no_item_names_a_withheld_tier() -> None:
    both = ContextItem(**item_kwargs(tiers=frozenset({0, 1})))
    with pytest.raises(ValidationError, match="withheld"):
        LayeredContext(**context_kwargs(tier0=(both,), searched_tiers=(0, 2), withheld_tiers=(1,)))


def test_a_tier_that_was_not_requested_holds_no_item() -> None:
    with pytest.raises(ValidationError, match="not searched"):
        LayeredContext(
            **context_kwargs(searched_tiers=(0, 1), not_requested_tiers=(2,), tier2=(tier2_item(),))
        )


# --- the other rules of a result --------------------------------------------------


def test_an_item_is_listed_under_one_of_its_tiers() -> None:
    with pytest.raises(ValidationError, match="is not in tier 1"):
        LayeredContext(**context_kwargs(tier0=(), tier1=(ContextItem(**item_kwargs()),)))


def test_an_item_appears_once() -> None:
    both = ContextItem(**item_kwargs(tiers=frozenset({0, 1})))
    with pytest.raises(ValidationError, match="more than once"):
        LayeredContext(**context_kwargs(tier0=(both,), tier1=(both,)))


def test_items_are_in_ranking_order() -> None:
    first = ContextItem(**item_kwargs(score=2.0))
    second = ContextItem(**item_kwargs(make_record(2), score=1.0))
    LayeredContext(**context_kwargs(tier0=(first, second)))
    with pytest.raises(ValidationError, match="ordered"):
        LayeredContext(**context_kwargs(tier0=(second, first)))
    a, b = sorted([make_record(1), make_record(2)], key=lambda r: r.record_id)
    tied = (ContextItem(**item_kwargs(b)), ContextItem(**item_kwargs(a)))
    with pytest.raises(ValidationError, match="ordered"):
        LayeredContext(**context_kwargs(tier0=tied))


def test_ranked_merges_the_tiers_by_score() -> None:
    entry = ContextItem(**item_kwargs(score=1.0))
    target = make_record(2)
    reached = ContextItem(
        **item_kwargs(
            target, tiers=frozenset({1}), band=None, score=3.0, reached_by=(edge_to(target),)
        )
    )
    ctx = LayeredContext(**context_kwargs(tier0=(entry,), tier1=(reached,)))
    assert [i.record_id for i in ctx.ranked()] == [target.record_id, RECORD.record_id]


def test_an_edge_must_start_at_an_item_of_the_result() -> None:
    target = make_record(2)
    stray = ContextItem(
        **item_kwargs(
            target,
            tiers=frozenset({1}),
            band=None,
            reached_by=(edge_to(target, make_record(3)),),
        )
    )
    with pytest.raises(ValidationError, match="not in the result"):
        LayeredContext(**context_kwargs(tier1=(stray,)))


def test_every_reached_item_leads_back_to_an_entry_item() -> None:
    # Two items that reach each other and nothing else: a loop with no entry.
    a, b = make_record(2), make_record(3)
    one = ContextItem(
        **item_kwargs(a, tiers=frozenset({1}), band=None, reached_by=(edge_to(a, b),))
    )
    two = ContextItem(
        **item_kwargs(b, tiers=frozenset({1}), band=None, reached_by=(edge_to(b, a),))
    )
    tier1 = tuple(sorted((one, two), key=lambda i: i.record_id))
    with pytest.raises(ValidationError, match="not reachable from an entry item"):
        LayeredContext(**context_kwargs(tier0=(), tier1=tier1))


def test_entry_items_belong_to_the_requested_ehr() -> None:
    other = make_record(4, ehr_id=EHR_B)
    with pytest.raises(ValidationError, match="another EHR"):
        LayeredContext(**context_kwargs(tier0=(ContextItem(**item_kwargs(other)),)))


def test_an_item_reached_through_an_edge_may_belong_to_another_ehr() -> None:
    # A relative's Tier 2 record is a separate EHR (ADR-0012).
    relative = make_record(8, ehr_id=EHR_B)
    edge = edge_to(relative, edge_type="patient_to_relative", evidence={"relationship": "x"})
    entry = ContextItem(**item_kwargs())
    reached = tier2_item(relative, reached_by=(edge,))
    ctx = LayeredContext(**context_kwargs(tier0=(entry,), tier2=(reached,)))
    assert ctx.tier2[0].provenance.ehr_id == EHR_B


def test_a_hereditary_edge_needs_an_end_in_tier2() -> None:
    target = make_record(2)
    edge = edge_to(target, edge_type="condition_to_family_history", evidence={"c": "x"})
    reached = ContextItem(
        **item_kwargs(target, tiers=frozenset({1}), band=None, reached_by=(edge,))
    )
    with pytest.raises(ValidationError, match="no end in Tier 2"):
        LayeredContext(**context_kwargs(tier1=(reached,)))


def test_a_mode_that_reads_the_index_names_its_embedding_model() -> None:
    for mode in ("tiered", "flat_vector"):
        with pytest.raises(ValidationError, match="embedding model"):
            LayeredContext(
                **context_kwargs(mode=mode, index_version=version(embedding_model_id=None))
            )
    flat_aql = LayeredContext(
        **context_kwargs(
            mode="flat_aql",
            index_version=version(embedding_model_id=None, ingestion_watermark=None),
        )
    )
    assert flat_aql.index_version.embedding_model_id is None


@pytest.mark.parametrize(
    "changes",
    [
        {"as_of": datetime(2026, 12, 1)},
        {"mode": "hybrid"},
        {"index_version": {"rules_version": "", "as_of": AS_OF}},
        {"counts": {"2": 3}},
    ],
    ids=["naive as_of", "unknown mode", "bad index version", "unknown field"],
)
def test_a_malformed_result_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        LayeredContext(**context_kwargs(**changes))


def test_in_tier_and_status_refuse_a_tier_that_does_not_exist() -> None:
    ctx = LayeredContext(**context_kwargs())
    with pytest.raises(ValueError, match="not a tier"):
        ctx.in_tier(3)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="not a tier"):
        ctx.status(3)  # type: ignore[arg-type]


def test_times_with_any_offset_are_accepted() -> None:
    plus_two = timezone(timedelta(hours=2))
    ctx = LayeredContext(**context_kwargs(as_of=datetime(2026, 12, 1, 2, tzinfo=plus_two)))
    assert ctx.as_of == datetime(2026, 12, 1, tzinfo=UTC)


async def full_result() -> LayeredContext:
    corpus = standard_corpus()
    scope = Scope(tiers=frozenset({0, 1, 2}), ehr_ids=corpus.ehr_ids())
    return await FakeTieredRetriever(corpus).retrieve(standard_request(), scope)


@pytest.mark.anyio
async def test_a_result_round_trips_through_json() -> None:
    ctx = await full_result()
    assert LayeredContext.model_validate_json(ctx.model_dump_json()) == ctx
    assert hash(ctx) == hash(LayeredContext.model_validate_json(ctx.model_dump_json()))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- the fakes pass the conformance suite -------------------------------------------


def make_case(
    kind: Callable[[RetrievalCorpus], Retriever],
    mode: Literal["tiered", "flat_aql", "flat_vector"],
) -> RetrieverCase:
    corpus = standard_corpus()
    return RetrieverCase(
        retriever=kind(corpus),
        without_tier2=kind(corpus.without_tier2()),
        corpus=corpus,
        request=standard_request(mode),
        filtered=standard_filtered_request(mode),
    )


class TestFakeTieredRetriever(RetrieverSuite):
    @pytest.fixture
    def case(self) -> RetrieverCase:
        return make_case(FakeTieredRetriever, "tiered")


class TestFakeFlatRetriever(RetrieverSuite):
    @pytest.fixture
    def case(self) -> RetrieverCase:
        return make_case(FakeFlatRetriever, "flat_vector")


@pytest.mark.anyio
async def test_the_tiered_fake_gives_what_its_example_says() -> None:
    # The suite is only as good as its example: pin what the fake gives on it.
    corpus = standard_corpus()
    ids = {r.record_id: n for n, r in enumerate(corpus.records, start=1)}
    ctx = await full_result()
    numbers = [[ids[i.record_id] for i in ctx.in_tier(t)] for t in (0, 1, 2)]
    assert sorted(numbers[0]) == [1, 2, 4]
    assert sorted(numbers[1]) == [5, 6]
    assert numbers[2] == [7, 8]
    assert ctx.tier0[[i.record_id for i in ctx.tier0].index(corpus.records[3].record_id)].tiers == {
        0,
        1,
    }
    reached_7 = {e.edge_type for e in ctx.tier2[0].reached_by}
    assert reached_7 == {"shared_code", "condition_to_family_history"}
    assert ctx.tier2[1].provenance.ehr_id == EHR_B


@pytest.mark.anyio
async def test_the_flat_fake_gives_what_its_example_says() -> None:
    corpus = standard_corpus()
    ids = {r.record_id: n for n, r in enumerate(corpus.records, start=1)}
    scope = Scope(tiers=frozenset({0, 1, 2}), ehr_ids=corpus.ehr_ids())
    ctx = await FakeFlatRetriever(corpus).retrieve(standard_request("flat_vector"), scope)
    numbers = [sorted(ids[i.record_id] for i in ctx.in_tier(t)) for t in (0, 1, 2)]
    assert numbers == [[1, 2, 4], [5], [7]]
    assert all(i.is_entry for i in ctx.ranked())


@pytest.mark.anyio
async def test_without_the_tier2_scope_the_fake_withholds_tier2() -> None:
    corpus = standard_corpus()
    scope = Scope(tiers=frozenset({0, 1}), ehr_ids=corpus.ehr_ids())
    ctx = await FakeTieredRetriever(corpus).retrieve(standard_request(), scope)
    assert ctx.withheld_tiers == (2,)
    assert ctx.searched_tiers == (0, 1)
    assert ctx.tier2 == ()


# --- every check catches a retriever that breaks it ----------------------------------


class NoProvenance(FakeTieredRetriever):
    """Builds items without provenance; it cannot even construct its result."""

    def item(
        self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
    ) -> Any:
        fields = super().item(record, scope, score, reached_by).model_dump()
        del fields["provenance"]
        return ContextItem(**fields)


class IgnoresTier2Scope(FakeTieredRetriever):
    """Searches Tier 2 whatever the scope, and says it did."""

    def plan(self, req: RetrievalRequest, scope: Scope) -> TierPlan:
        wide = scope.model_copy(update={"tiers": scope.tiers | {2}})
        return plan_tiers(req, wide)

    def visible(self, record: CanonicalRecord, scope: Scope) -> frozenset[Tier]:
        wide = scope.model_copy(update={"tiers": scope.tiers | {2}})
        return super().visible(record, wide)


class Tier2DisguisedAsTier1(FakeTieredRetriever):
    """Without the Tier 2 scope, passes Tier 2 records off as Tier 1."""

    def visible(self, record: CanonicalRecord, scope: Scope) -> frozenset[Tier]:
        if record.provenance.ehr_id not in scope.ehr_ids:
            return frozenset()
        tiers = self.corpus.assignments[record.record_id].tiers
        if 2 in tiers and 2 not in scope.tiers:
            return frozenset({1})
        return tiers & scope.tiers


class CallsWithheldNotRequested(FakeTieredRetriever):
    """Reports a tier outside the scope as not requested."""

    def plan(self, req: RetrievalRequest, scope: Scope) -> TierPlan:
        plan = plan_tiers(req, scope)
        moved = tuple(sorted({*plan.withheld, *plan.not_requested}))
        return TierPlan(plan.searched, (), moved)


class SearchesWhatWasNotRequested(FakeTieredRetriever):
    """Ignores ``max_tier``."""

    def plan(self, req: RetrievalRequest, scope: Scope) -> TierPlan:
        return plan_tiers(req.model_copy(update={"max_tier": 2, "ablations": frozenset()}), scope)


class RandomScores(FakeTieredRetriever):
    """Breaks ties at random."""

    def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
        base = super().score(req, record)
        return base + random.random() / 10 if base else 0.0


class ScoresCountTier2(FakeTieredRetriever):
    """Scores grow with the number of Tier 2 records: Tier 2 leaks into every result."""

    def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
        base = super().score(req, record)
        return base + len(self.corpus.in_tier2()) if base else 0.0


class IgnoresEhrScope(FakeTieredRetriever):
    """Answers for any EHR."""

    def plan(self, req: RetrievalRequest, scope: Scope) -> TierPlan:
        wide = scope.model_copy(update={"ehr_ids": scope.ehr_ids | {req.ehr_id}})
        return plan_tiers(req, wide)


class FollowsIntoOtherEhrs(FakeTieredRetriever):
    """Reaches records of EHRs outside the scope."""

    def visible(self, record: CanonicalRecord, scope: Scope) -> frozenset[Tier]:
        return self.corpus.assignments[record.record_id].tiers & scope.tiers


class IgnoresFilters(FakeTieredRetriever):
    """Enters wherever the words match, filters or not."""

    def is_entry_candidate(
        self, req: RetrievalRequest, record: CanonicalRecord, tier: Tier, scope: Scope
    ) -> bool:
        return super().is_entry_candidate(
            req.model_copy(update={"filters": ()}), record, tier, scope
        )


class EntersAtThePastBand(FakeTieredRetriever):
    """Takes past records as entry points for the words alone (against ADR-0013)."""

    def past_allowed(self, req: RetrievalRequest) -> bool:
        return True


class IgnoresK(FakeTieredRetriever):
    """Returns every candidate."""

    def ordered(self, items: Any, k: int) -> tuple[ContextItem, ...]:
        return super().ordered(items, 1_000)


class BorrowedProvenance(FakeTieredRetriever):
    """Gives every item the provenance of the first record."""

    def item(
        self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
    ) -> Any:
        built = super().item(record, scope, score, reached_by)
        return built.model_copy(update={"provenance": self.corpus.records[0].provenance})


class HidesATierInTheScope(FakeTieredRetriever):
    """Leaves Tier 1 out of the tiers of a record in Tiers 0 and 1, although the scope shows it."""

    def item(
        self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
    ) -> Any:
        built = super().item(record, scope, score, reached_by)
        if built.tiers == {0, 1}:
            return built.model_copy(update={"tiers": frozenset({0})})
        return built


class InventsEdges(FakeTieredRetriever):
    """Reports the edges that reached an item with another weight than stored."""

    def item(
        self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
    ) -> Any:
        changed = tuple(e.model_copy(update={"weight": 9.0}) for e in reached_by)
        return super().item(record, scope, score, changed)


class AnswersEveryMode(FakeTieredRetriever):
    """Answers a request of any mode, under the request's label."""

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        return await super().retrieve(req.model_copy(update={"mode": "tiered"}), scope)


class WrongAsOf(FakeTieredRetriever):
    """Ignores the request's reference instant."""

    def as_of(self, req: RetrievalRequest) -> datetime:
        return self.corpus.index_version.as_of


class WithoutMode:
    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        raise NotImplementedError


class FindsNothing(FakeTieredRetriever):
    """Gives an empty result: valid, but the checks would prove nothing on it."""

    def is_entry_candidate(self, *args: Any) -> bool:
        return False


Check = Callable[[RetrieverCase], Any]

FAILS = (AssertionError, ValidationError)
"""A check fails by an assertion, or because the broken result cannot even be built."""
NOT_RAISED = pytest.fail.Exception
"""What ``pytest.raises`` raises inside a check when the expected error is missing."""

BROKEN: list[tuple[type[FakeTieredRetriever], Check, Any]] = [
    (NoProvenance, check_example_reaches_every_tier, ValidationError),
    (IgnoresTier2Scope, check_tier_statuses, FAILS),
    (IgnoresTier2Scope, check_withheld_tier2_reveals_nothing, FAILS),
    (Tier2DisguisedAsTier1, check_items_are_true_to_the_data, FAILS),
    (Tier2DisguisedAsTier1, check_withheld_tier2_reveals_nothing, FAILS),
    (CallsWithheldNotRequested, check_tier_statuses, FAILS),
    (CallsWithheldNotRequested, check_withheld_tier2_reveals_nothing, FAILS),
    (SearchesWhatWasNotRequested, check_tier_statuses, FAILS),
    (RandomScores, check_deterministic, FAILS),
    (ScoresCountTier2, check_withheld_tier2_reveals_nothing, FAILS),
    (IgnoresEhrScope, check_ehr_outside_the_scope_is_refused, NOT_RAISED),
    (FollowsIntoOtherEhrs, check_items_are_true_to_the_data, FAILS),
    (IgnoresFilters, check_entry_items_answer_the_request, FAILS),
    (EntersAtThePastBand, check_entry_items_answer_the_request, FAILS),
    (IgnoresK, check_each_tier_is_bounded, FAILS),
    (BorrowedProvenance, check_items_are_true_to_the_data, FAILS),
    (HidesATierInTheScope, check_items_are_true_to_the_data, FAILS),
    (InventsEdges, check_items_are_true_to_the_data, FAILS),
    (AnswersEveryMode, check_other_modes_are_refused, NOT_RAISED),
    (WrongAsOf, check_result_answers_the_request, FAILS),
    (FindsNothing, check_example_reaches_every_tier, FAILS),
    (FindsNothing, check_entry_items_answer_the_request, FAILS),
    (FindsNothing, check_withheld_tier2_reveals_nothing, FAILS),
]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "check", "error"),
    BROKEN,
    ids=[f"{kind.__name__}-{check.__name__}" for kind, check, _ in BROKEN],
)
async def test_each_check_catches_a_retriever_that_breaks_it(
    kind: type[FakeTieredRetriever], check: Check, error: type[BaseException]
) -> None:
    case = make_case(kind, "tiered")
    with pytest.raises(error):
        await check(case)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "check",
    [
        check_example_reaches_every_tier,
        check_result_answers_the_request,
        check_tier_statuses,
        check_items_are_true_to_the_data,
        check_entry_items_answer_the_request,
        check_each_tier_is_bounded,
        check_deterministic,
        check_withheld_tier2_reveals_nothing,
        check_ehr_outside_the_scope_is_refused,
        check_other_modes_are_refused,
    ],
)
async def test_the_honest_fake_passes_each_check(check: Check) -> None:
    # The counterpart of the test above: the same check, the honest retriever.
    await check(make_case(FakeTieredRetriever, "tiered"))


def test_the_mode_check_catches_a_retriever_without_a_mode() -> None:
    with pytest.raises(AssertionError, match="not a Retriever"):
        check_is_a_retriever(WithoutMode())  # type: ignore[arg-type]


def test_the_corpus_refuses_an_edge_to_an_unassigned_record() -> None:
    corpus = standard_corpus()
    unassigned = next(k for k, a in corpus.assignments.items() if not a.tiers)
    edge = corpus.edges[0].model_copy(update={"dst_record_id": unassigned})
    with pytest.raises(ValueError, match="not a record with a tier"):
        RetrievalCorpus(
            records=corpus.records,
            assignments=corpus.assignments,
            texts=corpus.texts,
            edges=(*corpus.edges, edge),
            index_version=corpus.index_version,
        )
