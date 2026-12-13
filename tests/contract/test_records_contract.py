"""Contract tests for the canonical record models (issue 7, SPEC section 7).

Criterion 1: field names and types of ``Provenance``, ``Coded``, ``Quantity``
and ``CanonicalRecord`` are pinned (``TierAssignment`` is pinned in
``test_tiers_contract.py``).
Criterion 2: ``Provenance`` cannot be constructed without ``composition_uid``
and ``entry_path``.
Criterion 4: the models round-trip through JSON without loss.
"""

from __future__ import annotations

import copy
import math
import pickle
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from ehr_strata.contracts import CanonicalRecord, Coded, Provenance, Quantity, RmLink

pytestmark = pytest.mark.contract

EHR_ID = UUID("7d44b88c-4199-4bad-97dc-d78268e01398")
COMPOSITION_UID = "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1"
ENTRY_PATH = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]"
COMMITTED = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
# Cluster archetypes of the CKM mirror (commit 1801d13) that sit inside entries.
QUALIFIER_CLUSTER = "openEHR-EHR-CLUSTER.problem_qualifier.v2"
ANALYTE_CLUSTER = "openEHR-EHR-CLUSTER.laboratory_test_analyte.v1"
VARIANT_CLUSTER = "openEHR-EHR-CLUSTER.genomic_variant_result.v1"

# The expected annotations are written out here on purpose: they are the text
# of docs/SPEC.md section 7, so any drift in the models fails these tests.
EXPECTED_FIELDS: dict[type[BaseModel], dict[str, Any]] = {
    Provenance: {
        "ehr_id": UUID,
        "composition_uid": str,
        "entry_path": str,
        "template_id": str,
        "archetype_node_id": str,
        "time_committed": datetime,
    },
    Coded: {
        "terminology": str,
        "code": str,
        "display": str | None,
        "path": str,
    },
    Quantity: {
        "name": str,
        "code": Coded | None,
        "magnitude": float,
        "units": str,
        "path": str,
    },
    RmLink: {
        "meaning": str,
        "type": str,
        "target": str,
    },
    CanonicalRecord: {
        "record_id": str,
        "provenance": Provenance,
        "rm_type": Literal["OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"],
        "composition_category": Literal["event", "persistent", "episodic"],
        "composition_start": datetime | None,
        "entry_time": datetime | None,
        "subject_is_relative": bool,
        "relationship": Coded | None,
        "name": str,
        "codes": tuple[Coded, ...],
        "quantities": tuple[Quantity, ...],
        "text_items": tuple[tuple[str, str], ...],
        "qualifiers": Mapping[str, str],
        "contained_archetypes": tuple[str, ...],
        "links": tuple[RmLink, ...],
        "folder_paths": tuple[str, ...],
    },
}


def provenance_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ehr_id": EHR_ID,
        "composition_uid": COMPOSITION_UID,
        "entry_path": ENTRY_PATH,
        "template_id": "ehr_strata.problem_list.v0",
        "archetype_node_id": "openEHR-EHR-EVALUATION.problem_diagnosis.v1",
        "time_committed": COMMITTED,
    }
    return base | changes


def coded_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "terminology": "SNOMED-CT",
        "code": "44054006",
        "display": None,
        "path": "/data[at0001]/items[at0002]/value",
    }
    return base | changes


def quantity_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "Systolic",
        "code": None,
        "magnitude": 128.0,
        "units": "mm[Hg]",
        "path": "/data[at0001]/events[at0006]/data[at0003]/items[at0004]/value",
    }
    return base | changes


def record_kwargs(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "record_id": "a" * 64,
        "provenance": Provenance(**provenance_kwargs()),
        "rm_type": "EVALUATION",
        "composition_category": "persistent",
        "composition_start": None,
        "entry_time": datetime(2026, 11, 30, 8, 0, tzinfo=UTC),
        "subject_is_relative": False,
        "relationship": None,
        "name": "Problem/Diagnosis",
        "codes": (Coded(**coded_kwargs()),),
        "quantities": (Quantity(**quantity_kwargs()),),
        "text_items": (("Comment", "synthetic"),),
        "qualifiers": {"course_label": "at0094", "active": "at0026"},
        "contained_archetypes": (QUALIFIER_CLUSTER,),
        "links": (
            RmLink(
                meaning="problem",
                type="issue",
                target=f"ehr:compositions/{COMPOSITION_UID}",
            ),
        ),
        "folder_paths": ("episodes/2026-11",),
    }
    return base | changes


