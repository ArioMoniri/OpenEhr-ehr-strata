"""Refusals of the asyncpg index store that need no database (issue 94, ADR-0017).

Criterion 1: every method that takes a tier refuses a value outside {0, 1, 2}
with ``ValueError`` before any SQL is built or any connection is used.
Criterion 2: Tier 2 without the scope is ``TierAccessError`` on every route.
Criterion 3: NUL and lone surrogates in a compared string, and in the record
IDs and edge types ``neighbours`` sends, are refused with ``ValueError``
before the database is reached.

The store here has a pool that fails the test when it is used, so a refusal
that comes from the database, or a statement that is run at all, shows up as
an ``AssertionError``. The same behaviour is checked on the real database, for
each role, in ``tests/integration/test_index_store.py``.
"""

from __future__ import annotations

from typing import Any, NoReturn

import pytest

from ehr_strata.contracts import QuantityPredicate, StructuredFilter, TierAccessError, TierQuery
from ehr_strata.index.migrations import IndexMeta
from ehr_strata.index.store import TIERS, PostgresIndexStore
from support.index_examples import (
    EHR_A,
    make_assignment,
    make_record,
    unit_vector,
    versioned_object_id,
)
from support.index_store_suite import BAD_TIERS, UNSTORABLE, assert_refused_tier

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _UntouchablePool:
    """A pool that must never be used."""

    def acquire(self) -> NoReturn:
        raise AssertionError("the store used a connection")

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"the store used the pool: {name}")


def store(tier2_scope: bool = True) -> PostgresIndexStore:
    meta = IndexMeta(
        embedding_model_id="test/hashing-4",
        embedding_dim=4,
        embedding_type="vector",
        fts_config="simple",
        rules_version=None,
        as_of=None,
        ingestion_watermark=None,
    )
    return PostgresIndexStore(_UntouchablePool(), meta, tier2_scope, owns_pool=False)


QUERIES = (
    TierQuery(ehr_id=EHR_A, vector=(1.0, 0.0, 0.0, 0.0), k=3),
    TierQuery(ehr_id=EHR_A, text="word", k=3),
    TierQuery(ehr_id=EHR_A, k=3),
)


async def _outcome(call: Any) -> object:
    try:
        return await call
    except Exception as exc:
        return exc


def test_the_tier_set_is_fixed() -> None:
    assert TIERS == (0, 1, 2)


@pytest.mark.parametrize("scope", [True, False])
@pytest.mark.parametrize("bad", BAD_TIERS, ids=repr)
async def test_a_tier_outside_the_set_is_refused_before_anything_is_built(
    bad: object, scope: bool
) -> None:
    s = store(scope)
    for q in QUERIES:
        with pytest.raises(ValueError, match="tier"):
            s.search_sql(bad, q)  # type: ignore[arg-type]
        assert_refused_tier(await _outcome(s.search(bad, q)))  # type: ignore[arg-type]
    for types in (None, (), ("shared_code",)):
        assert_refused_tier(await _outcome(s.neighbours(["r"], bad, types)))  # type: ignore[arg-type]
    if bad is not None:  # None is "every tier" there
        outcome = await _outcome(_drain(s, bad))
        assert_refused_tier(outcome)


async def _drain(s: PostgresIndexStore, tier: object) -> list[object]:
    return [r async for r in s.iter_records(tier=tier)]  # type: ignore[arg-type]


async def test_tier2_without_the_scope_is_refused_on_every_route() -> None:
    s = store(tier2_scope=False)
    for q in QUERIES:
        with pytest.raises(TierAccessError):
            await s.search(2, q)
    for types in (None, (), ("shared_code",)):
        with pytest.raises(TierAccessError):
            await s.neighbours(["r"], 2, types)
    with pytest.raises(TierAccessError):
        await _drain(s, 2)


@pytest.mark.parametrize("bad", UNSTORABLE, ids=repr)
async def test_tier2_without_the_scope_is_checked_before_the_request_values(bad: str) -> None:
    # The scope is checked before the filters and the strings neighbours sends,
    # so an unstorable value never turns the answer about Tier 2 into a ValueError.
    s = store(tier2_scope=False)
    f = StructuredFilter(
        quantity=QuantityPredicate(name="Result", operator=">", magnitude=1.0, units="u" + bad)
    )
    for q in QUERIES:
        unstorable = q.model_copy(update={"filters": (f,)})
        with pytest.raises(TierAccessError):
            await s.search(2, unstorable)
    with pytest.raises(TierAccessError):
        await s.neighbours(["r" + bad], 2, None)
    with pytest.raises(TierAccessError):
        await s.neighbours(["r"], 2, ["x" + bad])  # type: ignore[list-item]


