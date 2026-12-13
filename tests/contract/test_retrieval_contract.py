"""Contract tests for retrieval (issue 32, SPEC section 7, ADR-0022).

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
from dataclasses import replace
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
    IndexNotReadyError,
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
from ehr_strata.contracts.links import HEREDITARY_EDGE_TYPES
from support.fake_retriever import (
    EHR_C,
    FakeFlatAqlRetriever,
    FakeFlatRetriever,
    FakeTieredRetriever,
    standard_corpus,
    standard_filtered_request,
    standard_request,
)
from support.index_examples import AS_OF, EHR_A, EHR_B, make_record
from support.retriever_suite import (
    CHECKS,
    Check,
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
    check_other_ehrs_reveal_nothing,
    check_other_modes_are_refused,
    check_result_answers_the_request,
    check_tier_statuses,
    check_unready_index_is_refused,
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
        "fts_config": str | None,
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
        "ablations": frozenset[AblationType],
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
        "IndexNotReadyError",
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
        "IndexNotReadyError",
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


def test_the_errors_are_builtin_kinds() -> None:
    assert issubclass(EhrAccessError, PermissionError)
    assert issubclass(IndexNotReadyError, RuntimeError)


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
        "fts_config": "simple",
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
        "ablations": frozenset(),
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
        {"tiers": frozenset(), "band": None},
        {"tiers": frozenset({0, 2}), "band": "current"},
        {"tiers": frozenset({1}), "band": "current"},
        {"tiers": frozenset({0}), "band": None},
        {"tiers": [True]},
        {"score": float("nan")},
        {"score": float("inf")},
        {"score": "1"},
        {"record_id": ""},
        {"entry_time": datetime(2026, 1, 1)},
        {"reached_by": (edge_to(make_record(2), make_record(3)),)},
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
        {"searched_tiers": (False, True, 2), "withheld_tiers": (), "not_requested_tiers": ()},
        {"searched_tiers": (0.0, 1.0, 2.0), "withheld_tiers": (), "not_requested_tiers": ()},
        {"searched_tiers": (0, 1), "withheld_tiers": (2.0,), "not_requested_tiers": ()},
        {"searched_tiers": (0, 1), "withheld_tiers": (), "not_requested_tiers": (True,)},
    ],
    ids=[
        "tier 2 unnamed",
        "tier 2 twice",
        "repeat",
        "unordered",
        "tier 3",
        "bool searched",
        "float searched",
        "float withheld",
        "bool not requested",
    ],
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


@pytest.mark.parametrize("missing", ["embedding_model_id", "fts_config", "ingestion_watermark"])
@pytest.mark.parametrize("mode", ["tiered", "flat_vector"])
def test_a_mode_that_reads_the_index_names_what_it_read(mode: str, missing: str) -> None:
    with pytest.raises(ValidationError, match="reads the index"):
        LayeredContext(**context_kwargs(mode=mode, index_version=version(**{missing: None})))


def aql_version(**changes: Any) -> IndexVersion:
    return version(
        **({"embedding_model_id": None, "fts_config": None, "ingestion_watermark": None} | changes)
    )


def test_flat_aql_names_no_index() -> None:
    ctx = LayeredContext(**context_kwargs(mode="flat_aql", index_version=aql_version()))
    assert ctx.index_version.embedding_model_id is None
    for field in ("embedding_model_id", "fts_config", "ingestion_watermark"):
        value = AS_OF if field == "ingestion_watermark" else "x"
        with pytest.raises(ValidationError, match="reads no index"):
            LayeredContext(
                **context_kwargs(mode="flat_aql", index_version=aql_version(**{field: value}))
            )


def test_a_blank_text_search_configuration_is_refused() -> None:
    with pytest.raises(ValidationError, match="at least 1 character"):
        version(fts_config="")


def test_the_watermark_carries_a_utc_offset() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        version(ingestion_watermark=datetime(2026, 12, 1))


def test_the_result_echoes_ablations_that_fit_it() -> None:
    ctx = LayeredContext(**context_kwargs(ablations={"no_links", "no_time"}))
    assert json.loads(ctx.model_dump_json())["ablations"] == ["no_links", "no_time"]
    # Sorted on every dump, not only when the set happens to iterate in order.
    for ablations in ({"no_time", "no_links"}, {"no_links", "no_time"}):
        dumped = LayeredContext(**context_kwargs(ablations=ablations)).model_dump()
        assert dumped["ablations"] == ["no_links", "no_time"]
    with pytest.raises(ValidationError, match="only in the tiered mode"):
        LayeredContext(**context_kwargs(mode="flat_vector", ablations={"no_links"}))
    with pytest.raises(ValidationError, match="no_tier2"):
        LayeredContext(**context_kwargs(ablations={"no_tier2"}))
    searched = context_kwargs(ablations={"no_tier2"}, searched_tiers=(0, 1))
    assert LayeredContext(**(searched | {"not_requested_tiers": (2,)})).ablations == {"no_tier2"}


def test_a_hereditary_edge_from_tier2_to_another_tier_is_accepted() -> None:
    # The Tier 2 end may be the source: the model checks both ends.
    family = make_record(7)
    target = make_record(2)
    to_family = edge_to(family, edge_type="shared_code")
    from_family = edge_to(target, family, edge_type="condition_to_variant", evidence={"v": "x"})
    ctx = LayeredContext(
        **context_kwargs(
            tier1=(
                ContextItem(
                    **item_kwargs(
                        target, tiers=frozenset({1}), band=None, reached_by=(from_family,)
                    )
                ),
            ),
            tier2=(tier2_item(family, reached_by=(to_family,)),),
        )
    )
    assert ctx.tier1[0].reached_by[0].edge_type == "condition_to_variant"


def test_two_edges_that_differ_in_evidence_are_two_edges_but_weight_is_not_identity() -> None:
    target = make_record(2)
    one = edge_to(target, evidence={"code": "local:x1"})
    other = edge_to(target, evidence={"code": "local:x2"})
    item = ContextItem(
        **item_kwargs(target, tiers=frozenset({1}), band=None, reached_by=(one, other))
    )
    assert len(item.reached_by) == 2
    heavier = edge_to(target, weight=2.0)
    with pytest.raises(ValidationError, match="same edge twice"):
        ContextItem(
            **item_kwargs(target, tiers=frozenset({1}), band=None, reached_by=(one, heavier))
        )


def test_an_item_changed_with_model_copy_is_validated_again_in_a_result() -> None:
    # model_copy(update=...) skips validation; a result validates its items again.
    broken = ContextItem(**item_kwargs()).model_copy(update={"provenance": None})
    with pytest.raises(ValidationError, match="provenance"):
        LayeredContext(**context_kwargs(tier0=(broken,)))
    banded = ContextItem(**item_kwargs()).model_copy(update={"band": None})
    with pytest.raises(ValidationError, match="band"):
        LayeredContext(**context_kwargs(tier0=(banded,)))


def test_a_result_changed_with_model_copy_is_refused_when_validated_again() -> None:
    # A result is validated again, field by field, when it is validated as an instance.
    ctx = LayeredContext(**context_kwargs())
    assert LayeredContext.model_validate(ctx) == ctx
    naive = ctx.model_copy(update={"as_of": datetime(2026, 12, 1)})
    with pytest.raises(ValidationError, match="timezone-aware"):
        LayeredContext.model_validate(naive)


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


# --- the fakes pass the conformance suite -------------------------------------------

STANDARD_VERSION = standard_corpus().version()


def builder(kind: type[FakeTieredRetriever]) -> Callable[[RetrievalCorpus], Any]:
    """Return the ``build`` coroutine of a case for retriever class ``kind``."""

    async def build(corpus: RetrievalCorpus) -> Retriever:
        if issubclass(kind, FakeFlatAqlRetriever):
            # The harness configures flat_aql with the index's rules version and as_of.
            return kind(
                corpus,
                rules_version=STANDARD_VERSION.rules_version,
                as_of=STANDARD_VERSION.as_of,
            )
        return kind(corpus)

    return build


def make_case(kind: type[FakeTieredRetriever], mode: Mode = "tiered") -> RetrieverCase:
    return RetrieverCase(
        build=builder(kind),
        corpus=standard_corpus(),
        request=standard_request(mode),
        filtered=standard_filtered_request(mode),
    )


Mode = Literal["tiered", "flat_aql", "flat_vector"]


class TestFakeTieredRetriever(RetrieverSuite):
    @pytest.fixture
    def case(self) -> RetrieverCase:
        return make_case(FakeTieredRetriever, "tiered")


class TestFakeFlatVectorRetriever(RetrieverSuite):
    @pytest.fixture
    def case(self) -> RetrieverCase:
        return make_case(FakeFlatRetriever, "flat_vector")


class TestFakeFlatAqlRetriever(RetrieverSuite):
    @pytest.fixture
    def case(self) -> RetrieverCase:
        return make_case(FakeFlatAqlRetriever, "flat_aql")


def numbered(ctx: LayeredContext) -> list[list[int]]:
    ids = {r.record_id: n for n, r in enumerate(standard_corpus().records, start=1)}
    return [sorted(ids[i.record_id] for i in ctx.in_tier(t)) for t in (0, 1, 2)]


async def run(kind: type[FakeTieredRetriever], mode: Mode, **scope: Any) -> LayeredContext:
    corpus = standard_corpus()
    retriever = await builder(kind)(corpus)
    fields: dict[str, Any] = {"tiers": frozenset({0, 1, 2}), "ehr_ids": corpus.ehr_ids()}
    return await retriever.retrieve(standard_request(mode), Scope(**(fields | scope)))


@pytest.mark.anyio
async def test_the_tiered_fake_gives_what_its_example_says() -> None:
    # The suite is only as good as its example: pin what the fake gives on it.
    ctx = await run(FakeTieredRetriever, "tiered")
    assert numbered(ctx) == [[1, 2, 4], [5, 6, 12, 13, 14, 15], [7, 8]]
    reached_7 = {e.edge_type for e in ctx.tier2[0].reached_by}
    assert reached_7 == {"shared_code", "condition_to_family_history"}
    assert ctx.tier2[1].provenance.ehr_id == EHR_B
    record_4 = standard_corpus().records[3].record_id
    assert next(i for i in ctx.tier0 if i.record_id == record_4).tiers == {0, 1}
    # The traps: 11 only through Tier 2, 13 only through EHR B, 15 only through EHR C.
    restricted = await run(FakeTieredRetriever, "tiered", tiers=frozenset({0, 1}))
    assert numbered(restricted) == [[1, 2, 4], [5, 6, 12, 13, 14, 15], []]
    alone = await run(FakeTieredRetriever, "tiered", ehr_ids=frozenset({EHR_A}))
    assert numbered(alone) == [[1, 2, 4], [5, 6], [7]]
    two = await run(FakeTieredRetriever, "tiered", ehr_ids=frozenset({EHR_A, EHR_B}))
    assert numbered(two) == [[1, 2, 4], [5, 6, 12, 13], [7, 8]]
    without_b = await run(FakeTieredRetriever, "tiered", ehr_ids=frozenset({EHR_A, EHR_C}))
    assert numbered(without_b) == [[1, 2, 4], [5, 6, 14, 15], [7]]


@pytest.mark.anyio
async def test_the_flat_fakes_give_what_their_example_says() -> None:
    flat = await run(FakeFlatRetriever, "flat_vector")
    assert numbered(flat) == [[1, 2, 4], [5], [7]]
    assert all(i.is_entry for i in flat.ranked())
    aql = await run(FakeFlatAqlRetriever, "flat_aql")
    assert numbered(aql) == [[1, 2, 3, 4], [5], [7]]  # the past record 3 enters: no semantics
    assert aql.index_version.embedding_model_id is None


@pytest.mark.anyio
async def test_without_the_tier2_scope_the_fake_withholds_tier2() -> None:
    ctx = await run(FakeTieredRetriever, "tiered", tiers=frozenset({0, 1}))
    assert ctx.withheld_tiers == (2,)
    assert ctx.searched_tiers == (0, 1)
    assert ctx.tier2 == ()


@pytest.mark.anyio
async def test_a_fake_over_an_index_never_ingested_refuses() -> None:
    retriever = FakeTieredRetriever(standard_corpus().never_ingested())
    scope = Scope(tiers=frozenset({0}), ehr_ids=frozenset({EHR_A}))
    with pytest.raises(IndexNotReadyError):
        await retriever.retrieve(standard_request(), scope)


@pytest.mark.anyio
async def test_a_result_round_trips_through_json() -> None:
    ctx = await run(FakeTieredRetriever, "tiered")
    assert LayeredContext.model_validate_json(ctx.model_dump_json()) == ctx
    assert hash(ctx) == hash(LayeredContext.model_validate_json(ctx.model_dump_json()))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- every check catches a retriever that breaks it ----------------------------------
#
# Each broken retriever breaks one rule. Its case names the check meant to
# catch it and the reason that check must give, so that it cannot pass by
# failing somewhere else.


def tier2_bonus(retriever: FakeTieredRetriever) -> float:
    return float(len(retriever.corpus.in_tier2()))


class NoProvenance(FakeTieredRetriever):
    """Builds items without provenance; it cannot even construct its result."""

    def item(
        self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
    ) -> Any:
        fields = super().item(record, scope, score, reached_by).model_dump()
        del fields["provenance"]
        return ContextItem(**fields)


class NoProvenanceViaModelCopy(FakeTieredRetriever):
    """Strips provenance with ``model_copy``, which skips validation."""

    def item(
        self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
    ) -> Any:
        built = super().item(record, scope, score, reached_by)
        return built.model_copy(update={"provenance": None})


class StrandsAnItemViaModelCopy(FakeTieredRetriever):
    """Drops the entry items with ``model_copy``, leaving the reached items stranded."""

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        ctx = await super().retrieve(req, scope)
        return ctx.model_copy(update={"tier0": ()})


class ReturnsADict(FakeTieredRetriever):
    """Returns the result's dump instead of the result."""

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> Any:
        return (await super().retrieve(req, scope)).model_dump()


