"""The ITEM_TAG link source (issue 29, criterion 3).

Criterion 3: with tags disabled the ITEM_TAG source yields nothing and logs
once; with tags it yields ``item_tag`` edges between entries whose
compositions (or the parts of them a tag's ``target_path`` names) carry the
same tag key and value. The run against EHRbase with tags enabled is
``tests/integration/test_item_tag_links.py``.

Tags are read before the source is built (ADR-0020); ``read_item_tags`` does
that. Its handling of a client with tags switched off is tested here with
the real client, which then sends nothing; its handling of a server without
the tag endpoints is tested with a stand-in for the client, because the
Compose stack has the endpoints on.

Nothing here is patient data; records come from ``support.index_examples``.
"""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Iterable, Sequence
from uuid import UUID

import httpx2
import pytest

from ehr_strata.contracts import CanonicalRecord, Edge, LinkSource, Tier, TierAssignment
from ehr_strata.links.item_tag import ItemTagSource, read_item_tags
from ehr_strata.openehr import ItemTag, ItemTagsDisabledError, OpenEhrClient
from support.index_examples import EHR_A, EHR_B, make_assignment, make_record, versioned_object_id
from support.link_source_suite import LinkExample, LinkSourceSuite

PROBLEM = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]"
MEDICATION = "/content[openEHR-EHR-INSTRUCTION.medication_order.v3]"
LOGGER = "ehr_strata.links.item_tag"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def entry(n: int, path: str = PROBLEM, *, ehr_id: UUID = EHR_A) -> CanonicalRecord:
    return make_record(n, entry_path=path, ehr_id=ehr_id)


def object_id(n: int) -> UUID:
    return UUID(versioned_object_id(n))


def tag(key: str, value: str | None = None, *, target_path: str | None = None) -> ItemTag:
    return ItemTag(id=uuid.uuid4(), key=key, value=value, target_path=target_path)


def example_of(
    layout: Iterable[tuple[CanonicalRecord, Iterable[Tier]]],
) -> tuple[list[CanonicalRecord], dict[str, TierAssignment]]:
    records: list[CanonicalRecord] = []
    assignments: dict[str, TierAssignment] = {}
    for record, tiers in layout:
        records.append(record)
        assignments[record.record_id] = make_assignment(record, tiers)
    return records, assignments


def pairs(edges: Iterable[Edge]) -> set[tuple[str, str]]:
    return {(e.src_record_id, e.dst_record_id) for e in edges}


def both_ways(a: CanonicalRecord, b: CanonicalRecord) -> set[tuple[str, str]]:
    return {(a.record_id, b.record_id), (b.record_id, a.record_id)}


# --- the conformance suite ------------------------------------------------------

SUITE_TAGS: dict[UUID, Sequence[ItemTag]] = {
    object_id(1): [tag("episode", "e1")],
    object_id(2): [tag("episode", "e1"), tag("reviewed")],
    object_id(3): [tag("episode", "e1")],
    object_id(4): [tag("reviewed")],
    object_id(5): [tag("episode", "e1")],
    object_id(6): [tag("episode", "e2", target_path=MEDICATION)],
}


class TestItemTagSourceConforms(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return ItemTagSource(SUITE_TAGS)

    @pytest.fixture
    def example(self) -> LinkExample:
        """Compositions 1 (Tier 0), 2 (Tier 1) and 3 (Tier 2) share
        ``episode=e1``; 2 and 4 (Tier 0) share ``reviewed``; 5 has
        ``episode=e1`` in EHR B; 6 tags only its medication entry."""
        records, assignments = example_of(
            [
                (entry(1), {0}),
                (entry(2), {1}),
                (entry(3), {2}),
                (entry(4), {0}),
                (entry(5, ehr_id=EHR_B), {1}),
                (entry(6), {0}),
                (entry(6, MEDICATION), {1}),
            ]
        )
        return LinkExample(records=tuple(records), assignments=assignments)


# --- criterion 3: tags on -------------------------------------------------------


def test_entries_whose_compositions_share_a_tag_are_linked_both_ways() -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    source = ItemTagSource(
        {object_id(1): [tag("episode", "e1")], object_id(2): [tag("episode", "e1")]}
    )

    edges = list(source.propose(records, assignments))

    assert pairs(edges) == both_ways(a, b)
    for edge in edges:
        assert edge.edge_type == "item_tag"
        assert edge.source == "item_tag"
        assert dict(edge.evidence) == {"tag_key": "episode", "tag_value": "e1"}
        assert edge.weight == 1.0


def test_a_tag_without_a_value_is_evidence_by_its_key() -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {0})])
    source = ItemTagSource({object_id(1): [tag("reviewed")], object_id(2): [tag("reviewed", "")]})

    edges = list(source.propose(records, assignments))

    assert pairs(edges) == both_ways(a, b)
    assert {tuple(sorted(e.evidence.items())) for e in edges} == {(("tag_key", "reviewed"),)}


