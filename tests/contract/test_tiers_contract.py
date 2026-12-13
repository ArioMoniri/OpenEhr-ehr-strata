"""Contract tests for tier assignment (issue 7, SPEC sections 6 and 7, ADR-0013).

Criterion 1: field names and types of ``TierAssignment`` are pinned.
Criterion 4: the models round-trip through JSON without loss.
"""

from __future__ import annotations

import json
import pickle
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Literal, get_args

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from ehr_strata.contracts import Band, OverrideRef, Tier, TierAssignment, combine_bands

pytestmark = pytest.mark.contract

AS_OF = datetime(2026, 12, 1, tzinfo=UTC)

EXPECTED_FIELDS: dict[type[BaseModel], dict[str, Any]] = {
    OverrideRef: {
        "override_id": str,
        "author": str,
        "time": datetime,
        "reason": str,
    },
    TierAssignment: {
        "record_id": str,
        "tiers": frozenset[Literal[0, 1, 2]],
        "band": Literal["current", "past"] | None,
        "rules_fired": tuple[str, ...],
        "rules_version": str,
        "as_of": datetime,
        "override": OverrideRef | None,
    },
}


def override_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "override_id": "ovr-0001",
        "author": "clinician-01",
        "time": datetime(2026, 11, 30, 14, 0, tzinfo=UTC),
        "reason": "Managed as a long-term condition.",
    }
    return base | changes


def assignment_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "record_id": "a" * 64,
        "tiers": frozenset({0, 1}),
        "band": "current",
        "rules_fired": ("T0-ACTIVE-PROBLEM", "T1-CHRONIC-COURSE"),
        "rules_version": "0.1",
        "as_of": AS_OF,
        "override": None,
    }
    return base | changes


# --- Criterion 1: pinned names and types -----------------------------------


def test_tier_and_band_aliases_are_pinned() -> None:
    assert get_args(Tier) == (0, 1, 2)
    assert get_args(Band) == ("current", "past")


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_field_names_and_types_are_pinned(model: type[BaseModel]) -> None:
    actual = {name: field.annotation for name, field in model.model_fields.items()}
    assert actual == EXPECTED_FIELDS[model]
    assert list(model.model_fields) == list(EXPECTED_FIELDS[model])


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_every_field_is_required(model: type[BaseModel]) -> None:
    optional = [name for name, field in model.model_fields.items() if not field.is_required()]
    assert optional == []


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_models_are_frozen_and_forbid_unknown_fields(model: type[BaseModel]) -> None:
    assert model.model_config.get("frozen") is True
    assert model.model_config.get("extra") == "forbid"


@pytest.mark.parametrize(
    ("model", "kwargs"),
    [(OverrideRef, override_kwargs()), (TierAssignment, assignment_kwargs())],
    ids=lambda v: v.__name__ if isinstance(v, type) else "",
)
def test_unknown_field_is_rejected(model: type[BaseModel], kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match=r"extra_forbidden|Extra inputs"):
        model(**kwargs, surprise="x")


def test_frozen_assignment_rejects_assignment() -> None:
    assignment = TierAssignment(**assignment_kwargs())
    with pytest.raises(ValidationError, match="frozen"):
        assignment.band = "past"  # type: ignore[misc]


def test_membership_is_a_set() -> None:
    # SPEC section 6: an acute flare of a chronic disease is in {0, 1}.
    assignment = TierAssignment(**assignment_kwargs(tiers=[1, 0, 1]))
    assert assignment.tiers == frozenset({0, 1})
    assert isinstance(assignment.tiers, frozenset)


@pytest.mark.parametrize("tiers", [{3}, {-1}, {0, 4}, {"0"}, {True}, {1.5}])
def test_tiers_outside_the_model_are_rejected(tiers: set[object]) -> None:
    with pytest.raises(ValidationError):
        TierAssignment(**assignment_kwargs(tiers=tiers, band=None))


def as_list(tiers: Iterable[object]) -> object:
    return list(tiers)