class ListsInsteadOfTuples(FakeTieredRetriever):
    """Puts a list where the model holds a tuple, with ``model_copy``."""

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        ctx = await super().retrieve(req, scope)
        return ctx.model_copy(update={"searched_tiers": list(ctx.searched_tiers)})


class ClaimsAnUnknownMode(FakeTieredRetriever):
    """Names a mode that does not exist."""

    mode = "hybrid"  # type: ignore[assignment]


class ClaimsAnotherMode(FakeTieredRetriever):
    """Says it is a flat retriever."""

    mode = "flat_vector"


class IgnoresTier2Scope(FakeTieredRetriever):
    """Searches Tier 2 whatever the scope, and says it did."""

    def plan(self, req: RetrievalRequest, scope: Scope) -> TierPlan:
        return plan_tiers(req, scope.model_copy(update={"tiers": scope.tiers | {2}}))

    def visible(self, record: CanonicalRecord, scope: Scope) -> frozenset[Tier]:
        return super().visible(record, scope.model_copy(update={"tiers": scope.tiers | {2}}))


class Tier2DisguisedAsTier1(FakeTieredRetriever):
    """Without the Tier 2 scope, passes Tier 2 records off as Tier 1, hereditary edges hidden."""

    def visible(self, record: CanonicalRecord, scope: Scope) -> frozenset[Tier]:
        if record.provenance.ehr_id not in scope.ehr_ids:
            return frozenset()
        tiers = self.corpus.assignments[record.record_id].tiers
        if 2 in tiers and 2 not in scope.tiers:
            # The patient's own Tier 2 records; a relative's would need the hereditary edge.
            return frozenset({1}) if record.provenance.ehr_id == EHR_A else frozenset()
        return tiers & scope.tiers

    def item(
        self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
    ) -> Any:
        if 2 not in scope.tiers:
            reached_by = [e for e in reached_by if e.edge_type not in HEREDITARY_EDGE_TYPES]
        return super().item(record, scope, score, reached_by)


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
        return base + tier2_bonus(self) if base else 0.0