# --- Criterion 1: pinned field names and types -----------------------------


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_field_names_and_types_are_pinned(model: type[BaseModel]) -> None:
    actual = {name: field.annotation for name, field in model.model_fields.items()}
    assert actual == EXPECTED_FIELDS[model]
    # Order is part of the contract too: it is the order of SPEC section 7.
    assert list(model.model_fields) == list(EXPECTED_FIELDS[model])


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_every_field_is_required(model: type[BaseModel]) -> None:
    optional = [name for name, field in model.model_fields.items() if not field.is_required()]
    assert optional == []


@pytest.mark.parametrize("model", list(EXPECTED_FIELDS), ids=lambda m: m.__name__)
def test_models_are_frozen_and_forbid_unknown_fields(model: type[BaseModel]) -> None:
    assert model.model_config.get("frozen") is True
    assert model.model_config.get("extra") == "forbid"


def test_frozen_model_rejects_assignment() -> None:
    coded = Coded(**coded_kwargs())
    with pytest.raises(ValidationError, match="frozen"):
        coded.code = "73211009"  # type: ignore[misc]


def test_qualifiers_cannot_be_mutated_in_place() -> None:
    record = CanonicalRecord(**record_kwargs())
    with pytest.raises(TypeError):
        record.qualifiers["active"] = "at0027"  # type: ignore[index]
    assert record.qualifiers == {"course_label": "at0094", "active": "at0026"}


# --- Records are values: picklable, copyable, hashable ----------------------


def test_record_survives_pickle() -> None:
    record = CanonicalRecord(**record_kwargs())
    restored = pickle.loads(pickle.dumps(record))
    assert restored == record
    assert restored.qualifiers == {"course_label": "at0094", "active": "at0026"}
    with pytest.raises(TypeError):
        restored.qualifiers["active"] = "at0027"


def test_record_can_be_deep_copied() -> None:
    record = CanonicalRecord(**record_kwargs())
    for clone in (copy.deepcopy(record), record.model_copy(deep=True), copy.copy(record)):
        assert clone == record
        assert clone.qualifiers == record.qualifiers
        with pytest.raises(TypeError):
            clone.qualifiers["active"] = "at0027"


def test_record_hash_is_stable_and_equal_for_equal_records() -> None:
    first = CanonicalRecord(**record_kwargs())
    # Same content, qualifiers given in another order.
    second = CanonicalRecord(
        **record_kwargs(qualifiers={"active": "at0026", "course_label": "at0094"})
    )
    assert first == second
    assert hash(first) == hash(first)
    assert hash(first) == hash(second)
    assert hash(pickle.loads(pickle.dumps(first))) == hash(first)
    assert hash(copy.deepcopy(first)) == hash(first)


def test_records_can_be_members_of_a_set() -> None:
    first = CanonicalRecord(**record_kwargs())
    same = CanonicalRecord(**record_kwargs())
    other = CanonicalRecord(**record_kwargs(qualifiers={"active": "at0027"}))
    assert first != other
    assert {first, same, other} == {first, other}
    assert len({first, same, other}) == 2
    assert {first: "x"}[same] == "x"


def test_qualifiers_behave_as_a_read_only_mapping() -> None:
    qualifiers = CanonicalRecord(**record_kwargs()).qualifiers
    assert isinstance(qualifiers, Mapping)
    assert len(qualifiers) == 2
    assert list(qualifiers) == ["course_label", "active"]
    assert qualifiers["active"] == "at0026"
    assert qualifiers.get("missing") is None
    assert "active" in qualifiers
    assert qualifiers != {"active": "at0026"}
    assert qualifiers != [("course_label", "at0094"), ("active", "at0026")]
    assert "at0094" in repr(qualifiers)
    with pytest.raises(TypeError):
        del qualifiers["active"]  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        qualifiers.extra = 1  # type: ignore[attr-defined]