@pytest.mark.parametrize("bad", UNSTORABLE, ids=repr)
async def test_an_unstorable_string_is_refused_before_the_database(bad: str) -> None:
    f = StructuredFilter(
        quantity=QuantityPredicate(name="Result", operator=">", magnitude=1.0, units="u" + bad)
    )
    for scope in (True, False):
        s = store(scope)
        for tier in (0, 1, 2) if scope else (0, 1):
            q = TierQuery(ehr_id=EHR_A, filters=(f,), k=3)
            with pytest.raises(ValueError, match="units"):
                s.search_sql(tier, q)  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="units"):
                await s.search(tier, q)  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="record_ids"):
                await s.neighbours(["r", "r" + bad], tier, None)  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="edge_types"):
                await s.neighbours(["r"], tier, ["x" + bad])  # type: ignore[arg-type,list-item]


@pytest.mark.parametrize("bad", UNSTORABLE, ids=repr)
async def test_get_record_refuses_an_unstorable_record_id(bad: str) -> None:
    for scope in (True, False):
        with pytest.raises(ValueError, match="record_id"):
            await store(scope).get_record("r" + bad)


@pytest.mark.parametrize("bad", UNSTORABLE, ids=repr)
async def test_write_paths_refuse_an_unstorable_string_before_the_pool_is_touched(
    bad: str,
) -> None:
    s = store()
    record = make_record(1)
    assignment = make_assignment(record, {1})
    with pytest.raises(ValueError, match="versioned_object_id"):
        await s.delete_composition(versioned_object_id(1) + bad)
    with pytest.raises(ValueError, match="rules_version"):
        await s.update_meta(rules_version="v" + bad)
    with pytest.raises(ValueError, match="record_id"):
        forged = record.model_copy(update={"record_id": "r" + bad})
        await s.upsert(forged, make_assignment(forged, {1}), "text", unit_vector(0))
    with pytest.raises(ValueError, match="text"):
        await s.upsert(record, assignment, "t" + bad, unit_vector(0))


@pytest.mark.parametrize("bad", [7, b"r", None], ids=repr)
async def test_neighbours_refuses_a_record_id_that_is_not_a_string(bad: object) -> None:
    with pytest.raises(TypeError, match="record_ids"):
        await store().neighbours([bad], 1, None)  # type: ignore[list-item]


# --- iter_edges (issue 31, review of PR #107) ------------------------------------------------


async def _edges(s: PostgresIndexStore, **kwargs: Any) -> list[object]:
    return [e async for e in s.iter_edges(**kwargs)]


async def test_iter_edges_without_the_scope_is_refused_before_the_pool_is_touched() -> None:
    # The pool fails the test when used: without the scope check, iter_edges
    # would read public.edges and tier2.edges through it.
    s = store(tier2_scope=False)
    for kwargs in ({}, {"ehr_id": EHR_A}, {"edge_types": ("shared_code",)}, {"edge_types": ()}):
        with pytest.raises(TierAccessError):
            await _edges(s, **kwargs)
    # The scope comes first: no other argument turns the refusal into a ValueError.
    for kwargs in ({"batch_size": 0}, {"edge_types": "shared_code"}, {"ehr_id": "x"}):
        with pytest.raises(TierAccessError):
            await _edges(s, **kwargs)


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "10", None], ids=repr)
async def test_iter_edges_refuses_a_batch_size_that_is_not_a_positive_int(bad: object) -> None:
    with pytest.raises(ValueError, match="batch_size"):
        await _edges(store(), batch_size=bad)


@pytest.mark.parametrize("bad", UNSTORABLE, ids=repr)
async def test_iter_edges_refuses_an_unstorable_edge_type(bad: str) -> None:
    with pytest.raises(ValueError, match="edge_types"):
        await _edges(store(), edge_types=["shared_code", "x" + bad])


@pytest.mark.parametrize("bare", ["shared_code", b"shared_code", ""], ids=repr)
async def test_iter_edges_refuses_edge_types_given_as_a_bare_string(bare: object) -> None:
    # A string is a collection of its characters: it would match no type and
    # read as "none of these" instead of failing.
    with pytest.raises(ValueError, match="edge_types"):
        await _edges(store(), edge_types=bare)


@pytest.mark.parametrize(
    "bad", ["not-a-uuid", str(EHR_A), 7, b"\x00" * 16], ids=["text", "uuid text", "int", "bytes"]
)
async def test_iter_edges_refuses_an_ehr_id_that_is_not_a_uuid(bad: object) -> None:
    with pytest.raises(ValueError, match="ehr_id"):
        await _edges(store(), ehr_id=bad)