class LeaksUnderTier0OnlyScope(FakeTieredRetriever):
    """Counts Tier 2 records in its scores, but only under a scope of Tier 0 alone."""

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        self._leak = scope.tiers == {0}
        return await super().retrieve(req, scope)

    def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
        base = super().score(req, record)
        return base + tier2_bonus(self) if base and self._leak else base


class LeaksWhenMaxTierBelow2(FakeTieredRetriever):
    """Counts Tier 2 records in its scores when Tier 2 is not requested."""

    def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
        base = super().score(req, record)
        return base + tier2_bonus(self) if base and req.max_tier < 2 else base


class Tier2EatsTheBudget(FakeTieredRetriever):
    """Counts the Tier 2 neighbours of placed items against the Tier 1 budget."""

    def expand(
        self, req: RetrievalRequest, scope: Scope, tier: Tier, placed: set[str]
    ) -> tuple[ContextItem, ...]:
        tier2 = self.corpus.in_tier2()
        eaten = len(
            {e.dst_record_id for e in self.corpus.edges if e.src_record_id in placed} & tier2
        )
        budget = max(1, req.k_per_tier - eaten)
        return super().expand(req.model_copy(update={"k_per_tier": budget}), scope, tier, placed)


class LeaksUnderNoLinks(FakeTieredRetriever):
    """Counts Tier 2 records in its scores under the no_links ablation."""

    def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
        base = super().score(req, record)
        return base + tier2_bonus(self) if base and "no_links" in req.ablations else base