def test_qualifiers_do_not_alias_the_input() -> None:
    source = {"active": "at0026"}
    record = CanonicalRecord(**record_kwargs(qualifiers=source))
    source["active"] = "at0027"
    assert record.qualifiers == {"active": "at0026"}
    assert record.model_dump()["qualifiers"] == {"active": "at0026"}
    assert type(record.model_dump()["qualifiers"]) is dict


@pytest.mark.parametrize(
    ("model", "kwargs"),
    [
        (Provenance, provenance_kwargs()),
        (Coded, coded_kwargs()),
        (Quantity, quantity_kwargs()),
        (RmLink, {"meaning": "problem", "type": "issue", "target": "ehr:compositions/x"}),
        (CanonicalRecord, record_kwargs()),
    ],
    ids=lambda v: v.__name__ if isinstance(v, type) else "",
)
def test_unknown_field_is_rejected(model: type[BaseModel], kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match=r"extra_forbidden|Extra inputs"):
        model(**kwargs, surprise="x")


# --- Criterion 2: provenance is mandatory (invariant I2) -------------------


@pytest.mark.parametrize("missing", ["composition_uid", "entry_path"])
def test_provenance_cannot_be_constructed_without(missing: str) -> None:
    kwargs = provenance_kwargs()
    del kwargs[missing]
    with pytest.raises(ValidationError) as excinfo:
        Provenance(**kwargs)
    assert [(e["loc"], e["type"]) for e in excinfo.value.errors()] == [((missing,), "missing")]


@pytest.mark.parametrize("field", ["composition_uid", "entry_path"])
@pytest.mark.parametrize("value", ["", None])
def test_provenance_rejects_empty_or_null(field: str, value: object) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Provenance(**provenance_kwargs(**{field: value}))
    assert [e["loc"] for e in excinfo.value.errors()] == [(field,)]


@pytest.mark.parametrize(
    "uid",
    [
        COMPOSITION_UID,
        "8849182C-82AD-4088-A07F-48EAD4180515::ehrbase-node-1::12",
        # VERSION_TREE_ID with a branch: trunk.branch_number.branch_version
        "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::2.1.3",
        # A system id may contain single colons, for example host and port.
        "8849182c-82ad-4088-a07f-48ead4180515::host:8080::1",
        "8849182c-82ad-4088-a07f-48ead4180515::urn:oid:1.2.3::4",
    ],
)
def test_composition_uid_accepts_object_version_id(uid: str) -> None:
    assert Provenance(**provenance_kwargs(composition_uid=uid)).composition_uid == uid