def test_the_same_key_with_another_value_is_not_the_same_tag() -> None:
    a, b, c = entry(1), entry(2), entry(3)
    records, assignments = example_of([(a, {0}), (b, {1}), (c, {1})])
    source = ItemTagSource(
        {
            object_id(1): [tag("episode", "e1")],
            object_id(2): [tag("episode", "e2")],
            object_id(3): [tag("episode")],
        }
    )

    assert list(source.propose(records, assignments)) == []


def test_untagged_compositions_are_not_linked() -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    source = ItemTagSource({object_id(1): [tag("episode", "e1")]})

    assert list(source.propose(records, assignments)) == []


def test_a_tag_with_a_target_path_applies_to_the_entry_at_or_above_it() -> None:
    problem, medication, other = entry(1), entry(1, MEDICATION), entry(2)
    records, assignments = example_of([(problem, {0}), (medication, {1}), (other, {1})])
    source = ItemTagSource(
        {
            object_id(1): [tag("checked", "yes", target_path=f"{MEDICATION}/activities[at0001]")],
            object_id(2): [tag("checked", "yes")],
        }
    )

    assert pairs(source.propose(records, assignments)) == both_ways(medication, other)


def test_a_tag_on_the_composition_root_path_applies_to_every_entry() -> None:
    problem, medication, other = entry(1), entry(1, MEDICATION), entry(2)
    records, assignments = example_of([(problem, {0}), (medication, {1}), (other, {1})])
    source = ItemTagSource(
        {
            object_id(1): [tag("checked", "yes", target_path="/")],
            object_id(2): [tag("checked", "yes")],
        }
    )

    got = pairs(source.propose(records, assignments))

    assert both_ways(problem, other) <= got
    assert both_ways(medication, other) <= got


def test_a_target_path_that_names_no_entry_applies_to_none() -> None:
    problem, other = entry(1), entry(2)
    records, assignments = example_of([(problem, {0}), (other, {1})])
    source = ItemTagSource(
        {
            object_id(1): [tag("checked", "yes", target_path="/context")],
            object_id(2): [tag("checked", "yes")],
        }
    )

    assert list(source.propose(records, assignments)) == []


def test_a_prefix_of_a_path_segment_is_not_the_entry() -> None:
    """A target path is in an entry only when the entry path is followed by ``/``.

    The flattener writes a repeated entry with an ordinal, ``<path>#2``
    (#16), so the path of the first entry is a string prefix of the
    second's. A tag on a node of the second entry is not on the first, and a
    tag on a node of the first is not on the second.
    """
    first_path = "/content[openEHR-EHR-SECTION.adhoc.v1]/items[openEHR-EHR-OBSERVATION.lab.v1]"
    second_path = f"{first_path}#2"
    assert second_path.startswith(first_path)
    first, second, other = entry(1, first_path), entry(1, second_path), entry(2)
    records, assignments = example_of([(first, {0}), (second, {1}), (other, {1})])

    on_second = ItemTagSource(
        {
            object_id(1): [tag("k", "v", target_path=f"{second_path}/data[at0001]")],
            object_id(2): [tag("k", "v")],
        }
    )
    on_first = ItemTagSource(
        {
            object_id(1): [tag("k", "v", target_path=f"{first_path}/data[at0001]")],
            object_id(2): [tag("k", "v")],
        }
    )

    assert pairs(on_second.propose(records, assignments)) == both_ways(second, other)
    assert pairs(on_first.propose(records, assignments)) == both_ways(first, other)