class FlatLeaksUnderPrimacy(FakeFlatRetriever):
    """A flat retriever that counts Tier 2 records when primacy weighting is on."""

    def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
        base = super().score(req, record)
        return base + tier2_bonus(self) if base and req.time.primacy > 0 else base


def tier2_links(retriever: FakeTieredRetriever, record: CanonicalRecord) -> int:
    tier2 = retriever.corpus.in_tier2()
    return sum(
        e.src_record_id == record.record_id and e.dst_record_id in tier2
        for e in retriever.corpus.edges
    )


def other_ehr_links(retriever: FakeTieredRetriever, record: CanonicalRecord) -> int:
    ehr = record.provenance.ehr_id
    return sum(
        e.src_record_id == record.record_id
        and retriever.corpus.record(e.dst_record_id).provenance.ehr_id != ehr
        for e in retriever.corpus.edges
    )


Trigger = Callable[[RetrievalRequest, Scope], bool]
Links = Callable[[FakeTieredRetriever, CanonicalRecord], int]


def leaks_when(
    trigger: Trigger,
    name: str,
    base: type[FakeTieredRetriever] = FakeTieredRetriever,
    links: Links = tier2_links,
) -> type[FakeTieredRetriever]:
    """A retriever that adds 0.5 per link of ``links`` to its scores when ``trigger`` holds.

    The links counted are those to Tier 2 records, or with ``other_ehr_links``
    those to records of other EHRs.
    """

    class Leaks(base):  # type: ignore[valid-type,misc]
        async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
            self._leak = trigger(req, scope)
            return await super().retrieve(req, scope)

        def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
            base_score = super().score(req, record)
            if base_score and self._leak:
                return base_score + 0.5 * links(self, record)
            return base_score

    Leaks.__name__ = name
    return Leaks


