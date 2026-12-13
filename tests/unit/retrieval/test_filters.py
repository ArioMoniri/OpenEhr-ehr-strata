"""Unit tests for structured filters (issue 33; ADR-0017, ADR-0022).

Criterion 1: numeric predicates (<, <=, =, >=, >, between) compare magnitudes
as numbers and only within the same units.
Criterion 2: code, archetype and time-range filters combine with AND.
Criterion 3: all values are bound parameters; hostile strings leave the
statement unchanged.

The SQL is the index store's (``PostgresIndexStore.search_sql``); the module
under test, ``ehr_strata.retrieval.filters``, is the retrieval side that
checks the filters of a request and builds the queries that carry them. No
database is used here: ``tests/integration/test_filters_sql.py`` runs the same
questions on the real one.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from ehr_strata.contracts import (
    CanonicalRecord,
    Coded,
    QuantityPredicate,
    StructuredFilter,
    Tier,
    TierQuery,
)
from ehr_strata.index.migrations import TIER_SCHEMAS, IndexMeta
from ehr_strata.index.store import PostgresIndexStore
from ehr_strata.retrieval import filters as module
from ehr_strata.retrieval.filters import (
    FilterValueError,
    check_filters,
    compared_fields,
    compared_strings,
    filtered_query,
    matches_all,
)
from support.index_examples import (
    ARCHETYPE,
    EHR_A,
    ENTRY_TIME,
    coded,
    make_record,
    quantity,
)

OTHER_ARCHETYPE = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
T0 = datetime(2026, 11, 1, tzinfo=UTC)
T1 = datetime(2026, 12, 1, tzinfo=UTC)


def predicate(
    operator: str, magnitude: float, magnitude_to: float | None = None, units: str = "mmol/L"
) -> QuantityPredicate:
    return QuantityPredicate(
        name="Result",
        operator=operator,  # type: ignore[arg-type]
        magnitude=magnitude,
        magnitude_to=magnitude_to,
        units=units,
    )


def with_magnitudes(*values: tuple[float, str]) -> CanonicalRecord:
    return make_record(
        1,
        quantities=[
            quantity(magnitude, units, path=f"/data/items[at0001]/value[{i}]")
            for i, (magnitude, units) in enumerate(values)
        ],
    )


def store(tier2_scope: bool = True) -> PostgresIndexStore:
    """A store that is never connected: ``search_sql`` reads only its metadata."""
    meta = IndexMeta(
        embedding_model_id="test/hashing-4",
        embedding_dim=4,
        embedding_type="vector",
        fts_config="simple",
        rules_version=None,
        as_of=None,
        ingestion_watermark=None,
    )
    return PostgresIndexStore(None, meta, tier2_scope, owns_pool=False)


# --- Criterion 1: numbers as numbers, within one unit ---------------------------------------


@pytest.mark.parametrize(
    ("operator", "below", "at", "above"),
    [
        ("<", True, False, False),
        ("<=", True, True, False),
        ("=", False, True, False),
        (">=", False, True, True),
        (">", False, False, True),
    ],
)
def test_each_operator_at_below_and_above_its_bound(
    operator: str, below: bool, at: bool, above: bool
) -> None:
    p = StructuredFilter(quantity=predicate(operator, 7.0))
    assert matches_all([p], with_magnitudes((6.999, "mmol/L"))) is below
    assert matches_all([p], with_magnitudes((7.0, "mmol/L"))) is at
    assert matches_all([p], with_magnitudes((7.001, "mmol/L"))) is above


def test_between_includes_both_bounds() -> None:
    between = StructuredFilter(quantity=predicate("between", 4.0, 7.0))
    for value, expected in ((3.999, False), (4.0, True), (5.5, True), (7.0, True), (7.001, False)):
        assert matches_all([between], with_magnitudes((value, "mmol/L"))) is expected, value
    # A range of one point is allowed and holds that point only.
    point = StructuredFilter(quantity=predicate("between", 4.0, 4.0))
    assert matches_all([point], with_magnitudes((4.0, "mmol/L")))
    assert not matches_all([point], with_magnitudes((4.000001, "mmol/L")))


def test_magnitudes_are_compared_as_numbers_not_as_text() -> None:
    # As text "10" < "9.5" and "100" < "9.5"; as numbers both are above.
    above = StructuredFilter(quantity=predicate(">", 9.5))
    assert matches_all([above], with_magnitudes((10.0, "mmol/L")))
    assert matches_all([above], with_magnitudes((100.0, "mmol/L")))
    assert not matches_all([above], with_magnitudes((9.0, "mmol/L")))
    # Equality is numeric: 7 and 7.0 are one number, -0.0 equals 0.0.
    assert matches_all(
        [StructuredFilter(quantity=predicate("=", 7))], with_magnitudes((7.0, "mmol/L"))
    )
    zero = StructuredFilter(quantity=predicate("=", -0.0))
    assert matches_all([zero], with_magnitudes((0.0, "mmol/L")))
    # Equality is exact on the stored double: 0.1 + 0.2 is not 0.3.
    exact = StructuredFilter(quantity=predicate("=", 0.3))
    assert not matches_all([exact], with_magnitudes((0.1 + 0.2, "mmol/L")))


@pytest.mark.parametrize(
    "other_units",
    [
        "mmol/l",  # case
        "mmol/L ",  # trailing space
        " mmol/L",
        "mmol / L",
        "",  # dimensionless is a unit of its own
        "mg/dL",  # another unit, never converted
    ],
)
def test_a_quantity_in_other_units_never_matches(other_units: str) -> None:
    above = StructuredFilter(quantity=predicate(">", 0.0))
    assert matches_all([above], with_magnitudes((5.0, "mmol/L")))
    assert not matches_all([above], with_magnitudes((5.0, other_units)))


def test_units_are_compared_as_exact_strings_without_normalisation() -> None:
    micro_sign, greek_mu = "\u00b5g/L", "\u03bcg/L"  # look the same, are different
    p = StructuredFilter(quantity=predicate(">", 0.0, units=micro_sign))
    assert matches_all([p], with_magnitudes((1.0, micro_sign)))
    assert not matches_all([p], with_magnitudes((1.0, greek_mu)))
    nfc, nfd = "\u00c5", "A\u030a"  # one letter, two encodings: not equal
    q = StructuredFilter(quantity=predicate(">", 0.0, units=nfc))
    assert not matches_all([q], with_magnitudes((1.0, nfd)))


def test_no_unit_conversion() -> None:
    # 1 g/L is 1000 mg/L, but the filter compares within its own units only.
    in_grams = StructuredFilter(quantity=predicate(">", 500.0, units="mg/L"))
    assert not matches_all([in_grams], with_magnitudes((1.0, "g/L")))


def test_the_predicate_and_its_units_hold_for_one_quantity() -> None:
    # Each quantity is compared on its own: 200 mg/dL is above 7 in mg/dL,
    # 3 mmol/L is not above 7 in mmol/L, and nothing is above 300 mg/dL.
    record = with_magnitudes((3.0, "mmol/L"), (200.0, "mg/dL"))
    assert matches_all([StructuredFilter(quantity=predicate(">", 7.0, units="mg/dL"))], record)
    assert not matches_all([StructuredFilter(quantity=predicate(">", 7.0))], record)
    assert not matches_all(
        [StructuredFilter(quantity=predicate(">", 300.0, units="mg/dL"))], record
    )


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_nan_and_infinite_bounds_are_refused(bad: float) -> None:
    with pytest.raises(ValidationError):
        predicate(">", bad)
    with pytest.raises(ValidationError):
        predicate("between", 0.0, bad)


@pytest.mark.parametrize("bad", ["7", b"7", True, None])
def test_a_bound_that_is_not_a_number_is_refused(bad: object) -> None:
    with pytest.raises(ValidationError):
        predicate(">", bad)  # type: ignore[arg-type]


def test_impossible_quantity_predicates_are_refused_at_construction() -> None:
    with pytest.raises(ValidationError, match="below magnitude"):
        predicate("between", 7.0, 4.0)
    with pytest.raises(ValidationError, match="between"):
        predicate("between", 7.0)
    with pytest.raises(ValidationError, match="between"):
        predicate(">", 7.0, 9.0)
    with pytest.raises(ValidationError, match="name or a code"):
        QuantityPredicate(operator=">", magnitude=1.0, units="mmol/L")


def test_the_store_binds_magnitudes_as_double_precision_beside_their_units() -> None:
    for p in (predicate(">", 7.0), predicate("between", 4.0, 7.0), predicate("=", 7)):
        sql, args = store().search_sql(
            1, filtered_query(EHR_A, [StructuredFilter(quantity=p)], k=5)
        )
        # Every magnitude reaches the server as a float parameter, cast to
        # float8 and compared with the double precision column, inside the
        # same EXISTS as the units condition.
        floats = [a for a in args if isinstance(a, float)]
        assert floats == [p.magnitude] + ([p.magnitude_to] if p.magnitude_to is not None else [])
        quantity_clause = re.search(
            r"EXISTS \(SELECT 1 FROM tier1\.quantities q WHERE (.*?)\)", sql
        )
        assert quantity_clause is not None
        clause = quantity_clause.group(1)
        assert re.search(r"q\.units = \$\d+", clause)
        assert re.search(r"q\.magnitude (<|<=|=|>=|>|BETWEEN) \$\d+::float8", clause)
        assert "::text" not in clause
        assert "mmol/L" not in sql


# --- Criterion 2: conditions combine with AND --------------------------------------------------


def test_an_empty_filter_restricts_nothing() -> None:
    undated = make_record(1, entry_time=None)
    for record in (make_record(1), undated):
        assert matches_all([], record)
        assert matches_all([StructuredFilter()], record)
    sql, args = store().search_sql(1, filtered_query(EHR_A, [StructuredFilter()], k=5))
    assert (sql, args) == store().search_sql(1, filtered_query(EHR_A, [], k=5))


def test_code_archetype_and_time_combine_with_and() -> None:
    wanted = coded("x1")
    everything = StructuredFilter(
        code=wanted, archetype_node_id=ARCHETYPE, time_from=T0, time_to=T1
    )
    good = make_record(1, codes=[wanted], entry_time=ENTRY_TIME)
    assert T0 <= ENTRY_TIME < T1
    assert matches_all([everything], good)
    # Each condition alone can exclude the record.
    assert not matches_all([everything], make_record(1, codes=[coded("x2")]))
    assert not matches_all([everything], make_record(1, codes=[wanted], archetype=OTHER_ARCHETYPE))
    assert not matches_all([everything], make_record(1, codes=[wanted], entry_time=T1))
    assert not matches_all([everything], make_record(1, codes=[wanted], entry_time=None))
    # The same conditions as separate filters mean the same.
    split = [
        StructuredFilter(code=wanted),
        StructuredFilter(archetype_node_id=ARCHETYPE),
        StructuredFilter(time_from=T0, time_to=T1),
    ]
    for record in (
        good,
        make_record(1, codes=[coded("x2")]),
        make_record(1, codes=[wanted], archetype=OTHER_ARCHETYPE),
        make_record(1, codes=[wanted], entry_time=None),
    ):
        assert matches_all(split, record) == matches_all([everything], record)


def test_filters_of_a_tuple_combine_with_and() -> None:
    a, b = coded("x1"), coded("x2")
    both = make_record(1, codes=[a, b])
    only_a = make_record(1, codes=[a])
    assert matches_all([StructuredFilter(code=a), StructuredFilter(code=b)], both)
    assert not matches_all([StructuredFilter(code=a), StructuredFilter(code=b)], only_a)
    # Contradictory filters are legal and select nothing.
    disjoint = [StructuredFilter(time_to=T0), StructuredFilter(time_from=T1)]
    assert not any(
        matches_all(disjoint, make_record(1, entry_time=t)) for t in (T0, ENTRY_TIME, T1)
    )


def test_a_code_matches_among_codes_or_as_the_code_of_a_quantity() -> None:
    hba1c = coded("hba1c", path="/data/items[at0001]/name")
    by_code = StructuredFilter(
        code=Coded(terminology="local", code="hba1c", display=None, path="/x")
    )
    assert matches_all([by_code], make_record(1, codes=[hba1c]))
    assert matches_all([by_code], make_record(1, quantities=[quantity(8.0, code=hba1c)]))
    assert not matches_all([by_code], make_record(1, codes=[coded("hba1c", terminology="LOINC")]))
    assert not matches_all([by_code], make_record(1, codes=[coded("HBA1C")]))


def test_time_from_is_inclusive_and_time_to_exclusive() -> None:
    window = StructuredFilter(time_from=T0, time_to=T1)
    micro = timedelta(microseconds=1)
    for when, expected in (
        (T0 - micro, False),
        (T0, True),
        (T1 - micro, True),
        (T1, False),
    ):
        assert matches_all([window], make_record(1, entry_time=when)) is expected, when
    # The same instant in another offset is the same instant.
    plus_two = timezone(timedelta(hours=2))
    assert matches_all([window], make_record(1, entry_time=T0.astimezone(plus_two)))
    assert not matches_all([window], make_record(1, entry_time=T1.astimezone(plus_two)))


def test_a_record_without_an_entry_time_matches_no_time_filter() -> None:
    undated = make_record(1, entry_time=None)
    assert not matches_all([StructuredFilter(time_from=T0)], undated)
    assert not matches_all([StructuredFilter(time_to=T1)], undated)
    assert matches_all([StructuredFilter(code=None)], undated)


def test_impossible_or_naive_time_ranges_are_refused_at_construction() -> None:
    with pytest.raises(ValidationError, match="after time_from"):
        StructuredFilter(time_from=T1, time_to=T0)
    with pytest.raises(ValidationError, match="after time_from"):
        StructuredFilter(time_from=T0, time_to=T0)
    with pytest.raises(ValidationError):
        StructuredFilter(time_from=datetime(2026, 1, 1))


# --- Criterion 3: bound parameters, hostile strings ---------------------------------------------

HOSTILE: tuple[str, ...] = (
    "'; DROP TABLE tier1.records; --",
    "' OR '1'='1",
    "x') OR true OR ('",
    "$1",
    "$$; DROP SCHEMA tier2 CASCADE; $$",
    "*/ OR 1=1 /*",
    "-- comment",
    '"; DELETE FROM public.meta; --',
    "\\",
    "\\'",
    "%s %(x)s {0}",
    "tier2.records",
    "\n\r\t",
    "\u202e",  # a right-to-left override; NUL is tested separately
    "x" * 10_000,
)
BENIGN = "benign"


def _filter_with(field: str, value: str) -> StructuredFilter:
    match field:
        case "code.terminology":
            return StructuredFilter(
                code=Coded(terminology=value, code="c", display=None, path="/p")
            )
        case "code.code":
            return StructuredFilter(
                code=Coded(terminology="t", code=value, display=None, path="/p")
            )
        case "archetype_node_id":
            return StructuredFilter(archetype_node_id=value)
        case "quantity.name":
            return StructuredFilter(
                quantity=QuantityPredicate(name=value, operator=">", magnitude=1.0, units="u")
            )
        case "quantity.code":
            return StructuredFilter(
                quantity=QuantityPredicate(
                    code=Coded(terminology="t", code=value, display=None, path="/p"),
                    operator="between",
                    magnitude=1.0,
                    magnitude_to=2.0,
                    units="u",
                )
            )
        case "quantity.units":
            return StructuredFilter(
                quantity=QuantityPredicate(name="n", operator="<=", magnitude=1.0, units=value)
            )
    raise AssertionError(field)


FIELDS = (
    "code.terminology",
    "code.code",
    "archetype_node_id",
    "quantity.name",
    "quantity.code",
    "quantity.units",
)


def _queries(filters: list[StructuredFilter]) -> list[TierQuery]:
    return [
        filtered_query(EHR_A, filters, k=7),
        filtered_query(EHR_A, filters, k=7, include_past=True),
        filtered_query(EHR_A, filters, k=7, vector=[0.0, 1.0, 0.0, 0.0]),
        filtered_query(EHR_A, filters, k=7, text="troponin"),
    ]


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("tier", [0, 1, 2])
def test_hostile_strings_leave_the_statement_byte_identical(field: str, tier: Tier) -> None:
    benign = _queries([_filter_with(field, BENIGN), StructuredFilter(time_from=T0)])
    for hostile in HOSTILE:
        attacked = _queries([_filter_with(field, hostile), StructuredFilter(time_from=T0)])
        for good, bad in zip(benign, attacked, strict=True):
            good_sql, good_args = store().search_sql(tier, good)
            bad_sql, bad_args = store().search_sql(tier, bad)
            assert bad_sql.encode() == good_sql.encode()
            # The value travels as a parameter, verbatim, in the same position.
            assert len(bad_args) == len(good_args)
            changed = [
                i for i, (g, b) in enumerate(zip(good_args, bad_args, strict=True)) if g != b
            ]
            assert changed, "the hostile value is not among the arguments"
            assert all(good_args[i] == BENIGN and bad_args[i] == hostile for i in changed)


def test_every_compared_string_is_a_parameter() -> None:
    every = StructuredFilter(
        code=Coded(terminology="T-1", code="C-1", display="D-1", path="/P-1"),
        archetype_node_id="A-1",
        quantity=QuantityPredicate(
            name="N-1",
            code=Coded(terminology="T-2", code="C-2", display="D-2", path="/P-2"),
            operator="between",
            magnitude=1.25,
            magnitude_to=2.5,
            units="U-1",
        ),
        time_from=T0,
        time_to=T1,
    )
    sql, args = store().search_sql(1, filtered_query(EHR_A, [every], k=3))
    assert set(compared_strings(every)) == {"T-1", "C-1", "A-1", "N-1", "T-2", "C-2", "U-1"}
    for value in (*compared_strings(every), 1.25, 2.5, T0, T1, EHR_A, 3):
        assert value in args
    for text in (*compared_strings(every), "1.25", "2.5", "2026", str(EHR_A)):
        assert text not in sql
    # Display and path are not compared, so they are not sent at all.
    for ignored in ("D-1", "/P-1", "D-2", "/P-2"):
        assert ignored not in args
        assert ignored not in sql
    # Every placeholder has an argument, and every argument a placeholder.
    assert {int(n) for n in re.findall(r"\$(\d+)", sql)} == set(range(1, len(args) + 1))


@pytest.mark.parametrize("field", FIELDS)
def test_a_value_the_index_cannot_hold_is_refused(field: str) -> None:
    # PostgreSQL text cannot hold NUL, so no stored value contains one and a
    # filter that compares one can never match. It is refused before any query
    # is built, rather than reaching the database as an encoding error.
    nul = _filter_with(field, "a\x00b")
    with pytest.raises(FilterValueError, match="NUL"):
        check_filters([nul])
    with pytest.raises(FilterValueError, match=field.split(".")[0]):
        filtered_query(EHR_A, [StructuredFilter(), nul], k=5)
    assert issubclass(FilterValueError, ValueError)


def _unvalidated_filter_with(field: str, value: str) -> StructuredFilter:
    """Like ``_filter_with``, but built without validation, so any string gets in."""

    def code(terminology: str, value_: str) -> Coded:
        return Coded.model_construct(terminology=terminology, code=value_, display=None, path="/p")

    def predicate_(**fields: object) -> QuantityPredicate:
        base: dict[str, object] = {
            "name": "n",
            "code": None,
            "operator": ">",
            "magnitude": 1.0,
            "magnitude_to": None,
            "units": "u",
        }
        return QuantityPredicate.model_construct(**{**base, **fields})

    def filter_(**fields: object) -> StructuredFilter:
        base: dict[str, object] = {
            "code": None,
            "archetype_node_id": None,
            "quantity": None,
            "time_from": None,
            "time_to": None,
        }
        return StructuredFilter.model_construct(**{**base, **fields})

    match field:
        case "code.terminology":
            return filter_(code=code(value, "c"))
        case "code.code":
            return filter_(code=code("t", value))
        case "archetype_node_id":
            return filter_(archetype_node_id=value)
        case "quantity.name":
            return filter_(quantity=predicate_(name=value))
        case "quantity.code":
            return filter_(quantity=predicate_(code=code("t", value)))
        case "quantity.units":
            return filter_(quantity=predicate_(units=value))
    raise AssertionError(field)


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b", "\udfff", "\ud83d"])
def test_a_compared_string_the_index_cannot_hold_is_refused_in_every_field(
    field: str, bad: str
) -> None:
    # NUL cannot be stored in PostgreSQL text, and a lone surrogate cannot be
    # encoded as UTF-8 at all; the database answers either with an error, not
    # an empty result. Pydantic refuses lone surrogates in some fields but
    # not in all (``units`` takes them), so the check covers every field,
    # however the filter was built.
    f = _unvalidated_filter_with(field, bad)
    assert bad in compared_strings(f)
    with pytest.raises(FilterValueError, match=re.escape(field.split(".")[0])):
        check_filters([StructuredFilter(), f])


def test_units_with_a_lone_surrogate_pass_validation_and_are_refused_here() -> None:
    surrogate = StructuredFilter(quantity=predicate(">", 1.0, units="mmol\ud800"))
    with pytest.raises(FilterValueError, match=r"quantity\.units.*UTF-8"):
        filtered_query(EHR_A, [surrogate], k=5)


def _replaced(f: StructuredFilter, old: str, new: str) -> StructuredFilter:
    """``f`` with every compared string equal to ``old`` replaced, built without validation."""
    data = f.model_dump()

    def swap(node: object) -> object:
        if isinstance(node, dict):
            return {k: swap(v) for k, v in node.items()}
        return new if node == old else node

    swapped = swap(data)
    assert isinstance(swapped, dict)
    code = swapped["code"] and Coded.model_construct(**swapped["code"])
    q = swapped["quantity"]
    if q is not None:
        q = QuantityPredicate.model_construct(
            **{**q, "code": q["code"] and Coded.model_construct(**q["code"])}
        )
    return StructuredFilter.model_construct(**{**swapped, "code": code, "quantity": q})


def test_the_check_and_compared_strings_read_one_field_list() -> None:
    every = StructuredFilter(
        code=Coded(terminology="T-1", code="C-1", display=None, path="/p"),
        archetype_node_id="A-1",
        quantity=QuantityPredicate(
            name="N-1",
            code=Coded(terminology="T-2", code="C-2", display=None, path="/p"),
            operator=">",
            magnitude=1.0,
            units="U-1",
        ),
    )
    fields = compared_fields(every)
    assert [name for name, _ in fields] == [
        "code.terminology",
        "code.code",
        "archetype_node_id",
        "quantity.name",
        "quantity.code.terminology",
        "quantity.code.code",
        "quantity.units",
    ]
    assert compared_strings(every) == tuple(value for _, value in fields)
    # The check reports a bad value under the name this list gives it.
    for name, value in fields:
        with pytest.raises(FilterValueError, match=re.escape(f": {name} ")):
            check_filters([_replaced(every, value, value + "\x00")])
    assert compared_fields(StructuredFilter()) == ()


def test_nul_in_a_value_that_is_not_compared_does_not_matter() -> None:
    ignored = StructuredFilter(code=Coded(terminology="t", code="c", display="\x00", path="/\x00"))
    assert check_filters([ignored]) == (ignored,)


def test_hostile_strings_pass_the_check_unchanged() -> None:
    for field in FIELDS:
        given = [_filter_with(field, hostile) for hostile in HOSTILE]
        assert check_filters(given) == tuple(given)
    assert check_filters([]) == ()
    assert check_filters(iter([StructuredFilter()])) == (StructuredFilter(),)


# --- Rule 6: the statement of a tier names that tier's tables only -----------------------------

_TABLE = re.compile(r"\b(tier\d|public)\.(\w+)")


@pytest.mark.parametrize("tier", [0, 1, 2])
def test_a_filtered_statement_reads_its_own_tier_only(tier: Tier) -> None:
    every = [_filter_with(field, BENIGN) for field in FIELDS] + [
        StructuredFilter(time_from=T0, time_to=T1)
    ]
    for scope in (True, False):
        for q in _queries(every):
            sql, _ = store(scope).search_sql(tier, q)
            named = set(_TABLE.findall(sql))
            assert named == {
                (TIER_SCHEMAS[tier], "records"),
                (TIER_SCHEMAS[tier], "codes"),
                (TIER_SCHEMAS[tier], "quantities"),
            }, sql


# --- filtered_query ----------------------------------------------------------------------------


def test_filtered_query_carries_the_checked_filters() -> None:
    fs = (StructuredFilter(code=coded("x1")), StructuredFilter(time_from=T0))
    q = filtered_query(EHR_A, iter(fs), k=4)
    assert q == TierQuery(ehr_id=EHR_A, filters=fs, k=4)
    assert filtered_query(EHR_A, fs, k=4, include_past=True).include_past
    assert filtered_query(EHR_A, fs, k=4, text="w").text == "w"
    assert filtered_query(EHR_A, fs, k=4, vector=[1.0, 0, 0, 0]).vector == (1.0, 0.0, 0.0, 0.0)


def test_filtered_query_keeps_the_rules_of_the_query() -> None:
    # The past band is never a semantic entry point (ADR-0013).
    with pytest.raises(ValidationError, match="include_past"):
        filtered_query(EHR_A, [], k=1, vector=[1.0, 0, 0, 0], include_past=True)
    with pytest.raises(ValidationError):
        filtered_query(EHR_A, [], k=0)


def test_the_module_exports_what_it_documents() -> None:
    assert set(module.__all__) == {
        "FilterValueError",
        "check_filters",
        "compared_fields",
        "compared_strings",
        "filtered_query",
        "matches_all",
    }
    for name in module.__all__:
        assert getattr(module, name).__doc__