def test_a_blank_tag_key_gives_no_edge() -> None:
    """``ItemTag`` refuses an empty key but not one of spaces; such a tag is ignored."""
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    blank = [tag("   ", "v")]
    source = ItemTagSource({object_id(1): blank, object_id(2): blank})

    assert list(source.propose(records, assignments)) == []


def test_a_whitespace_only_tag_value_counts_as_no_value() -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    source = ItemTagSource({object_id(1): [tag("seen", "  ")], object_id(2): [tag("seen")]})

    edges = list(source.propose(records, assignments))

    assert pairs(edges) == both_ways(a, b)
    for edge in edges:
        assert dict(edge.evidence) == {"tag_key": "seen"}
        for key, value in edge.evidence.items():
            assert key.strip() and value.strip()


def test_entries_of_one_tagged_composition_are_linked_to_each_other() -> None:
    problem, medication = entry(1), entry(1, MEDICATION)
    records, assignments = example_of([(problem, {0}), (medication, {0})])
    source = ItemTagSource({object_id(1): [tag("episode", "e1")]})

    assert pairs(source.propose(records, assignments)) == both_ways(problem, medication)


def test_the_same_tag_in_two_ehrs_does_not_link_them() -> None:
    a, b = entry(1), entry(2, ehr_id=EHR_B)
    records, assignments = example_of([(a, {0}), (b, {1})])
    source = ItemTagSource(
        {object_id(1): [tag("episode", "e1")], object_id(2): [tag("episode", "e1")]}
    )

    assert list(source.propose(records, assignments)) == []


def test_a_tag_repeated_on_a_composition_gives_one_edge_per_direction() -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    source = ItemTagSource(
        {
            object_id(1): [tag("episode", "e1"), tag("episode", "e1")],
            object_id(2): [tag("episode", "e1")],
        }
    )

    assert len(list(source.propose(records, assignments))) == 2


def test_two_shared_tags_give_one_edge_per_tag_and_direction() -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    shared = [tag("episode", "e1"), tag("reviewed")]
    source = ItemTagSource({object_id(1): shared, object_id(2): list(reversed(shared))})

    assert len(list(source.propose(records, assignments))) == 4


def test_weight_does_not_depend_on_how_many_compositions_carry_the_tag() -> None:
    a, b = entry(1), entry(2)
    crowd = [(entry(n), {2}) for n in range(10, 15)]
    tags = {object_id(n): [tag("episode", "e1")] for n in [1, 2, *range(10, 15)]}
    source = ItemTagSource(tags, weight=0.5)

    small = set(source.propose(*example_of([(a, {0}), (b, {1})])))
    crowded = {
        e
        for e in source.propose(*example_of([(a, {0}), (b, {1}), *crowd]))
        if (e.src_record_id, e.dst_record_id) in both_ways(a, b)
    }

    assert small == crowded
    assert {e.weight for e in small} == {0.5}


def test_name_and_weight_are_configuration() -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    tags = {object_id(1): [tag("k")], object_id(2): [tag("k")]}

    edges = list(ItemTagSource(tags, name="tags", weight=2).propose(records, assignments))

    assert {(e.source, e.weight) for e in edges} == {("tags", 2.0)}


@pytest.mark.parametrize("weight", [math.inf, math.nan])
def test_a_weight_that_is_not_finite_is_refused(weight: float) -> None:
    with pytest.raises(ValueError, match="weight"):
        ItemTagSource({}, weight=weight)


def test_a_blank_name_is_refused() -> None:
    with pytest.raises(ValueError, match="name"):
        ItemTagSource({}, name=" ")