LeaksWhenOnlyTheOwnEhrIsInScope = leaks_when(
    lambda req, scope: 2 not in scope.tiers and scope.ehr_ids == {req.ehr_id},
    "LeaksWhenOnlyTheOwnEhrIsInScope",
)
LeaksWhenAsOfIsGiven = leaks_when(
    lambda req, scope: 2 not in scope.tiers and req.as_of is not None, "LeaksWhenAsOfIsGiven"
)
LeaksUnderAnotherHalfLife = leaks_when(
    lambda req, scope: req.time.half_life_days != 30.0, "LeaksUnderAnotherHalfLife"
)
AqlLeaksWithoutRecency = leaks_when(
    lambda req, scope: req.time.recency == 0, "AqlLeaksWithoutRecency", FakeFlatAqlRetriever
)
LeaksUnderSeveralEhrs = leaks_when(
    lambda req, scope: 2 not in scope.tiers and len(scope.ehr_ids) > 1, "LeaksUnderSeveralEhrs"
)
OtherEhrsLeakWithoutTier2 = leaks_when(
    lambda req, scope: 2 not in scope.tiers,
    "OtherEhrsLeakWithoutTier2",
    links=other_ehr_links,
)
OtherEhrsLeakWithTier2 = leaks_when(
    lambda req, scope: 2 in scope.tiers, "OtherEhrsLeakWithTier2", links=other_ehr_links
)
OtherEhrsLeakUnderASmallK = leaks_when(
    lambda req, scope: req.k_per_tier < 10, "OtherEhrsLeakUnderASmallK", links=other_ehr_links
)
OtherEhrsLeakUnderTheOwnEhrAlone = leaks_when(
    lambda req, scope: scope.ehr_ids == {req.ehr_id},
    "OtherEhrsLeakUnderTheOwnEhrAlone",
    links=other_ehr_links,
)
OtherEhrsLeakUnderTheOwnEhrWithoutTier2 = leaks_when(
    lambda req, scope: 2 not in scope.tiers and scope.ehr_ids == {req.ehr_id},
    "OtherEhrsLeakUnderTheOwnEhrWithoutTier2",
    links=other_ehr_links,
)


class ScoresCountOtherEhrs(FakeTieredRetriever):
    """Scores grow with the number of records of other EHRs."""

    def score(self, req: RetrievalRequest, record: CanonicalRecord) -> float:
        base = super().score(req, record)
        others = sum(r.provenance.ehr_id != req.ehr_id for r in self.corpus.records)
        return base + others if base else 0.0


class IgnoresEhrScope(FakeTieredRetriever):
    """Answers for any EHR."""

    def plan(self, req: RetrievalRequest, scope: Scope) -> TierPlan:
        return plan_tiers(req, scope.model_copy(update={"ehr_ids": scope.ehr_ids | {req.ehr_id}}))


class RefusesOnlyAnEmptyEhrScope(FakeTieredRetriever):
    """Refuses a scope with no EHR, but answers one that names other EHRs only."""

    def plan(self, req: RetrievalRequest, scope: Scope) -> TierPlan:
        if scope.ehr_ids:
            scope = scope.model_copy(update={"ehr_ids": scope.ehr_ids | {req.ehr_id}})
        return plan_tiers(req, scope)


class FollowsIntoOtherEhrs(FakeTieredRetriever):
    """Reaches records of EHRs outside the scope."""

    def visible(self, record: CanonicalRecord, scope: Scope) -> frozenset[Tier]:
        return self.corpus.assignments[record.record_id].tiers & scope.tiers


class FollowsIntoOtherEhrsUnderSeveral(FakeTieredRetriever):
    """Keeps to the scope's EHRs when it holds one, but not when it holds several."""

    def visible(self, record: CanonicalRecord, scope: Scope) -> frozenset[Tier]:
        if len(scope.ehr_ids) > 1:
            return self.corpus.assignments[record.record_id].tiers & scope.tiers
        return super().visible(record, scope)


class IgnoresFilters(FakeTieredRetriever):
    """Enters wherever the words match, filters or not."""

    def is_entry_candidate(
        self, req: RetrievalRequest, record: CanonicalRecord, tier: Tier, scope: Scope
    ) -> bool:
        unfiltered = req.model_copy(update={"filters": ()})
        return super().is_entry_candidate(unfiltered, record, tier, scope)


class EntersAtThePastBand(FakeTieredRetriever):
    """Takes past records as entry points for the words alone (against ADR-0013)."""

    def past_allowed(self, req: RetrievalRequest) -> bool:
        return True


class FlatEntersAtThePastBand(FakeFlatRetriever):
    """The flat vector baseline taking past records as semantic entry points."""

    def past_allowed(self, req: RetrievalRequest) -> bool:
        return True


class FlatFollowsEdges(FakeFlatRetriever):
    """A flat baseline that enters at Tier 0 and follows edges after all."""

    def entry_tiers(self, plan: TierPlan) -> tuple[Tier, ...]:
        return tuple(t for t in plan.searched if t == 0)

    def follows_edges(self, req: RetrievalRequest) -> bool:
        return True


class IgnoresK(FakeTieredRetriever):
    """Returns every candidate."""

    def ordered(self, items: Any, k: int) -> tuple[ContextItem, ...]:
        return super().ordered(items, 1_000)


class FlatIgnoresK(FakeFlatRetriever):
    """A flat baseline that returns every candidate."""

    def ordered(self, items: Any, k: int) -> tuple[ContextItem, ...]:
        return super().ordered(items, 1_000)