def as_generator(tiers: Iterable[object]) -> object:
    return (tier for tier in tiers)


def as_dict_keys(tiers: Iterable[object]) -> object:
    return dict.fromkeys(tiers).keys()


def as_iterator(tiers: Iterable[object]) -> object:
    return iter(list(tiers))


CONTAINERS = [as_list, tuple, set, frozenset, as_generator, as_dict_keys, as_iterator]


@pytest.mark.parametrize("container", CONTAINERS, ids=lambda f: f.__name__)
@pytest.mark.parametrize("bad", [True, False, 1.5, 0.5, "1", None, 3])
def test_tiers_reject_non_tier_members_in_any_container(
    container: Callable[[Iterable[object]], object], bad: object
) -> None:
    with pytest.raises(ValidationError) as excinfo:
        # 2 as the companion: a set would merge True into 1 and False into 0.
        TierAssignment(**assignment_kwargs(tiers=container([2, bad]), band=None))
    assert {error["loc"][0] for error in excinfo.value.errors()} == {"tiers"}


@pytest.mark.parametrize("container", CONTAINERS, ids=lambda f: f.__name__)
def test_tiers_accept_any_iterable_of_tiers(
    container: Callable[[Iterable[object]], object],
) -> None:
    assignment = TierAssignment(**assignment_kwargs(tiers=container([2, 0, 1])))
    assert assignment.tiers == frozenset({0, 1, 2})
    assert all(type(tier) is int for tier in assignment.tiers)


def test_integral_float_tier_becomes_an_integer() -> None:
    assignment = TierAssignment(**assignment_kwargs(tiers=[1.0], band=None))
    assert assignment.tiers == frozenset({1})
    assert all(type(tier) is int for tier in assignment.tiers)


@pytest.mark.parametrize("tiers", ["01", b"\x00", {0: "x"}, 0, None])
def test_tiers_must_be_a_collection_of_tiers(tiers: object) -> None:
    with pytest.raises(ValidationError):
        TierAssignment(**assignment_kwargs(tiers=tiers))


def test_assignment_is_hashable_and_picklable() -> None:
    first = TierAssignment(**assignment_kwargs())
    second = TierAssignment(**assignment_kwargs(tiers=[1, 0]))
    assert hash(first) == hash(second)
    assert {first, second} == {first}
    assert pickle.loads(pickle.dumps(first)) == first


# --- Combining the bands of the tier 0 rules that fired --------------------


def test_combine_bands_of_nothing_is_none() -> None:
    assert combine_bands([]) is None
    assert combine_bands(()) is None
    assert combine_bands(iter(())) is None


@pytest.mark.parametrize(
    ("bands", "expected"),
    [
        (["current"], "current"),
        (["past"], "past"),
        (["past", "past"], "past"),
        (["past", "current"], "current"),
        (["current", "past"], "current"),
        (["past", "past", "current", "past"], "current"),
    ],
)
def test_combine_bands_current_wins(bands: list[Band], expected: Band) -> None:
    assert combine_bands(bands) == expected
    assert combine_bands(band for band in bands) == expected
    assert combine_bands(set(bands)) == expected


@pytest.mark.parametrize("bands", [["recent"], ["current", "CURRENT"], [None], ["past", 0]])
def test_combine_bands_rejects_unknown_bands(bands: list[Any]) -> None:
    with pytest.raises(ValueError, match="band"):
        combine_bands(bands)


@pytest.mark.property
@given(st.data())
def test_combine_bands_is_order_independent(data: st.DataObject) -> None:
    bands: list[Band] = data.draw(st.lists(st.sampled_from(["current", "past"]), max_size=8))
    shuffled = data.draw(st.permutations(bands))
    result = combine_bands(bands)
    assert combine_bands(shuffled) == result
    assert combine_bands(reversed(bands)) == result
    # Depends only on which bands occur, not on how often.
    assert combine_bands(set(bands)) == result
    assert result == (None if not bands else "current" if "current" in bands else "past")