def test_the_tags_given_are_copied_at_construction() -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    tags: dict[UUID, list[ItemTag]] = {object_id(1): [tag("k")], object_id(2): [tag("k")]}
    source = ItemTagSource(tags)
    before = set(source.propose(records, assignments))

    tags[object_id(1)].clear()

    assert set(source.propose(records, assignments)) == before


# --- criterion 3: tags off ------------------------------------------------------


def test_with_tags_disabled_the_source_yields_nothing_and_logs_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    a, b = entry(1), entry(2)
    records, assignments = example_of([(a, {0}), (b, {1})])
    source = ItemTagSource(None)
    assert not source.enabled

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        for _ in range(3):
            assert list(source.propose(records, assignments)) == []

    logged = [r for r in caplog.records if r.name == LOGGER]
    assert len(logged) == 1
    (record,) = logged
    assert record.levelno in (logging.INFO, logging.WARNING)
    message = record.getMessage()
    assert "item_tag" in message
    for record_ in records:
        assert record_.record_id not in message
        assert str(record_.provenance.ehr_id) not in message
        assert record_.provenance.composition_uid.split("::")[0] not in message


def test_each_disabled_source_logs_once(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=LOGGER):
        for _ in range(2):
            source = ItemTagSource(None)
            list(source.propose([], {}))
            list(source.propose([], {}))

    assert len([r for r in caplog.records if r.name == LOGGER]) == 2


def test_an_enabled_source_does_not_log(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        list(ItemTagSource({}).propose(*example_of([(entry(1), {0})])))

    assert [r for r in caplog.records if r.name == LOGGER] == []


@pytest.mark.anyio
async def test_read_item_tags_with_the_client_switch_off_reads_nothing() -> None:
    sent: list[object] = []

    def refuse(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        raise AssertionError("no request may be sent")

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(refuse))
    async with OpenEhrClient("http://ehrbase.invalid/ehrbase", http=http) as client:
        assert await read_item_tags(client, [entry(1), entry(2)]) is None
    await http.aclose()
    assert sent == []


class _ServerWithoutTags:
    """Stands in for a client whose server has no tag endpoints (404)."""

    item_tags_enabled = True

    def __init__(self) -> None:
        self.calls = 0

    async def get_composition_tags(
        self, ehr_id: UUID, composition_uid: str | UUID
    ) -> tuple[ItemTag, ...]:
        self.calls += 1
        raise ItemTagsDisabledError("GET ... -> 404", status=404)


class _ServerWithTags:
    """Stands in for a client and records what it is asked for."""

    item_tags_enabled = True

    def __init__(self, tags: dict[UUID, tuple[ItemTag, ...]]) -> None:
        self.tags = tags
        self.asked: list[tuple[UUID, str | UUID]] = []

    async def get_composition_tags(
        self, ehr_id: UUID, composition_uid: str | UUID
    ) -> tuple[ItemTag, ...]:
        self.asked.append((ehr_id, composition_uid))
        return self.tags.get(UUID(str(composition_uid)), ())


@pytest.mark.anyio
async def test_read_item_tags_with_a_server_without_tags_is_disabled() -> None:
    client = _ServerWithoutTags()

    assert await read_item_tags(client, [entry(1), entry(2)]) is None
    assert client.calls == 1


@pytest.mark.anyio
async def test_read_item_tags_reads_each_composition_once() -> None:
    tags = {object_id(1): (tag("k", "v"),)}
    client = _ServerWithTags(tags)
    records = [entry(1), entry(1, MEDICATION), entry(2), entry(3, ehr_id=EHR_B)]

    read = await read_item_tags(client, records)

    assert read == {object_id(1): (tags[object_id(1)][0],), object_id(2): (), object_id(3): ()}
    assert sorted(client.asked, key=str) == sorted(
        [(EHR_A, object_id(1)), (EHR_A, object_id(2)), (EHR_B, object_id(3))], key=str
    )


@pytest.mark.anyio
async def test_read_item_tags_of_no_records_reads_nothing() -> None:
    client = _ServerWithTags({})

    assert await read_item_tags(client, []) == {}
    assert client.asked == []