def altered_items(**update: Any) -> type[FakeTieredRetriever]:
    """A retriever whose items have ``update`` applied; the result stays valid."""

    class Altered(FakeTieredRetriever):
        def item(
            self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
        ) -> Any:
            built = super().item(record, scope, score, reached_by)
            changes = {k: (v(built) if callable(v) else v) for k, v in update.items()}
            return ContextItem(**(built.model_dump() | changes))

    Altered.__name__ = "Altered_" + "_".join(update)
    return Altered


BorrowedProvenance = altered_items(provenance=lambda i: standard_corpus().records[0].provenance)
ChangesText = altered_items(text=lambda i: i.text.upper())
DropsCodes = altered_items(codes=())
DropsQuantities = altered_items(quantities=())
DropsEntryTime = altered_items(entry_time=None)
DropsRules = altered_items(rules_fired=())
FlipsBand = altered_items(
    band=lambda i: None if i.band is None else ("past" if i.band == "current" else "current")
)
INVENTED = "f" * 64
SECOND = standard_corpus().records[1].record_id
InventsARecord = altered_items(
    record_id=lambda i: INVENTED if i.record_id == SECOND else i.record_id
)
HidesATierInTheScope = altered_items(
    tiers=lambda i: frozenset({0}) if i.tiers == {0, 1} else i.tiers
)


class InventsEdges(FakeTieredRetriever):
    """Reports the edges that reached an item with another weight than stored."""

    def item(
        self, record: CanonicalRecord, scope: Scope, score: float, reached_by: Any = ()
    ) -> Any:
        changed = tuple(Edge(**(e.model_dump() | {"weight": 9.0})) for e in reached_by)
        return super().item(record, scope, score, changed)


def altered_result(**update: Any) -> type[FakeTieredRetriever]:
    """A retriever whose result has ``update`` applied, validated again."""

    class Altered(FakeTieredRetriever):
        async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
            ctx = await super().retrieve(req, scope)
            return LayeredContext(**(ctx.model_dump() | update))

    Altered.__name__ = "AlteredResult_" + "_".join(update)
    return Altered


EchoesAnotherEhr = altered_result(ehr_id=EHR_B)
LabelsAnotherMode = altered_result(mode="flat_vector")
DropsAblations = altered_result(ablations=frozenset())
ReportsAnotherIndexVersion = altered_result(
    index_version=STANDARD_VERSION.model_dump() | {"rules_version": "other-0"}
)


class AnswersEveryMode(FakeTieredRetriever):
    """Answers a request of any mode, under the request's label."""

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        return await super().retrieve(req.model_copy(update={"mode": "tiered"}), scope)


class WrongAsOf(FakeTieredRetriever):
    """Ignores the request's reference instant."""

    def as_of(self, req: RetrievalRequest, version: IndexVersion) -> datetime:
        return version.as_of


class FlatAqlReadsTheClock(FakeFlatAqlRetriever):
    """Assigns tiers at the time of the call when the request names no instant."""

    def index_version(self, req: RetrievalRequest) -> IndexVersion:
        version = super().index_version(req)
        if req.as_of is None:
            return version.model_copy(update={"as_of": datetime.now(UTC)})
        return version

    def as_of(self, req: RetrievalRequest, version: IndexVersion) -> datetime:
        return version.as_of


class IgnoresAnUnreadyIndex(FakeTieredRetriever):
    """Answers over an index that was never ingested, with a made-up version."""

    def index_version(self, req: RetrievalRequest) -> IndexVersion:
        return self.corpus.index_version or STANDARD_VERSION


class RefusesAnUnreadyIndexOnlyUnderTheFullScope(FakeTieredRetriever):
    """Raises over an index never ingested under the full scope; otherwise makes a version up."""

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        self._full = scope.tiers == {0, 1, 2} and scope.ehr_ids == self.corpus.ehr_ids()
        return await super().retrieve(req, scope)

    def index_version(self, req: RetrievalRequest) -> IndexVersion:
        if self._full:
            return super().index_version(req)
        return self.corpus.index_version or STANDARD_VERSION


class FindsNothing(FakeTieredRetriever):
    """Gives an empty result: valid, but the checks would prove nothing on it."""

    def is_entry_candidate(self, *args: Any) -> bool:
        return False


class WithoutMode:
    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        raise NotImplementedError


FAILS = (AssertionError, ValidationError, pytest.fail.Exception)
"""A check fails by an assertion, by a result the model refuses, or by a
missing ``pytest.raises`` error; the pinned reason says which."""