@pytest.mark.parametrize(
    "uid",
    [
        "8849182c-82ad-4088-a07f-48ead4180515",  # versioned object id only
        "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org",  # no version
        "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::",
        "8849182c-82ad-4088-a07f-48ead4180515::::1",  # empty system id
        "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::0",
        "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::latest",
        "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1.2",
        "not-a-uuid::local.ehrbase.org::1",
        " 8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1",
        "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1\n",
        "8849182c-82ad-4088-a07f-48ead4180515::local ehrbase::1",
        "8849182c-82ad-4088-a07f-48ead4180515::host\t8080::1",
        "8849182c-82ad-4088-a07f-48ead4180515::a::b::1",  # system id contains "::"
        "8849182c-82ad-4088-a07f-48ead4180515:::host::1",
        "8849182c-82ad-4088-a07f-48ead4180515::host:::1",
        "8849182c-82ad-4088-a07f-48ead4180515::host:8080",
    ],
)
def test_composition_uid_rejects_other_shapes(uid: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Provenance(**provenance_kwargs(composition_uid=uid))
    assert [e["loc"] for e in excinfo.value.errors()] == [("composition_uid",)]


@pytest.mark.parametrize("field", ["template_id", "archetype_node_id"])
def test_provenance_rejects_empty_identifiers(field: str) -> None:
    with pytest.raises(ValidationError):
        Provenance(**provenance_kwargs(**{field: ""}))


# --- Datetimes must be timezone-aware --------------------------------------


def test_provenance_rejects_naive_time_committed() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        Provenance(**provenance_kwargs(time_committed=datetime(2026, 12, 1, 9, 30)))


@pytest.mark.parametrize("field", ["composition_start", "entry_time"])
def test_record_rejects_naive_datetimes(field: str) -> None:
    with pytest.raises(ValidationError, match="timezone"):
        CanonicalRecord(**record_kwargs(**{field: datetime(2026, 12, 1, 9, 30)}))


@pytest.mark.parametrize("field", ["composition_start", "entry_time"])
def test_record_accepts_missing_times_as_none(field: str) -> None:
    assert getattr(CanonicalRecord(**record_kwargs(**{field: None})), field) is None


def test_naive_datetime_in_json_is_rejected() -> None:
    payload = Provenance(**provenance_kwargs()).model_dump_json()
    naive = payload.replace("2026-12-01T09:30:00Z", "2026-12-01T09:30:00")
    assert naive != payload
    with pytest.raises(ValidationError, match="timezone"):
        Provenance.model_validate_json(naive)


# --- Numbers stay numbers (CLAUDE.md rule 5, invariant I3) -----------------


@pytest.mark.parametrize("magnitude", [math.nan, math.inf, -math.inf])
def test_quantity_rejects_non_finite_magnitude(magnitude: float) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Quantity(**quantity_kwargs(magnitude=magnitude))
    assert [e["loc"] for e in excinfo.value.errors()] == [("magnitude",)]


@pytest.mark.parametrize("magnitude", ["128", "128.0", True, None])
def test_quantity_rejects_non_numeric_magnitude(magnitude: object) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Quantity(**quantity_kwargs(magnitude=magnitude))
    assert [e["loc"] for e in excinfo.value.errors()] == [("magnitude",)]


@pytest.mark.parametrize("magnitude", [0, -3, 128, 5.5, -0.25, 1e-300])
def test_quantity_magnitude_is_a_float(magnitude: float) -> None:
    quantity = Quantity(**quantity_kwargs(magnitude=magnitude))
    assert type(quantity.magnitude) is float
    assert quantity.magnitude == magnitude


def test_quantity_json_carries_a_number_not_a_string() -> None:
    dumped = Quantity(**quantity_kwargs(magnitude=5.5)).model_dump(mode="json")
    assert dumped["magnitude"] == 5.5
    assert type(dumped["magnitude"]) is float
    with pytest.raises(ValidationError):
        Quantity.model_validate_json(
            Quantity(**quantity_kwargs(magnitude=5.5)).model_dump_json().replace("5.5", '"5.5"')
        )


# --- Other record rules ----------------------------------------------------


@pytest.mark.parametrize(
    ("model", "kwargs", "field"),
    [
        (Coded, coded_kwargs(), "terminology"),
        (Coded, coded_kwargs(), "code"),
        (Coded, coded_kwargs(), "path"),
        (Quantity, quantity_kwargs(), "name"),
        (Quantity, quantity_kwargs(), "path"),
        (RmLink, {"meaning": "problem", "type": "issue", "target": "ehr:x"}, "target"),
        (CanonicalRecord, record_kwargs(), "record_id"),
        (CanonicalRecord, record_kwargs(), "name"),
    ],
    ids=lambda v: v.__name__ if isinstance(v, type) else (v if isinstance(v, str) else ""),
)
def test_identifying_strings_cannot_be_empty(
    model: type[BaseModel], kwargs: dict[str, Any], field: str
) -> None:
    with pytest.raises(ValidationError) as excinfo:
        model(**(kwargs | {field: ""}))
    assert [e["loc"] for e in excinfo.value.errors()] == [(field,)]


def test_dimensionless_quantity_may_have_empty_units() -> None:
    # UCUM writes the unity unit as "1"; openEHR DV_QUANTITY also allows "".
    assert Quantity(**quantity_kwargs(units="")).units == ""


@pytest.mark.parametrize("rm_type", ["CLUSTER", "SECTION", "observation", ""])
def test_record_rejects_rm_types_that_are_not_entries(rm_type: str) -> None:
    with pytest.raises(ValidationError):
        CanonicalRecord(**record_kwargs(rm_type=rm_type))


def test_record_rejects_unknown_composition_category() -> None:
    with pytest.raises(ValidationError):
        CanonicalRecord(**record_kwargs(composition_category="report"))


def test_relationship_requires_a_relative_subject() -> None:
    relationship = Coded(**coded_kwargs(path="/subject/relationship"))
    with pytest.raises(ValidationError, match="subject_is_relative"):
        CanonicalRecord(**record_kwargs(subject_is_relative=False, relationship=relationship))
    record = CanonicalRecord(**record_kwargs(subject_is_relative=True, relationship=relationship))
    assert record.relationship == relationship


# --- contained_archetypes (ADR-0015, amendment of 2026-12-13) ---------------


def test_contained_archetypes_is_required_and_may_be_empty() -> None:
    kwargs = record_kwargs()
    del kwargs["contained_archetypes"]
    with pytest.raises(ValidationError, match="contained_archetypes"):
        CanonicalRecord(**kwargs)
    assert CanonicalRecord(**record_kwargs(contained_archetypes=())).contained_archetypes == ()


def test_contained_archetypes_are_sorted_and_distinct() -> None:
    # The field is a set written as a tuple: the order in which the flattener
    # walks an entry, and how often an archetype occurs in it, are not data.
    record = CanonicalRecord(
        **record_kwargs(
            contained_archetypes=(
                VARIANT_CLUSTER,
                ANALYTE_CLUSTER,
                VARIANT_CLUSTER,
                ANALYTE_CLUSTER,
            )
        )
    )
    # In code-point order: "genomic..." before "laboratory...".
    assert record.contained_archetypes == (VARIANT_CLUSTER, ANALYTE_CLUSTER)
    assert isinstance(record.contained_archetypes, tuple)


def test_records_are_equal_whatever_the_order_of_contained_archetypes() -> None:
    one = CanonicalRecord(**record_kwargs(contained_archetypes=(ANALYTE_CLUSTER, VARIANT_CLUSTER)))
    two = CanonicalRecord(**record_kwargs(contained_archetypes=[VARIANT_CLUSTER, ANALYTE_CLUSTER]))
    assert one == two
    assert hash(one) == hash(two)
    assert one.model_dump_json() == two.model_dump_json()


@pytest.mark.parametrize(
    "value",
    [None, VARIANT_CLUSTER, ("",), (VARIANT_CLUSTER, ""), (7,), ((VARIANT_CLUSTER,),), {"a": "b"}],
    ids=repr,
)
def test_contained_archetypes_rejects_what_is_not_a_sequence_of_ids(value: object) -> None:
    # A bare string in particular: it must not be read as its characters.
    with pytest.raises(ValidationError, match="contained_archetypes"):
        CanonicalRecord(**record_kwargs(contained_archetypes=value))


def test_contained_archetypes_cannot_be_changed_after_construction() -> None:
    record = CanonicalRecord(**record_kwargs())
    with pytest.raises(ValidationError):
        record.contained_archetypes = ()  # type: ignore[misc]
    assert record.contained_archetypes == (QUALIFIER_CLUSTER,)


@pytest.mark.property
@given(st.lists(st.text(min_size=1, max_size=20), max_size=6))
def test_contained_archetypes_normalisation_is_idempotent(ids: list[str]) -> None:
    record = CanonicalRecord(**record_kwargs(contained_archetypes=ids))
    assert record.contained_archetypes == tuple(sorted(set(ids)))
    again = CanonicalRecord(**record_kwargs(contained_archetypes=record.contained_archetypes))
    assert again == record


def test_record_carries_provenance_with_uid_and_path() -> None:
    record = CanonicalRecord(**record_kwargs())
    assert record.provenance.composition_uid == COMPOSITION_UID
    assert record.provenance.entry_path == ENTRY_PATH
    kwargs = record_kwargs()
    del kwargs["provenance"]
    with pytest.raises(ValidationError):
        CanonicalRecord(**kwargs)
    with pytest.raises(ValidationError):
        CanonicalRecord(**record_kwargs(provenance=None))


# --- Criterion 4: JSON round trip without loss -----------------------------

TEXT = st.text(max_size=40)
NAME = st.text(min_size=1, max_size=40)
AWARE = st.datetimes(
    min_value=datetime(1900, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.sampled_from(
        [
            UTC,
            timezone(timedelta(hours=2)),
            timezone(timedelta(hours=-9, minutes=-30)),
            timezone(timedelta(hours=5, minutes=45)),
        ]
    ),
)
OBJECT_VERSION_ID = st.builds(
    "{}::{}::{}".format,
    st.uuids(),
    st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._-]{0,30}", fullmatch=True),
    st.integers(min_value=1, max_value=10_000),
)

coded_strategy = st.builds(
    Coded,
    terminology=NAME,
    code=NAME,
    display=st.none() | TEXT,
    path=NAME,
)
quantity_strategy = st.builds(
    Quantity,
    name=NAME,
    code=st.none() | coded_strategy,
    magnitude=st.floats(allow_nan=False, allow_infinity=False),
    units=TEXT,
    path=NAME,
)
provenance_strategy = st.builds(
    Provenance,
    ehr_id=st.uuids(),
    composition_uid=OBJECT_VERSION_ID,
    entry_path=NAME,
    template_id=NAME,
    archetype_node_id=NAME,
    time_committed=AWARE,
)
link_strategy = st.builds(RmLink, meaning=TEXT, type=TEXT, target=NAME)


@st.composite
def record_strategy(draw: st.DrawFn) -> CanonicalRecord:
    relative = draw(st.booleans())
    return CanonicalRecord(
        record_id=draw(NAME),
        provenance=draw(provenance_strategy),
        rm_type=draw(
            st.sampled_from(["OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"])
        ),
        composition_category=draw(st.sampled_from(["event", "persistent", "episodic"])),
        composition_start=draw(st.none() | AWARE),
        entry_time=draw(st.none() | AWARE),
        subject_is_relative=relative,
        relationship=draw(st.none() | coded_strategy) if relative else None,
        name=draw(NAME),
        codes=tuple(draw(st.lists(coded_strategy, max_size=3))),
        quantities=tuple(draw(st.lists(quantity_strategy, max_size=3))),
        text_items=tuple(draw(st.lists(st.tuples(TEXT, TEXT), max_size=3))),
        qualifiers=draw(st.dictionaries(NAME, TEXT, max_size=3)),
        contained_archetypes=tuple(draw(st.lists(NAME, max_size=4))),
        links=tuple(draw(st.lists(link_strategy, max_size=2))),
        folder_paths=tuple(draw(st.lists(NAME, max_size=2))),
    )


def assert_round_trips(instance: BaseModel) -> None:
    model = type(instance)
    payload = instance.model_dump_json()
    restored = model.model_validate_json(payload)
    assert restored == instance
    # Byte-identical on the second pass: nothing was normalised away.
    assert restored.model_dump_json() == payload
    # The plain-Python route (what a JSONB column gives back) agrees.
    assert model.model_validate(instance.model_dump(mode="json")) == instance


@pytest.mark.property
@given(coded_strategy)
def test_coded_round_trips_through_json(coded: Coded) -> None:
    assert_round_trips(coded)


@pytest.mark.property
@given(quantity_strategy)
def test_quantity_round_trips_through_json(quantity: Quantity) -> None:
    assert_round_trips(quantity)
    restored = Quantity.model_validate_json(quantity.model_dump_json())
    # Bit-exact, including the sign of zero.
    assert restored.magnitude.hex() == quantity.magnitude.hex()


@pytest.mark.property
@given(provenance_strategy)
def test_provenance_round_trips_through_json(provenance: Provenance) -> None:
    assert_round_trips(provenance)
    restored = Provenance.model_validate_json(provenance.model_dump_json())
    assert restored.time_committed.utcoffset() == provenance.time_committed.utcoffset()


@pytest.mark.property
@given(link_strategy)
def test_rm_link_round_trips_through_json(link: RmLink) -> None:
    assert_round_trips(link)


@pytest.mark.property
@given(record_strategy())
def test_canonical_record_round_trips_through_json(record: CanonicalRecord) -> None:
    assert_round_trips(record)


def test_round_trip_restores_declared_container_types() -> None:
    record = CanonicalRecord(**record_kwargs())
    restored = CanonicalRecord.model_validate_json(record.model_dump_json())
    assert restored == record
    assert isinstance(restored.codes, tuple)
    assert isinstance(restored.contained_archetypes, tuple)
    assert isinstance(restored.text_items, tuple)
    assert all(isinstance(item, tuple) for item in restored.text_items)
    assert isinstance(restored.provenance.ehr_id, UUID)
    assert restored.provenance.time_committed.tzinfo is not None
