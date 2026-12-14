"""The bound on group size of the grouping link sources (issue 31, review of PR #107, #86).

Four sources link every pair of a group: ``same_composition`` (one
composition), ``same_folder`` (one episode folder), ``shared_code`` (one
code) and ``item_tag`` (one tag). A group of ``n`` members gives up to
``n * (n - 1)`` edges. Each source takes ``max_group_size``: a group with more
members than that, not counting members in Tier 2, gives no edge at all; a
group within the bound without its Tier 2 members but over it with them
gives the edges between its other members only. Counting without Tier 2 is
what keeps an edge with no end in Tier 2 independent of Tier 2 records
(project rule 6, ADR-0020): adding or removing a Tier 2 record never adds or
removes such an edge. ``limited`` counts the groups whose edges the bound
held back. An oversized group is skipped without looking at its pairs: the
work is linear in the members, not quadratic.

Without ``max_group_size`` (``None``, the default of each source) nothing is
bounded, as before. Records come from ``support.index_examples``; nothing
here is patient data.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import pytest

from ehr_strata.contracts import CanonicalRecord, Edge, LinkSource, Tier, TierAssignment
from ehr_strata.links.context import SameCompositionSource
from ehr_strata.links.folder import SameFolderSource
from ehr_strata.links.item_tag import ItemTagSource
from ehr_strata.links.shared_code import SharedCodeSource
from ehr_strata.openehr import ItemTag
from support.index_examples import coded, make_assignment, make_record, versioned_object_id

EPISODE = "episodes/e1"
CODE = coded("x1", "SNOMED-CT")
TAG = ItemTag(id=uuid.uuid4(), key="strata-test-episode", value="SYNTHETIC")


def path(i: int) -> str:
    return f"/content[openEHR-EHR-OBSERVATION.minimal.v1,'E{i}']"


def grouped(kind: str, tiers: Sequence[set[Tier]]) -> tuple[list[CanonicalRecord], LinkSource]:
    """One group of ``kind`` whose members are in ``tiers``, and its source bounded at 3."""
    records: list[CanonicalRecord] = []
    for i, _ in enumerate(tiers):
        if kind == "same_composition":
            record = make_record(1, entry_path=path(i))
        else:
            record = make_record(i + 1, codes=[CODE] if kind == "shared_code" else ())
        if kind == "same_folder":
            record = record.model_copy(update={"folder_paths": (EPISODE,)})
        records.append(record)
    source: LinkSource
    if kind == "same_composition":
        source = SameCompositionSource(max_group_size=3)
    elif kind == "same_folder":
        source = SameFolderSource(episode_parent="episodes", max_group_size=3)
    elif kind == "shared_code":
        source = SharedCodeSource(max_group_size=3)
    else:
        tags = {uuid.UUID(versioned_object_id(i + 1)): (TAG,) for i in range(len(tiers))}
        source = ItemTagSource(tags, max_group_size=3)
    return records, source


def assign(records: Sequence[CanonicalRecord], tiers: Sequence[set[Tier]]) -> dict[str, Any]:
    return {r.record_id: make_assignment(r, t) for r, t in zip(records, tiers, strict=True)}


def pairs(edges: Sequence[Edge]) -> set[tuple[str, str]]:
    return {(e.src_record_id, e.dst_record_id) for e in edges}


KINDS = ("same_composition", "same_folder", "shared_code", "item_tag")
ALTERNATING: list[set[Tier]] = [{0}, {1}, {0}, {1}, {0}, {1}]


@pytest.mark.parametrize("kind", KINDS)
def test_a_group_at_the_bound_is_linked(kind: str) -> None:
    tiers = ALTERNATING[:3]
    records, source = grouped(kind, tiers)
    edges = list(source.propose(records, assign(records, tiers)))
    assert edges
    assert source.limited(records, assign(records, tiers)) == 0  # type: ignore[attr-defined]


@pytest.mark.parametrize("kind", KINDS)
def test_a_group_over_the_bound_gives_no_edge_and_is_counted(kind: str) -> None:
    tiers = ALTERNATING[:4]
    records, source = grouped(kind, tiers)
    assert list(source.propose(records, assign(records, tiers))) == []
    assert source.limited(records, assign(records, tiers)) == 1  # type: ignore[attr-defined]


@pytest.mark.parametrize("kind", KINDS)
def test_tier2_members_never_change_the_edges_without_a_tier2_end(kind: str) -> None:
    # Three members outside Tier 2 are within the bound: with or without two
    # Tier 2 members beside them, they are linked the same. The Tier 2 members
    # take the group over the bound, so they get no edge.
    public = ALTERNATING[:3]
    records, source = grouped(kind, public)
    alone = pairs(source.propose(records, assign(records, public)))

    with_tier2 = [*public, {2}, {2}]
    more, bigger = grouped(kind, with_tier2)
    assignments = assign(more, with_tier2)
    edges = list(bigger.propose(more, assignments))
    hidden = {r.record_id for r in more[3:]}

    assert pairs(edges) == alone
    assert not {e for e in edges if {e.src_record_id, e.dst_record_id} & hidden}
    assert bigger.limited(more, assignments) == 1  # type: ignore[attr-defined]


@pytest.mark.parametrize("kind", KINDS)
def test_a_group_over_the_bound_without_its_tier2_members_gives_no_edge(kind: str) -> None:
    tiers = [*ALTERNATING[:4], {2}]
    records, source = grouped(kind, tiers)
    assert list(source.propose(records, assign(records, tiers))) == []


@pytest.mark.parametrize("kind", KINDS)
def test_without_a_bound_every_group_is_linked(kind: str) -> None:
    tiers = ALTERNATING
    records, _ = grouped(kind, tiers)
    unbounded: LinkSource
    if kind == "same_composition":
        unbounded = SameCompositionSource()
    elif kind == "same_folder":
        unbounded = SameFolderSource(episode_parent="episodes")
    elif kind == "shared_code":
        unbounded = SharedCodeSource()
    else:
        tags = {uuid.UUID(versioned_object_id(i + 1)): (TAG,) for i in range(len(tiers))}
        unbounded = ItemTagSource(tags)
    edges = list(unbounded.propose(records, assign(records, tiers)))
    expected = 6 * 5 if kind in ("same_folder", "item_tag") else 2 * 3 * 3
    assert len(edges) == expected


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "3"])
@pytest.mark.parametrize("kind", KINDS)
def test_the_bound_is_a_positive_int(kind: str, bad: object) -> None:
    with pytest.raises((ValueError, TypeError)):
        if kind == "same_composition":
            SameCompositionSource(max_group_size=bad)  # type: ignore[arg-type]
        elif kind == "same_folder":
            SameFolderSource(episode_parent="episodes", max_group_size=bad)  # type: ignore[arg-type]
        elif kind == "shared_code":
            SharedCodeSource(max_group_size=bad)  # type: ignore[arg-type]
        else:
            ItemTagSource({}, max_group_size=bad)  # type: ignore[arg-type]


class _CountingAssignments(Mapping[str, TierAssignment]):
    """Assignments that count how often they are read."""

    def __init__(self, inner: Mapping[str, TierAssignment]) -> None:
        self.inner = inner
        self.reads = 0

    def __getitem__(self, key: str) -> TierAssignment:
        self.reads += 1
        return self.inner[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.inner)

    def __len__(self) -> int:
        return len(self.inner)


@pytest.mark.parametrize("kind", KINDS)
def test_an_oversized_group_costs_linear_work(kind: str) -> None:
    n = 2000
    tiers: list[set[Tier]] = [{0} if i % 2 else {1} for i in range(n)]
    records, _ = grouped(kind, tiers)
    if kind == "same_composition":
        source: LinkSource = SameCompositionSource(max_group_size=64)
    elif kind == "same_folder":
        source = SameFolderSource(episode_parent="episodes", max_group_size=64)
    elif kind == "shared_code":
        source = SharedCodeSource(max_group_size=64)
    else:
        tags = {uuid.UUID(versioned_object_id(i + 1)): (TAG,) for i in range(n)}
        source = ItemTagSource(tags, max_group_size=64)
    assignments = _CountingAssignments(assign(records, tiers))
    assert list(source.propose(records, assignments)) == []
    assert assignments.reads <= 4 * n