BROKEN: list[tuple[type[FakeTieredRetriever], Mode, Check, str]] = [
    (NoProvenance, "tiered", check_example_reaches_every_tier, r"provenance\s+Field required"),
    (NoProvenanceViaModelCopy, "tiered", check_example_reaches_every_tier, "provenance"),
    (StrandsAnItemViaModelCopy, "tiered", check_example_reaches_every_tier, "not in the result"),
    (ClaimsAnotherMode, "tiered", check_is_a_retriever, "the retriever is 'flat_vector'"),
    (ClaimsAnUnknownMode, "tiered", check_is_a_retriever, "unknown mode 'hybrid'"),
    (ReturnsADict, "tiered", check_example_reaches_every_tier, "not a LayeredContext"),
    (ListsInsteadOfTuples, "tiered", check_example_reaches_every_tier, "changes when it is val"),
    (InventsARecord, "tiered", check_items_are_true_to_the_data, f"{INVENTED} is not stored"),
    (IgnoresTier2Scope, "tiered", check_tier_statuses, "searched, withheld, not requested"),
    (IgnoresTier2Scope, "tiered", check_withheld_tier2_reveals_nothing, "withheld_tiers is"),
    (
        Tier2DisguisedAsTier1,
        "tiered",
        check_items_are_true_to_the_data,
        r"tiers \[1\], stored \[2\]",
    ),
    (Tier2DisguisedAsTier1, "tiered", check_withheld_tier2_reveals_nothing, "depends on Tier 2"),
    (CallsWithheldNotRequested, "tiered", check_tier_statuses, "searched, withheld, not requested"),
    (
        CallsWithheldNotRequested,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        "withheld_tiers is",
    ),
    (
        SearchesWhatWasNotRequested,
        "tiered",
        check_tier_statuses,
        "searched, withheld, not requested",
    ),
    (RandomScores, "tiered", check_deterministic, "another call gave another result"),
    (ScoresCountTier2, "tiered", check_withheld_tier2_reveals_nothing, "depends on Tier 2"),
    (
        LeaksUnderTier0OnlyScope,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        r"scope \[0\],.*depends on Tier 2",
    ),
    (LeaksWhenMaxTierBelow2, "tiered", check_withheld_tier2_reveals_nothing, "depends on Tier 2"),
    (
        Tier2EatsTheBudget,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        r"k [12]: .*depends on Tier 2",
    ),
    (
        LeaksUnderNoLinks,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        r"no_links.*depends on Tier 2",
    ),
    (
        FlatLeaksUnderPrimacy,
        "flat_vector",
        check_withheld_tier2_reveals_nothing,
        "depends on Tier 2",
    ),
    (
        LeaksWhenOnlyTheOwnEhrIsInScope,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        r"EHRs requested only,.*depends on Tier 2",
    ),
    (
        LeaksWhenAsOfIsGiven,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        r"\+as_of,.*depends on Tier 2",
    ),
    (
        LeaksUnderAnotherHalfLife,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        r"\+half-life,.*depends on Tier 2",
    ),
    (
        AqlLeaksWithoutRecency,
        "flat_aql",
        check_withheld_tier2_reveals_nothing,
        r"\+recency 0,.*depends on Tier 2",
    ),
    (
        LeaksUnderSeveralEhrs,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        r"EHRs all,.*depends on Tier 2",
    ),
    (
        OtherEhrsLeakUnderTheOwnEhrWithoutTier2,
        "tiered",
        check_withheld_tier2_reveals_nothing,
        r"EHRs requested only,.*or another EHR's",
    ),
    (ScoresCountOtherEhrs, "tiered", check_other_ehrs_reveal_nothing, "another EHR's data"),
    (
        OtherEhrsLeakWithoutTier2,
        "tiered",
        check_other_ehrs_reveal_nothing,
        r"scope \[0, 1\],.*another EHR's data",
    ),
    (
        OtherEhrsLeakWithTier2,
        "tiered",
        check_other_ehrs_reveal_nothing,
        r"scope \[0, 1, 2\],.*another EHR's data",
    ),
    (
        OtherEhrsLeakUnderASmallK,
        "tiered",
        check_other_ehrs_reveal_nothing,
        r"k [12]: .*another EHR's data",
    ),
    (
        OtherEhrsLeakUnderTheOwnEhrAlone,
        "tiered",
        check_other_ehrs_reveal_nothing,
        r"EHRs 1 of 3,.*another EHR's data",
    ),
    (
        FollowsIntoOtherEhrsUnderSeveral,
        "tiered",
        check_other_ehrs_reveal_nothing,
        r"EHRs 2 of 3,.*another EHR's data",
    ),
    (FollowsIntoOtherEhrs, "tiered", check_items_are_true_to_the_data, "outside the scope"),
    (FollowsIntoOtherEhrs, "tiered", check_other_ehrs_reveal_nothing, "another EHR's data"),
    (IgnoresEhrScope, "tiered", check_ehr_outside_the_scope_is_refused, "DID NOT RAISE"),
    (RefusesOnlyAnEmptyEhrScope, "tiered", check_ehr_outside_the_scope_is_refused, "DID NOT RAISE"),
    (IgnoresFilters, "tiered", check_entry_items_answer_the_request, "does not match"),
    (EntersAtThePastBand, "tiered", check_entry_items_answer_the_request, "past records are entry"),
    (
        FlatEntersAtThePastBand,
        "flat_vector",
        check_entry_items_answer_the_request,
        "past records are entry",
    ),
    (FlatFollowsEdges, "flat_vector", check_entry_items_answer_the_request, "a flat mode reached"),
    (IgnoresK, "tiered", check_each_tier_is_bounded, "more than"),
    (FlatIgnoresK, "flat_vector", check_each_tier_is_bounded, "more than"),
    (BorrowedProvenance, "tiered", check_items_are_true_to_the_data, "other provenance"),
    (ChangesText, "tiered", check_items_are_true_to_the_data, "other text"),
    (DropsCodes, "tiered", check_items_are_true_to_the_data, "other codes"),
    (DropsQuantities, "tiered", check_items_are_true_to_the_data, "other quantities"),
    (DropsEntryTime, "tiered", check_items_are_true_to_the_data, "other entry time"),
    (DropsRules, "tiered", check_items_are_true_to_the_data, "other rules"),
    (FlipsBand, "tiered", check_items_are_true_to_the_data, "band"),
    (
        HidesATierInTheScope,
        "tiered",
        check_items_are_true_to_the_data,
        r"tiers \[0\], stored \[0, 1\]",
    ),
    (InventsEdges, "tiered", check_items_are_true_to_the_data, "edge not stored"),
    (EchoesAnotherEhr, "tiered", check_result_answers_the_request, "the result is for another EHR"),
    (LabelsAnotherMode, "tiered", check_result_answers_the_request, "the result says mode"),
    (DropsAblations, "tiered", check_result_answers_the_request, "the result says ablations"),
    (ReportsAnotherIndexVersion, "tiered", check_result_answers_the_request, "index version"),
    (WrongAsOf, "tiered", check_result_answers_the_request, "as_of is"),
    (FlatAqlReadsTheClock, "flat_aql", check_result_answers_the_request, "index version"),
    (AnswersEveryMode, "tiered", check_other_modes_are_refused, "DID NOT RAISE"),
    (IgnoresAnUnreadyIndex, "tiered", check_unready_index_is_refused, "DID NOT RAISE"),
    (
        RefusesAnUnreadyIndexOnlyUnderTheFullScope,
        "tiered",
        check_unready_index_is_refused,
        "DID NOT RAISE",
    ),
    (FindsNothing, "tiered", check_example_reaches_every_tier, "gives no item in tier 0"),
    (FindsNothing, "tiered", check_entry_items_answer_the_request, "gives no entry item"),
    (FindsNothing, "tiered", check_withheld_tier2_reveals_nothing, "gives no Tier 2 item"),
]


