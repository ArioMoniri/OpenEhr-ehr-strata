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
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import pytest

from ehr_strata.contracts import (
    Coded,
    Edge,
    IndexDimensionError,
    IndexStore,
    QuantityPredicate,
    StructuredFilter,
    TierAccessError,
    TierQuery,
)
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

        everything = await stores.full.search(0, by_vector(0, include_past=True))
        assert [(h.record_id, h.band) for h in everything] == [
            (past.record_id, "past"),
            (current.record_id, "current"),
        ]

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


__all__ = ["IndexStoreSuite", "StorePair", "by_filter", "by_vector", "edge"]