@pytest.mark.property
@given(
    st.lists(st.sampled_from(["current", "past"]), max_size=5),
    st.lists(st.sampled_from(["current", "past"]), max_size=5),
)
def test_combine_bands_can_be_applied_in_stages(left: list[Band], right: list[Band]) -> None:
    staged = [band for band in (combine_bands(left), combine_bands(right)) if band is not None]
    assert combine_bands(staged) == combine_bands(left + right)


def test_combined_band_fits_the_assignment_rule() -> None:
    # With tier 0 rules fired there is a band; with none there is no band.
    TierAssignment(**assignment_kwargs(tiers={0}, band=combine_bands(["past", "current"])))
    TierAssignment(**assignment_kwargs(tiers={1}, band=combine_bands([])))


# --- Band is set if and only if tier 0 is a member (ADR-0013) --------------


@pytest.mark.parametrize("tiers", [{0}, {0, 1}, {0, 2}, {0, 1, 2}])
@pytest.mark.parametrize("band", ["current", "past"])
def test_tier_zero_carries_a_band(tiers: set[int], band: str) -> None:
    assert TierAssignment(**assignment_kwargs(tiers=tiers, band=band)).band == band


@pytest.mark.parametrize("tiers", [{0}, {0, 1}, {0, 2}, {0, 1, 2}])
def test_tier_zero_without_band_is_rejected(tiers: set[int]) -> None:
    with pytest.raises(ValidationError, match="band"):
        TierAssignment(**assignment_kwargs(tiers=tiers, band=None))


@pytest.mark.parametrize("tiers", [set(), {1}, {2}, {1, 2}])
@pytest.mark.parametrize("band", ["current", "past"])
def test_band_without_tier_zero_is_rejected(tiers: set[int], band: str) -> None:
    with pytest.raises(ValidationError, match="band"):
        TierAssignment(**assignment_kwargs(tiers=tiers, band=band))


def test_unknown_band_is_rejected() -> None:
    with pytest.raises(ValidationError):
        TierAssignment(**assignment_kwargs(band="recent"))


# --- rules_fired -----------------------------------------------------------


def test_assigned_record_must_name_the_rules_that_fired() -> None:
    with pytest.raises(ValidationError, match="rules_fired"):
        TierAssignment(**assignment_kwargs(rules_fired=()))


def test_unassigned_record_may_have_no_rule() -> None:
    assignment = TierAssignment(**assignment_kwargs(tiers=frozenset(), band=None, rules_fired=()))
    assert assignment.tiers == frozenset()
    assert assignment.rules_fired == ()


def test_unassigned_record_can_carry_the_rule_that_decided_it() -> None:
    # SPEC section 6: an unknown archetype is "Tier 0 if recent, otherwise
    # unassigned and reported". The report needs the rule that said so (I5).
    assignment = TierAssignment(
        **assignment_kwargs(tiers=frozenset(), band=None, rules_fired=("UNKNOWN-ARCHETYPE-OLD",))
    )
    assert assignment.tiers == frozenset()
    assert assignment.rules_fired == ("UNKNOWN-ARCHETYPE-OLD",)


def test_override_alone_can_justify_an_assignment() -> None:
    override = OverrideRef(**override_kwargs())
    assignment = TierAssignment(
        **assignment_kwargs(tiers={1}, band=None, rules_fired=(), override=override)
    )
    assert assignment.override == override
    assert assignment.rules_fired == ()


def test_override_can_unassign_a_record() -> None:
    override = OverrideRef(**override_kwargs())
    assignment = TierAssignment(
        **assignment_kwargs(
            tiers=set(), band=None, rules_fired=("T1-PERSISTENT",), override=override
        )
    )
    assert assignment.tiers == frozenset()


@pytest.mark.parametrize("rule_id", ["", "t0-lowercase", "0-LEADING-DIGIT", "HAS SPACE", "T0\n"])
def test_rules_fired_entries_have_the_rule_id_shape(rule_id: str) -> None:
    with pytest.raises(ValidationError, match="rules_fired"):
        TierAssignment(**assignment_kwargs(rules_fired=(rule_id,)))