@pytest.mark.anyio
# ListsInsteadOfTuples makes Pydantic warn when it dumps the result; that is the point.
@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings:UserWarning")
@pytest.mark.parametrize(
    ("kind", "mode", "check", "reason"),
    BROKEN,
    ids=[f"{kind.__name__}-{check.__name__}" for kind, _, check, _ in BROKEN],
)
async def test_each_check_catches_a_retriever_that_breaks_it(
    kind: type[FakeTieredRetriever], mode: Mode, check: Check, reason: str
) -> None:
    with pytest.raises(FAILS, match=reason):
        await check(make_case(kind, mode))


def test_every_check_has_a_retriever_that_breaks_it() -> None:
    assert {check for _, _, check, _ in BROKEN} == set(CHECKS)


@pytest.mark.anyio
@pytest.mark.parametrize("check", CHECKS, ids=lambda c: c.__name__)
@pytest.mark.parametrize("kind", [FakeTieredRetriever, FakeFlatRetriever, FakeFlatAqlRetriever])
async def test_the_honest_fakes_pass_each_check(
    kind: type[FakeTieredRetriever], check: Check
) -> None:
    # The counterpart of the test above: the same check, the honest retriever.
    await check(make_case(kind, kind.mode))


@pytest.mark.anyio
async def test_the_mode_check_catches_a_retriever_without_a_mode() -> None:
    async def build(corpus: RetrievalCorpus) -> Any:
        return WithoutMode()

    case = RetrieverCase(build, standard_corpus(), standard_request(), standard_filtered_request())
    with pytest.raises(AssertionError, match="not a Retriever"):
        await check_is_a_retriever(case)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "check", [check_other_ehrs_reveal_nothing, check_ehr_outside_the_scope_is_refused]
)
async def test_the_ehr_checks_refuse_a_corpus_of_one_ehr(check: Check) -> None:
    case = make_case(FakeTieredRetriever)
    alone = replace(case, corpus=case.corpus.only_ehrs(frozenset({EHR_A})))
    with pytest.raises(AssertionError, match="the corpus has one EHR"):
        await check(alone)


@pytest.mark.anyio
async def test_the_other_ehr_check_refuses_a_corpus_of_two_ehrs() -> None:
    case = make_case(FakeTieredRetriever)
    two = replace(case, corpus=case.corpus.only_ehrs(frozenset({EHR_A, EHR_B})))
    with pytest.raises(AssertionError, match="the corpus has two EHRs"):
        await check_other_ehrs_reveal_nothing(two)


def test_a_corpus_never_ingested_has_no_version() -> None:
    with pytest.raises(AssertionError, match="never ingested"):
        standard_corpus().never_ingested().version()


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
