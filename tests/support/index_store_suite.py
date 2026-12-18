"""Behaviour every ``IndexStore`` implementation must show.

Subclass :class:`IndexStoreSuite` in a test module and provide one fixture,
``stores``, that returns a :class:`StorePair` over a fresh, empty index of
dimension :data:`support.index_examples.DIM`::

    class TestMyStore(IndexStoreSuite):
        @pytest.fixture
        async def stores(self) -> AsyncIterator[StorePair]:
            ...

``full`` may read every tier. ``restricted`` sees the same index without the
Tier 2 scope (for PostgreSQL: a connection as ``strata_reader``).

The suite runs against the in-memory reference in
``tests/contract/test_index_contract.py``; the asyncpg implementation (issue
22) adds itself by subclassing in its integration tests.

Issue 94 adds the refusals every implementation shares: a tier outside
{0, 1, 2} (:data:`BAD_TIERS`) is a ``ValueError`` for both views and on every
method that takes one, Tier 2 without the scope is ``TierAccessError`` on
every route whatever else the request holds, and a compared string the index
cannot hold (:data:`UNSTORABLE`) is a ``ValueError`` naming the field.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import timedelta

import pytest
from pydantic import ValidationError

from ehr_strata.contracts import (
    Coded,
    Edge,
    IndexDimensionError,
    IndexStore,
    QuantityPredicate,
    StructuredFilter,
    Tier,
    TierAccessError,
    TierQuery,
)
from ehr_strata.retrieval.filters import compared_fields, compared_strings
from support.index_examples import (
    DIM,
    EHR_A,
    EHR_B,
    ENTRY_TIME,
    coded,
    make_assignment,
    make_record,
    quantity,
    unit_vector,
    versioned_object_id,
)


@dataclass(frozen=True)
class StorePair:
    """Two views of one index: every tier, and everything but Tier 2."""

    full: IndexStore
    restricted: IndexStore


def by_vector(axis: int = 0, **changes: object) -> TierQuery:
    """Return a nearest-neighbour query for EHR A along ``axis``."""
    fields: dict[str, object] = {"ehr_id": EHR_A, "vector": tuple(unit_vector(axis)), "k": 10}
    return TierQuery(**(fields | changes))  # type: ignore[arg-type]


def by_filter(*filters: StructuredFilter, **changes: object) -> TierQuery:
    """Return a query for EHR A that only filters."""
    fields: dict[str, object] = {"ehr_id": EHR_A, "filters": filters, "k": 50}
    return TierQuery(**(fields | changes))  # type: ignore[arg-type]


def edge(src: str, dst: str, **changes: object) -> Edge:
    fields: dict[str, object] = {
        "src_record_id": src,
        "dst_record_id": dst,
        "edge_type": "shared_code",
        "source": "test-source",
        "evidence": {"code": "local:x1"},
        "weight": 1.0,
    }
    return Edge(**(fields | changes))  # type: ignore[arg-type]


BAD_TIERS: tuple[object, ...] = (-1, -2, -3, 3, True, False, 1.0, 2.0, "1", None)
"""Values outside the fixed tier set {0, 1, 2}. ``True``, ``False``, ``1.0``
and ``2.0`` compare equal to a tier, and ``-1`` to ``-3`` index the tuple of
tier schemas from its end; each is still refused."""

UNSTORABLE: tuple[str, ...] = ("\x00", "\ud800", "\udfff")
"""Strings no PostgreSQL text column can hold: NUL, and lone surrogates."""

TIERS: tuple[Tier, ...] = (0, 1, 2)


async def _outcome(call: Awaitable[object]) -> BaseException | object:
    """Return what ``call`` raised, or what it returned."""
    try:
        return await call
    except Exception as exc:
        return exc


def assert_refused_tier(outcome: object) -> None:
    """Assert that ``outcome`` is the refusal of a tier outside the set."""
    assert isinstance(outcome, ValueError), f"expected a ValueError, got {outcome!r}"
    assert not isinstance(outcome, ValidationError), outcome
    assert "tier" in str(outcome)


def _every_field_with(default: str, **values: str) -> StructuredFilter:
    """A filter that sets every compared field, built without validation.

    Each field is ``default`` unless ``values`` names it, by the names of
    ``compared_fields``. Pydantic refuses a lone surrogate in some fields and
    not in others, so the filter is constructed without validation and any
    string gets in, as it could through ``model_construct``.
    """

    def get(name: str) -> str:
        return values.get(name, default)

    def code(terminology: str, value: str) -> Coded:
        return Coded.model_construct(
            terminology=terminology, code=value, display=None, path="/data/items[at0002]"
        )

    predicate = QuantityPredicate.model_construct(
        name=get("quantity.name"),
        code=code(get("quantity.code.terminology"), get("quantity.code.code")),
        operator=">",
        magnitude=1.0,
        magnitude_to=None,
        units=get("quantity.units"),
    )
    return StructuredFilter.model_construct(
        code=code(get("code.terminology"), get("code.code")),
        archetype_node_id=get("archetype_node_id"),
        quantity=predicate,
        time_from=None,
        time_to=None,
    )


class IndexStoreSuite:
    """The conformance tests. See the module docstring for how to use them."""

    pytestmark = pytest.mark.anyio

    @pytest.fixture
    def anyio_backend(self) -> str:
        return "asyncio"

    # --- upsert and membership ---------------------------------------------

    async def test_a_stored_record_comes_back_with_its_provenance(self, stores: StorePair) -> None:
        record = make_record(
            1,
            codes=[coded("x1"), coded("x2", path="/data/items[at0003]")],
            quantities=[quantity(7.5, code=coded("q1", path="/data/items[at0001]/name"))],
        )
        await stores.full.upsert(record, make_assignment(record, {1}), "text one", unit_vector(0))

        (hit,) = await stores.full.search(1, by_vector(0))

        assert hit.record_id == record.record_id
        assert hit.tier == 1
        assert hit.band is None
        assert hit.provenance == record.provenance
        assert hit.provenance.composition_uid == record.provenance.composition_uid
        assert hit.provenance.entry_path == record.provenance.entry_path
        assert hit.text == "text one"
        assert hit.codes == record.codes
        assert hit.quantities == record.quantities
        assert hit.entry_time == record.entry_time
        assert hit.rules_fired == ("T-TEST",)
        assert hit.distance == pytest.approx(0.0, abs=1e-6)

    async def test_upsert_is_idempotent(self, stores: StorePair) -> None:
        record = make_record(1)
        assignment = make_assignment(record, {1})
        await stores.full.upsert(record, assignment, "text", unit_vector(0))
        before = await stores.full.fingerprint()
        await stores.full.upsert(record, assignment, "text", unit_vector(0))

        assert await stores.full.fingerprint() == before
        assert len(await stores.full.search(1, by_vector(0))) == 1

    async def test_a_record_in_two_tiers_is_found_in_each(self, stores: StorePair) -> None:
        record = make_record(1)
        await stores.full.upsert(record, make_assignment(record, {0, 1}), "text", unit_vector(0))

        (in_tier0,) = await stores.full.search(0, by_vector(0))
        (in_tier1,) = await stores.full.search(1, by_vector(0))

        assert (in_tier0.tier, in_tier0.band) == (0, "current")
        assert (in_tier1.tier, in_tier1.band) == (1, None)
        assert in_tier0.record_id == in_tier1.record_id == record.record_id
        assert await stores.full.search(2, by_vector(0)) == []

    async def test_upsert_replaces_the_earlier_membership(self, stores: StorePair) -> None:
        record = make_record(1)
        await stores.full.upsert(record, make_assignment(record, {0, 1}), "old", unit_vector(0))
        await stores.full.upsert(record, make_assignment(record, {1}), "new", unit_vector(1))

        assert await stores.full.search(0, by_vector(0)) == []
        (hit,) = await stores.full.search(1, by_vector(1))
        assert hit.text == "new"
        assert hit.distance == pytest.approx(0.0, abs=1e-6)

    async def test_an_unassigned_record_is_in_no_tier(self, stores: StorePair) -> None:
        record = make_record(1)
        await stores.full.upsert(record, make_assignment(record, {1}), "text", unit_vector(0))
        await stores.full.upsert(record, make_assignment(record, ()), "text", unit_vector(0))

        for tier in (0, 1, 2):
            assert await stores.full.search(tier, by_vector(0)) == []  # type: ignore[arg-type]

    async def test_assignment_must_belong_to_the_record(self, stores: StorePair) -> None:
        record, other = make_record(1), make_record(2)
        with pytest.raises(ValueError, match="record_id"):
            await stores.full.upsert(record, make_assignment(other, {1}), "text", unit_vector(0))

    @pytest.mark.parametrize("length", [DIM - 1, DIM + 1])
    async def test_a_vector_of_another_dimension_is_refused(
        self, stores: StorePair, length: int
    ) -> None:
        record = make_record(1)
        with pytest.raises(IndexDimensionError):
            await stores.full.upsert(record, make_assignment(record, {1}), "text", [1.0] * length)
        assert await stores.full.search(1, by_filter()) == []

    async def test_a_query_vector_of_another_dimension_is_refused(self, stores: StorePair) -> None:
        with pytest.raises(IndexDimensionError):
            await stores.full.search(1, by_vector(vector=(1.0,) * (DIM + 1)))

    # --- search --------------------------------------------------------------

    async def test_vector_search_orders_by_distance_and_honours_k(self, stores: StorePair) -> None:
        vectors = {1: [1.0, 0.0, 0.0, 0.0], 2: [0.8, 0.6, 0.0, 0.0], 3: [0.0, 1.0, 0.0, 0.0]}
        records = {n: make_record(n) for n in vectors}
        for n in (3, 1, 2):
            await stores.full.upsert(
                records[n], make_assignment(records[n], {1}), f"t{n}", vectors[n]
            )

        hits = await stores.full.search(1, by_vector(0))
        assert [h.record_id for h in hits] == [records[n].record_id for n in (1, 2, 3)]
        assert [h.distance for h in hits] == pytest.approx([0.0, 0.2, 1.0], abs=1e-6)

        top_two = await stores.full.search(1, by_vector(0, k=2))
        assert [h.record_id for h in top_two] == [records[1].record_id, records[2].record_id]

    async def test_search_stays_inside_one_ehr(self, stores: StorePair) -> None:
        mine, theirs = make_record(1), make_record(2, ehr_id=EHR_B)
        await stores.full.upsert(mine, make_assignment(mine, {1}), "text", unit_vector(0))
        await stores.full.upsert(theirs, make_assignment(theirs, {1}), "text", unit_vector(0))

        hits = await stores.full.search(1, by_vector(0))
        assert [h.record_id for h in hits] == [mine.record_id]

    async def test_tier0_entry_points_are_the_current_band(self, stores: StorePair) -> None:
        current, past = make_record(1), make_record(2)
        await stores.full.upsert(
            current, make_assignment(current, {0}, band="current"), "now", unit_vector(1)
        )
        await stores.full.upsert(
            past, make_assignment(past, {0}, band="past"), "then", unit_vector(0)
        )

        entry_points = await stores.full.search(0, by_vector(0))
        assert [(h.record_id, h.band) for h in entry_points] == [(current.record_id, "current")]

        # The past band is reached by a structured query, never by a semantic one.
        everything = await stores.full.search(0, by_filter(include_past=True))
        assert {(h.record_id, h.band) for h in everything} == {
            (past.record_id, "past"),
            (current.record_id, "current"),
        }
        lexical = await stores.full.search(
            0, TierQuery(ehr_id=EHR_A, text="then", k=10, include_past=True)
        )
        assert [(h.record_id, h.band) for h in lexical] == [(past.record_id, "past")]

    async def test_text_search_finds_the_word(self, stores: StorePair) -> None:
        first, second = make_record(1), make_record(2)
        await stores.full.upsert(
            first, make_assignment(first, {1}), "metformin 500 mg", unit_vector(0)
        )
        await stores.full.upsert(
            second, make_assignment(second, {1}), "salbutamol inhaler", unit_vector(0)
        )

        hits = await stores.full.search(1, TierQuery(ehr_id=EHR_A, text="metformin", k=10))
        assert [h.record_id for h in hits] == [first.record_id]
        assert hits[0].distance is None

    # --- structured filters ---------------------------------------------------

    async def test_quantities_are_compared_as_numbers(self, stores: StorePair) -> None:
        nine, ten, hundred = (
            make_record(n, quantities=[quantity(m)]) for n, m in ((1, 9.0), (2, 10.0), (3, 100.0))
        )
        for record in (nine, ten, hundred):
            await stores.full.upsert(record, make_assignment(record, {1}), "text", unit_vector(0))

        def magnitude(operator: str, value: float) -> StructuredFilter:
            return StructuredFilter(
                quantity=QuantityPredicate(
                    name="Result",
                    operator=operator,  # type: ignore[arg-type]
                    magnitude=value,
                    units="mmol/L",
                )
            )

        # As text, "10" and "100" sort before "9".
        above_nine = await stores.full.search(1, by_filter(magnitude(">", 9.0)))
        assert {h.record_id for h in above_nine} == {ten.record_id, hundred.record_id}

        at_least_ten = await stores.full.search(1, by_filter(magnitude(">=", 10.0)))
        assert {h.record_id for h in at_least_ten} == {ten.record_id, hundred.record_id}

        below_ten = await stores.full.search(1, by_filter(magnitude("<", 10.0)))
        assert {h.record_id for h in below_ten} == {nine.record_id}

    async def test_a_quantity_filter_ignores_other_units(self, stores: StorePair) -> None:
        molar = make_record(1, quantities=[quantity(8.0, "mmol/L")])
        mass = make_record(2, quantities=[quantity(144.0, "mg/dL")])
        for record in (molar, mass):
            await stores.full.upsert(record, make_assignment(record, {1}), "text", unit_vector(0))

        above_seven = StructuredFilter(
            quantity=QuantityPredicate(name="Result", operator=">", magnitude=7.0, units="mmol/L")
        )
        hits = await stores.full.search(1, by_filter(above_seven))
        assert [h.record_id for h in hits] == [molar.record_id]

    async def test_code_archetype_and_time_filters_combine_with_and(
        self, stores: StorePair
    ) -> None:
        other_archetype = "openEHR-EHR-OBSERVATION.blood_pressure.v2"
        match = make_record(1, codes=[coded("x1")])
        wrong_code = make_record(2, codes=[coded("x2")])
        wrong_archetype = make_record(
            3,
            codes=[coded("x1")],
            archetype=other_archetype,
            entry_path=f"/content[{other_archetype}]",
        )
        too_old = make_record(4, codes=[coded("x1")], entry_time=ENTRY_TIME - timedelta(days=400))
        undated = make_record(5, codes=[coded("x1")], entry_time=None)
        for record in (match, wrong_code, wrong_archetype, too_old, undated):
            await stores.full.upsert(record, make_assignment(record, {1}), "text", unit_vector(0))

        wanted = StructuredFilter(
            # Only terminology and code identify the code; display and path are not compared.
            code=Coded(terminology="local", code="x1", display=None, path="/anywhere"),
            archetype_node_id=match.provenance.archetype_node_id,
            time_from=ENTRY_TIME - timedelta(days=30),
            time_to=ENTRY_TIME + timedelta(days=1),
        )
        hits = await stores.full.search(1, by_filter(wanted))
        assert [h.record_id for h in hits] == [match.record_id]

    async def test_a_filter_narrows_a_vector_search(self, stores: StorePair) -> None:
        near, far = make_record(1, codes=[coded("x1")]), make_record(2, codes=[coded("x2")])
        await stores.full.upsert(near, make_assignment(near, {1}), "text", unit_vector(0))
        await stores.full.upsert(far, make_assignment(far, {1}), "text", unit_vector(1))

        only_x2 = StructuredFilter(
            code=Coded(terminology="local", code="x2", display=None, path="/p")
        )
        hits = await stores.full.search(1, by_vector(0, filters=(only_x2,)))
        assert [h.record_id for h in hits] == [far.record_id]

    async def test_filter_only_results_are_newest_first(self, stores: StorePair) -> None:
        times = {1: ENTRY_TIME - timedelta(days=2), 2: ENTRY_TIME, 3: None}
        records = {n: make_record(n, entry_time=t) for n, t in times.items()}
        for record in records.values():
            await stores.full.upsert(record, make_assignment(record, {1}), "text", unit_vector(0))

        hits = await stores.full.search(1, by_filter())
        assert [h.record_id for h in hits] == [records[n].record_id for n in (2, 1, 3)]

    # --- deletion ---------------------------------------------------------------

    async def test_delete_composition_removes_records_and_edges(self, stores: StorePair) -> None:
        first = make_record(1, quantities=[quantity(1.0)], codes=[coded("x1")])
        second_path = "/content[openEHR-EHR-OBSERVATION.blood_pressure.v2]"
        second = make_record(1, entry_path=second_path)
        kept = make_record(2)
        await stores.full.upsert(first, make_assignment(first, {0, 1}), "a", unit_vector(0))
        await stores.full.upsert(second, make_assignment(second, {1}), "b", unit_vector(0))
        await stores.full.upsert(kept, make_assignment(kept, {1}), "c", unit_vector(0))
        await stores.full.replace_edges(EHR_A, [edge(first.record_id, kept.record_id)])

        deleted = await stores.full.delete_composition(versioned_object_id(1))

        # Two records of the composition; the one in two tiers counts once.
        assert deleted == 2
        assert await stores.full.search(0, by_filter()) == []
        assert [h.record_id for h in await stores.full.search(1, by_filter())] == [kept.record_id]
        assert await stores.full.neighbours([first.record_id], 1, None) == []
        assert await stores.full.delete_composition(versioned_object_id(1)) == 0

    # --- edges --------------------------------------------------------------------

    async def test_neighbours_follow_edges_into_the_target_tier(self, stores: StorePair) -> None:
        acute, chronic, unrelated = make_record(1), make_record(2), make_record(3)
        await stores.full.upsert(acute, make_assignment(acute, {0}), "acute", unit_vector(0))
        await stores.full.upsert(chronic, make_assignment(chronic, {1}), "chronic", unit_vector(1))
        await stores.full.upsert(unrelated, make_assignment(unrelated, {1}), "x", unit_vector(2))
        link = edge(acute.record_id, chronic.record_id)
        await stores.full.replace_edges(EHR_A, [link])

        (found,) = await stores.full.neighbours([acute.record_id], 1, None)

        assert found.edge == link
        assert found.hit.record_id == chronic.record_id
        assert found.hit.tier == 1
        assert found.hit.provenance == chronic.provenance
        assert await stores.full.neighbours([acute.record_id], 0, None) == []
        assert await stores.full.neighbours([unrelated.record_id], 1, None) == []

    async def test_neighbours_can_be_limited_to_edge_types(self, stores: StorePair) -> None:
        source, target = make_record(1), make_record(2)
        await stores.full.upsert(source, make_assignment(source, {0}), "s", unit_vector(0))
        await stores.full.upsert(target, make_assignment(target, {1}), "t", unit_vector(1))
        await stores.full.replace_edges(
            EHR_A,
            [
                edge(source.record_id, target.record_id, edge_type="shared_code"),
                edge(source.record_id, target.record_id, edge_type="same_folder"),
            ],
        )

        both = await stores.full.neighbours([source.record_id], 1, None)
        assert {n.edge.edge_type for n in both} == {"shared_code", "same_folder"}
        one = await stores.full.neighbours([source.record_id], 1, ["same_folder"])
        assert [n.edge.edge_type for n in one] == ["same_folder"]
        assert await stores.full.neighbours([source.record_id], 1, []) == []

    async def test_replace_edges_replaces_only_that_ehr(self, stores: StorePair) -> None:
        a1, a2, a3 = make_record(1), make_record(2), make_record(3)
        b1, b2 = make_record(4, ehr_id=EHR_B), make_record(5, ehr_id=EHR_B)
        for record in (a1, a2, a3, b1, b2):
            await stores.full.upsert(record, make_assignment(record, {1}), "t", unit_vector(0))
        await stores.full.replace_edges(EHR_A, [edge(a1.record_id, a2.record_id)])
        await stores.full.replace_edges(EHR_B, [edge(b1.record_id, b2.record_id)])

        await stores.full.replace_edges(EHR_A, [edge(a1.record_id, a3.record_id)])

        from_a1 = await stores.full.neighbours([a1.record_id], 1, None)
        assert [n.hit.record_id for n in from_a1] == [a3.record_id]
        from_b1 = await stores.full.neighbours([b1.record_id], 1, None)
        assert [n.hit.record_id for n in from_b1] == [b2.record_id]

    async def test_neighbours_do_not_follow_edges_backwards(self, stores: StorePair) -> None:
        source, target = make_record(1), make_record(2)
        await stores.full.upsert(source, make_assignment(source, {1}), "s", unit_vector(0))
        await stores.full.upsert(target, make_assignment(target, {1}), "t", unit_vector(1))
        await stores.full.replace_edges(EHR_A, [edge(source.record_id, target.record_id)])

        assert len(await stores.full.neighbours([source.record_id], 1, None)) == 1
        assert await stores.full.neighbours([target.record_id], 1, None) == []

    async def test_neighbours_reach_the_past_band_of_tier0(self, stores: StorePair) -> None:
        # ADR-0013: past records are no entry points, but edges lead to them.
        chronic, old_event = make_record(1), make_record(2)
        await stores.full.upsert(chronic, make_assignment(chronic, {1}), "c", unit_vector(0))
        await stores.full.upsert(
            old_event, make_assignment(old_event, {0}, band="past"), "o", unit_vector(1)
        )
        await stores.full.replace_edges(EHR_A, [edge(chronic.record_id, old_event.record_id)])

        (found,) = await stores.full.neighbours([chronic.record_id], 0, None)
        assert (found.hit.record_id, found.hit.tier, found.hit.band) == (
            old_event.record_id,
            0,
            "past",
        )

    async def test_two_edges_may_differ_only_in_their_evidence(self, stores: StorePair) -> None:
        # Two records that share two codes are linked twice, once per code.
        first, second = make_record(1), make_record(2)
        await stores.full.upsert(first, make_assignment(first, {1}), "a", unit_vector(0))
        await stores.full.upsert(second, make_assignment(second, {1}), "b", unit_vector(1))
        by_x1 = edge(first.record_id, second.record_id, evidence={"code": "local:x1"})
        by_x2 = edge(first.record_id, second.record_id, evidence={"code": "local:x2"})
        await stores.full.replace_edges(EHR_A, [by_x1, by_x2])

        found = await stores.full.neighbours([first.record_id], 1, None)
        assert sorted(n.edge.evidence["code"] for n in found) == ["local:x1", "local:x2"]
        assert {n.hit.record_id for n in found} == {second.record_id}

    async def test_the_same_edge_twice_is_refused(self, stores: StorePair) -> None:
        first, second = make_record(1), make_record(2)
        await stores.full.upsert(first, make_assignment(first, {1}), "a", unit_vector(0))
        await stores.full.upsert(second, make_assignment(second, {1}), "b", unit_vector(1))
        kept = edge(first.record_id, second.record_id, edge_type="same_folder")
        await stores.full.replace_edges(EHR_A, [kept])

        # The weight is not part of what an edge is.
        twice = [
            edge(first.record_id, second.record_id, weight=1.0),
            edge(first.record_id, second.record_id, weight=0.5),
        ]
        with pytest.raises(ValueError, match="edge"):
            await stores.full.replace_edges(EHR_A, twice)
        # A refused call changes nothing.
        found = await stores.full.neighbours([first.record_id], 1, None)
        assert [n.edge for n in found] == [kept]

    async def test_an_edge_to_a_record_that_is_not_stored_is_refused(
        self, stores: StorePair
    ) -> None:
        stored, unassigned = make_record(1), make_record(2)
        await stores.full.upsert(stored, make_assignment(stored, {1}), "a", unit_vector(0))
        await stores.full.upsert(unassigned, make_assignment(unassigned, ()), "b", unit_vector(1))

        for dangling in (
            edge(stored.record_id, unassigned.record_id),
            edge(unassigned.record_id, stored.record_id),
        ):
            with pytest.raises(ValueError, match="edge"):
                await stores.full.replace_edges(EHR_A, [dangling])
        assert await stores.full.neighbours([stored.record_id], 1, None) == []

    async def test_a_source_in_two_tiers_gives_one_neighbour(self, stores: StorePair) -> None:
        source, target = make_record(1), make_record(2)
        await stores.full.upsert(source, make_assignment(source, {0, 1}), "s", unit_vector(0))
        await stores.full.upsert(target, make_assignment(target, {1}), "t", unit_vector(1))
        await stores.full.replace_edges(EHR_A, [edge(source.record_id, target.record_id)])

        found = await stores.full.neighbours([source.record_id], 1, None)
        assert [n.hit.record_id for n in found] == [target.record_id]

    async def test_a_target_in_two_tiers_is_reached_in_each(self, stores: StorePair) -> None:
        source, target = make_record(1), make_record(2)
        await stores.full.upsert(source, make_assignment(source, {0}), "s", unit_vector(0))
        await stores.full.upsert(target, make_assignment(target, {0, 1}), "t", unit_vector(1))
        await stores.full.replace_edges(EHR_A, [edge(source.record_id, target.record_id)])

        for tier in (0, 1):
            (found,) = await stores.full.neighbours([source.record_id], tier, None)  # type: ignore[arg-type]
            assert (found.hit.record_id, found.hit.tier) == (target.record_id, tier)

    async def test_upsert_keeps_the_edges_of_memberships_it_keeps(self, stores: StorePair) -> None:
        source, target = make_record(1), make_record(2)
        await stores.full.upsert(source, make_assignment(source, {1}), "s", unit_vector(0))
        await stores.full.upsert(target, make_assignment(target, {1}), "t", unit_vector(1))
        await stores.full.replace_edges(EHR_A, [edge(source.record_id, target.record_id)])

        await stores.full.upsert(target, make_assignment(target, {1}), "changed", unit_vector(2))
        await stores.full.upsert(source, make_assignment(source, {0, 1}), "s", unit_vector(0))

        (found,) = await stores.full.neighbours([source.record_id], 1, None)
        assert found.hit.text == "changed"

    async def test_upsert_removes_the_edges_of_memberships_it_removes(
        self, stores: StorePair
    ) -> None:
        source, target = make_record(1), make_record(2)
        await stores.full.upsert(source, make_assignment(source, {1}), "s", unit_vector(0))
        await stores.full.upsert(target, make_assignment(target, {1}), "t", unit_vector(1))
        await stores.full.replace_edges(EHR_A, [edge(source.record_id, target.record_id)])

        # The target moves to Tier 2. Its ID and the evidence must not stay
        # behind where a reader without the scope can see them; the edge
        # comes back when the links are rebuilt.
        await stores.full.upsert(target, make_assignment(target, {2}), "t", unit_vector(1))

        for store in (stores.full, stores.restricted):
            assert await store.neighbours([source.record_id], 1, None) == []
        assert await stores.full.neighbours([source.record_id], 2, None) == []

        await stores.full.replace_edges(EHR_A, [edge(source.record_id, target.record_id)])
        assert len(await stores.full.neighbours([source.record_id], 2, None)) == 1
        assert await stores.restricted.neighbours([source.record_id], 1, None) == []

    # --- Tier 2 isolation -------------------------------------------------------------

    async def test_tier2_is_refused_without_the_scope(self, stores: StorePair) -> None:
        chronic, hereditary = make_record(1), make_record(2)
        await stores.full.upsert(chronic, make_assignment(chronic, {1}), "c", unit_vector(0))
        await stores.full.upsert(hereditary, make_assignment(hereditary, {2}), "h", unit_vector(0))
        await stores.full.replace_edges(EHR_A, [edge(chronic.record_id, hereditary.record_id)])

        # With the scope the row and the edge are there.
        assert len(await stores.full.search(2, by_vector(0))) == 1
        assert len(await stores.full.neighbours([chronic.record_id], 2, None)) == 1

        # Without it the answer is an error, never an empty list.
        with pytest.raises(TierAccessError):
            await stores.restricted.search(2, by_vector(0))
        with pytest.raises(TierAccessError):
            await stores.restricted.neighbours([chronic.record_id], 2, None)

    async def test_lower_tiers_never_show_a_tier2_row(self, stores: StorePair) -> None:
        chronic, hereditary = make_record(1), make_record(2)
        await stores.full.upsert(chronic, make_assignment(chronic, {1}), "c", unit_vector(0))
        await stores.full.upsert(hereditary, make_assignment(hereditary, {2}), "h", unit_vector(0))
        await stores.full.replace_edges(EHR_A, [edge(chronic.record_id, hereditary.record_id)])

        for tier in (0, 1):
            hits = await stores.restricted.search(tier, by_filter())  # type: ignore[arg-type]
            assert hereditary.record_id not in {h.record_id for h in hits}
            found = await stores.restricted.neighbours([chronic.record_id], tier, None)  # type: ignore[arg-type]
            assert found == []

    async def test_an_edge_out_of_tier2_is_hidden_without_the_scope(
        self, stores: StorePair
    ) -> None:
        hereditary, chronic = make_record(1), make_record(2)
        await stores.full.upsert(hereditary, make_assignment(hereditary, {2}), "h", unit_vector(0))
        await stores.full.upsert(chronic, make_assignment(chronic, {1}), "c", unit_vector(1))
        await stores.full.replace_edges(EHR_A, [edge(hereditary.record_id, chronic.record_id)])

        # With the scope the edge is followed from Tier 2 into Tier 1.
        (found,) = await stores.full.neighbours([hereditary.record_id], 1, None)
        assert found.hit.record_id == chronic.record_id
        # Without it the edge does not exist: its source ID and its evidence
        # belong to Tier 2, even though the destination does not.
        assert await stores.restricted.neighbours([hereditary.record_id], 1, None) == []

    async def test_a_lower_tier_row_does_not_name_the_tier2_rules(self, stores: StorePair) -> None:
        # The names of the rules that fired would tell a reader without the
        # scope that the record is also in Tier 2.
        both = make_record(1)
        rules = ("T1-CHRONIC", "T2-HEREDITARY")
        await stores.full.upsert(
            both, make_assignment(both, {0, 1, 2}, rules_fired=rules), "b", unit_vector(0)
        )
        lower_only = make_record(2)
        await stores.full.upsert(
            lower_only, make_assignment(lower_only, {1}, rules_fired=rules), "l", unit_vector(1)
        )

        for tier in (0, 1):
            hits = await stores.restricted.search(tier, by_filter())  # type: ignore[arg-type]
            (hit,) = [h for h in hits if h.record_id == both.record_id]
            assert hit.rules_fired == ()
        (in_tier2,) = await stores.full.search(2, by_filter())
        assert in_tier2.rules_fired == rules
        # A record that is not in Tier 2 keeps its trace.
        hits = await stores.restricted.search(1, by_vector(1, k=1))
        assert (hits[0].record_id, hits[0].rules_fired) == (lower_only.record_id, rules)

    # --- fingerprint --------------------------------------------------------------------

    async def test_fingerprint_changes_with_the_content(self, stores: StorePair) -> None:
        empty = await stores.full.fingerprint()
        record = make_record(1, quantities=[quantity(5.0)])
        await stores.full.upsert(record, make_assignment(record, {1}), "text", unit_vector(0))
        one = await stores.full.fingerprint()
        changed = make_record(1, quantities=[quantity(5.5)])
        await stores.full.upsert(changed, make_assignment(changed, {1}), "text", unit_vector(0))
        other_value = await stores.full.fingerprint()

        assert len({empty, one, other_value}) == 3
        assert all(isinstance(value, str) and value for value in (empty, one, other_value))

    async def test_fingerprint_ignores_insertion_order(self, stores: StorePair) -> None:
        records = [make_record(n, codes=[coded(f"x{n}")]) for n in (1, 2, 3)]
        edges = [
            edge(records[0].record_id, records[1].record_id),
            edge(records[0].record_id, records[2].record_id),
        ]

        async def fill(order: list[int], edge_order: list[int]) -> str:
            for n in (1, 2, 3):
                await stores.full.delete_composition(versioned_object_id(n))
            for i in order:
                await stores.full.upsert(
                    records[i], make_assignment(records[i], {1}), f"t{i}", unit_vector(i)
                )
            await stores.full.replace_edges(EHR_A, [edges[i] for i in edge_order])
            return await stores.full.fingerprint()

        assert await fill([0, 1, 2], [0, 1]) == await fill([2, 0, 1], [1, 0])

    async def test_fingerprint_depends_on_vectors_membership_and_edges(
        self, stores: StorePair
    ) -> None:
        first, second = make_record(1), make_record(2)
        seen: list[str] = []

        async def state(tiers: set[int], vector: list[float], edges: list[Edge]) -> None:
            await stores.full.upsert(first, make_assignment(first, {1}), "a", unit_vector(0))
            await stores.full.upsert(second, make_assignment(second, tiers), "b", vector)  # type: ignore[arg-type]
            await stores.full.replace_edges(EHR_A, edges)
            seen.append(await stores.full.fingerprint())

        link = edge(first.record_id, second.record_id)
        await state({1}, unit_vector(1), [])
        await state({1}, unit_vector(2), [])  # another vector
        await state({1, 2}, unit_vector(2), [])  # another membership
        await state({0, 1}, unit_vector(2), [])  # yet another
        await state({0, 1}, unit_vector(2), [link])  # an edge
        await state({0, 1}, unit_vector(2), [edge(first.record_id, second.record_id, weight=0.5)])
        await state({0, 1}, unit_vector(2), [link])

        assert len(set(seen[:6])) == 6
        assert seen[6] == seen[4]

    # --- Refused input (issue 94) -------------------------------------------------------

    async def _fill_every_tier(self, stores: StorePair) -> tuple[str, str]:
        """Store one record in each tier, linked from Tier 1; return (chronic, hereditary)."""
        acute, chronic, hereditary = make_record(1), make_record(2), make_record(3)
        await stores.full.upsert(acute, make_assignment(acute, {0}), "a", unit_vector(0))
        await stores.full.upsert(chronic, make_assignment(chronic, {1}), "c", unit_vector(0))
        await stores.full.upsert(hereditary, make_assignment(hereditary, {2}), "h", unit_vector(0))
        await stores.full.replace_edges(
            EHR_A,
            [
                edge(chronic.record_id, acute.record_id),
                edge(chronic.record_id, hereditary.record_id),
            ],
        )
        return chronic.record_id, hereditary.record_id

    @pytest.mark.parametrize("filled", [False, True], ids=["empty", "filled"])
    @pytest.mark.parametrize("bad", BAD_TIERS, ids=repr)
    async def test_a_tier_outside_the_set_is_refused(
        self, stores: StorePair, bad: object, filled: bool
    ) -> None:
        # Refused as ValueError before anything is read, whatever is stored and
        # whichever scope the store has: never a TierAccessError, never a
        # pydantic error, never a row of another tier (Python reads -1 as the
        # last element of a sequence), never an empty list.
        source = (await self._fill_every_tier(stores))[0] if filled else "no-such-record"
        for store in (stores.full, stores.restricted):
            for q in (by_vector(0), by_filter(), TierQuery(ehr_id=EHR_A, text="c", k=5)):
                assert_refused_tier(await _outcome(store.search(bad, q)))  # type: ignore[arg-type]
            for types in (None, (), ("shared_code",)):
                assert_refused_tier(await _outcome(store.neighbours([source], bad, types)))  # type: ignore[arg-type]

    @pytest.mark.parametrize("filled", [False, True], ids=["empty", "filled"])
    async def test_tier2_without_the_scope_is_refused_on_every_route(
        self, stores: StorePair, filled: bool
    ) -> None:
        source = (await self._fill_every_tier(stores))[0] if filled else "no-such-record"
        queries = (
            by_vector(0),
            by_filter(),
            by_filter(StructuredFilter(code=coded("x1"))),
            TierQuery(ehr_id=EHR_A, text="h", k=5),
        )
        for q in queries:
            with pytest.raises(TierAccessError):
                await stores.restricted.search(2, q)
        for types in (None, (), ("shared_code",)):
            with pytest.raises(TierAccessError):
                await stores.restricted.neighbours([source], 2, types)
        # A value the index cannot hold does not change the answer about Tier 2.
        for bad in UNSTORABLE:
            with pytest.raises(TierAccessError):
                await stores.restricted.search(2, by_filter(_every_field_with(bad)))
            with pytest.raises(TierAccessError):
                await stores.restricted.neighbours([source + bad], 2, None)

    @pytest.mark.parametrize("bad", UNSTORABLE, ids=repr)
    async def test_a_compared_string_the_index_cannot_hold_is_refused(
        self, stores: StorePair, bad: str
    ) -> None:
        # PostgreSQL text cannot hold NUL and a lone surrogate is not UTF-8:
        # no stored value is either, and the store says so with a ValueError
        # instead of passing the value on. Every field that
        # ``ehr_strata.retrieval.filters.compared_fields`` lists is checked.
        await self._fill_every_tier(stores)
        every = _every_field_with("ok")
        names = [name for name, _ in compared_fields(every)]
        assert len(names) == 7
        for name in names:
            f = _every_field_with("ok", **{name: "ok" + bad})
            assert "ok" + bad in compared_strings(f)
            for store, tiers in ((stores.full, TIERS), (stores.restricted, (0, 1))):
                for tier in tiers:
                    for q in (by_filter(f), by_vector(0, filters=(f,))):
                        with pytest.raises(ValueError, match=re.escape(name)) as refused:
                            await store.search(tier, q)
                        assert not isinstance(refused.value, ValidationError)

    @pytest.mark.parametrize("bad", UNSTORABLE, ids=repr)
    async def test_neighbours_refuse_a_string_the_index_cannot_hold(
        self, stores: StorePair, bad: str
    ) -> None:
        chronic, _ = await self._fill_every_tier(stores)
        for store, tiers in ((stores.full, TIERS), (stores.restricted, (0, 1))):
            for tier in tiers:
                with pytest.raises(ValueError, match="record_ids"):
                    await store.neighbours([chronic, "x" + bad], tier, None)
                with pytest.raises(ValueError, match="edge_types"):
                    await store.neighbours([chronic], tier, ["shared_code", "x" + bad])  # type: ignore[list-item]

    @pytest.mark.parametrize("bad", UNSTORABLE, ids=repr)
    async def test_write_paths_refuse_an_unstorable_string(
        self, stores: StorePair, bad: str
    ) -> None:
        # NUL and lone surrogates cannot be stored or compared: writes refuse
        # them before the driver sees them (issue 101).
        record = make_record(1)
        assignment = make_assignment(record, {1})
        text = "safe text"
        vector = unit_vector(0)
        await stores.full.upsert(record, assignment, text, vector)
        before = await stores.full.fingerprint()
        with pytest.raises(ValueError, match="versioned_object_id"):
            await stores.full.delete_composition(versioned_object_id(1) + bad)
        with pytest.raises(ValueError, match="record_id"):
            forged = record.model_copy(update={"record_id": "r" + bad})
            await stores.full.upsert(forged, make_assignment(forged, {1}), text, vector)
        with pytest.raises(ValueError, match="text"):
            await stores.full.upsert(record, assignment, "t" + bad, vector)
        with pytest.raises(ValueError, match="rules_version"):
            await stores.full.update_meta(rules_version="v" + bad)  # type: ignore[attr-defined]
        assert await stores.full.fingerprint() == before

    @pytest.mark.parametrize("bad", [7, b"r", None], ids=repr)
    async def test_neighbours_refuse_a_record_id_that_is_not_a_string(
        self, stores: StorePair, bad: object
    ) -> None:
        for store in (stores.full, stores.restricted):
            for tier in (0, 1):
                with pytest.raises(TypeError, match="record_ids"):
                    await store.neighbours([bad], tier, None)  # type: ignore[list-item]

    async def test_a_string_that_is_not_compared_is_not_checked(self, stores: StorePair) -> None:
        # ``display`` and ``path`` of a filter's code are not compared, not sent.
        record = make_record(1, codes=[coded("x1")])
        await stores.full.upsert(record, make_assignment(record, {1}), "t", unit_vector(0))
        ignored = Coded(terminology="local", code="x1", display="\x00", path="/\x00")
        (hit,) = await stores.full.search(1, by_filter(StructuredFilter(code=ignored)))
        assert hit.record_id == record.record_id

    # --- iter_edges (issue 31, review of PR #107) ---------------------------------------
    # Not part of the IndexStore Protocol of SPEC section 7: a method of the
    # asyncpg store and of the reference store (ADR-0017 amendment for #31).

    async def test_iter_edges_reads_every_row_and_filters_by_ehr_and_type(
        self, stores: StorePair
    ) -> None:
        source = make_record(1)
        target = make_record(2)
        other = make_record(3, ehr_id=EHR_B)
        third = make_record(4, ehr_id=EHR_B)
        for record, tiers in ((source, {0}), (target, {1, 2}), (other, {1}), (third, {0})):
            await stores.full.upsert(record, make_assignment(record, tiers), "text", unit_vector(0))
        await stores.full.replace_edges(EHR_A, [edge(source.record_id, target.record_id)])
        await stores.full.replace_edges(
            EHR_B, [edge(other.record_id, third.record_id, edge_type="same_folder")]
        )
        every = [e async for e in stores.full.iter_edges()]  # type: ignore[attr-defined]
        assert sorted((e.ehr_id, e.src_tier, e.dst_tier) for e in every) == sorted(
            [(EHR_A, 0, 1), (EHR_A, 0, 2), (EHR_B, 1, 0)]
        )
        by_ehr = [e async for e in stores.full.iter_edges(ehr_id=EHR_B)]  # type: ignore[attr-defined]
        assert [e.edge.edge_type for e in by_ehr] == ["same_folder"]
        typed = [
            e
            async for e in stores.full.iter_edges(edge_types=["shared_code"])  # type: ignore[attr-defined]
        ]
        assert {e.ehr_id for e in typed} == {EHR_A}
        assert [e async for e in stores.full.iter_edges(edge_types=[])] == []  # type: ignore[attr-defined]

    async def test_iter_edges_needs_the_tier2_scope(self, stores: StorePair) -> None:
        for kwargs in ({}, {"ehr_id": EHR_A}, {"edge_types": ()}, {"batch_size": 0}):
            with pytest.raises(TierAccessError):
                [e async for e in stores.restricted.iter_edges(**kwargs)]  # type: ignore[attr-defined]

    async def test_iter_edges_refuses_what_it_cannot_read(self, stores: StorePair) -> None:
        refused: list[dict[str, object]] = [
            {"batch_size": 0},
            {"batch_size": True},
            {"batch_size": 1.5},
            {"edge_types": "shared_code"},
            {"edge_types": ["shared_code", "x\x00"]},
            {"edge_types": ["\ud800"]},
            {"ehr_id": "not-a-uuid"},
            {"ehr_id": str(EHR_A)},
        ]
        for kwargs in refused:
            outcome = await _outcome(_drain_edges(stores.full, kwargs))
            assert isinstance(outcome, ValueError), (kwargs, outcome)
            assert not isinstance(outcome, ValidationError), (kwargs, outcome)


async def _drain_edges(store: IndexStore, kwargs: dict[str, object]) -> list[object]:
    return [e async for e in store.iter_edges(**kwargs)]  # type: ignore[attr-defined]


__all__ = [
    "BAD_TIERS",
    "UNSTORABLE",
    "IndexStoreSuite",
    "StorePair",
    "assert_refused_tier",
    "by_filter",
    "by_vector",
    "edge",
]