def test_rules_fired_has_no_duplicates() -> None:
    with pytest.raises(ValidationError, match="rules_fired"):
        TierAssignment(**assignment_kwargs(rules_fired=("T0-A", "T0-A")))


def test_rules_fired_keeps_its_order() -> None:
    fired = ("T1-B", "T0-A", "T2_C9")
    assert TierAssignment(**assignment_kwargs(rules_fired=fired)).rules_fired == fired


# --- Other rules -----------------------------------------------------------


def test_as_of_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        TierAssignment(**assignment_kwargs(as_of=datetime(2026, 12, 1)))


def test_override_time_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        OverrideRef(**override_kwargs(time=datetime(2026, 12, 1)))


@pytest.mark.parametrize("field", ["record_id", "rules_version"])
def test_assignment_identifiers_cannot_be_empty(field: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        TierAssignment(**assignment_kwargs(**{field: ""}))
    assert [e["loc"] for e in excinfo.value.errors()] == [(field,)]


@pytest.mark.parametrize("field", ["override_id", "author", "reason"])
def test_override_fields_cannot_be_empty(field: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        OverrideRef(**override_kwargs(**{field: ""}))
    assert [e["loc"] for e in excinfo.value.errors()] == [(field,)]


# --- Criterion 4: JSON round trip without loss -----------------------------

NAME = st.text(min_size=1, max_size=40)
RULE_ID = st.from_regex(r"[A-Z][A-Z0-9_-]{0,20}", fullmatch=True)
AWARE = st.datetimes(
    min_value=datetime(1900, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.sampled_from([UTC, timezone(timedelta(hours=-9, minutes=-30))]),
)
override_strategy = st.builds(OverrideRef, override_id=NAME, author=NAME, time=AWARE, reason=NAME)


@st.composite
def assignment_strategy(draw: st.DrawFn) -> TierAssignment:
    tiers = draw(st.frozensets(st.sampled_from([0, 1, 2])))
    override = draw(st.none() | override_strategy)
    needs_rule = bool(tiers) and override is None
    return TierAssignment(
        record_id=draw(NAME),
        tiers=tiers,
        band=draw(st.sampled_from(["current", "past"])) if 0 in tiers else None,
        rules_fired=tuple(
            draw(st.lists(RULE_ID, min_size=1 if needs_rule else 0, max_size=4, unique=True))
        ),
        rules_version=draw(NAME),
        as_of=draw(AWARE),
        override=override,
    )


def assert_round_trips(instance: BaseModel) -> None:
    model = type(instance)
    payload = instance.model_dump_json()
    restored = model.model_validate_json(payload)
    assert restored == instance
    assert model.model_validate(instance.model_dump(mode="json")) == instance


@pytest.mark.property
@given(override_strategy)
def test_override_ref_round_trips_through_json(override: OverrideRef) -> None:
    assert_round_trips(override)


@pytest.mark.property
@given(assignment_strategy())
def test_tier_assignment_round_trips_through_json(assignment: TierAssignment) -> None:
    assert_round_trips(assignment)
    restored = TierAssignment.model_validate_json(assignment.model_dump_json())
    assert isinstance(restored.tiers, frozenset)
    assert restored.rules_fired == assignment.rules_fired


def test_tiers_serialise_in_ascending_order() -> None:
    # A frozenset of small integers happens to iterate in ascending order in
    # CPython, so a validated model cannot show whether the serialiser sorts.
    # model_construct skips validation and lets an ordered container through.
    assignment = TierAssignment.model_construct(**assignment_kwargs(tiers=(2, 0, 1)))
    assert assignment.model_dump(mode="json")["tiers"] == [0, 1, 2]
    assert json.loads(assignment.model_dump_json())["tiers"] == [0, 1, 2]


def test_unassigned_serialises_as_an_empty_list() -> None:
    assignment = TierAssignment(**assignment_kwargs(tiers=(), band=None, rules_fired=()))
    assert json.loads(assignment.model_dump_json())["tiers"] == []
