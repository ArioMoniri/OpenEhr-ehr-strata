"""The episode FOLDER link source and folder paths (issue 29, criterion 2).

Criterion 2: compositions in the same episode FOLDER get ``same_folder``
edges. An episode FOLDER is a direct sub-folder of the folder named at
construction (SPEC section 5: the loader files event compositions into
per-episode FOLDERs); the root is never one. A composition filed in a
folder below an episode folder belongs to that episode. The end-to-end check
against EHRbase's directory API is ``tests/integration/test_folder_links.py``.

Folder paths are the names of the nested folders below the root joined by
``/``, the form ``OpenEhrClient.get_directory(path=)`` takes.

Nothing here is patient data; records come from ``support.index_examples``.
"""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Iterable, Sequence
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.contracts import CanonicalRecord, Edge, LinkSource, Tier, TierAssignment
from ehr_strata.links.folder import SameFolderSource, folder_paths_by_composition
from support.index_examples import EHR_A, EHR_B, make_assignment, make_record
from support.link_source_suite import LinkExample, LinkSourceSuite

PROBLEM = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]"
MEDICATION = "/content[openEHR-EHR-INSTRUCTION.medication_order.v3]"


def filed(n: int, *folders: str, path: str = PROBLEM, ehr_id: UUID = EHR_A) -> CanonicalRecord:
    """Return the entry at ``path`` of composition ``n``, filed in ``folders``."""
    record = make_record(n, entry_path=path, ehr_id=ehr_id)
    return record.model_copy(update={"folder_paths": tuple(folders)})


def example_of(layout: Iterable[tuple[CanonicalRecord, Iterable[Tier]]]) -> LinkExample:
    records: list[CanonicalRecord] = []
    assignments: dict[str, TierAssignment] = {}
    for record, tiers in layout:
        records.append(record)
        assignments[record.record_id] = make_assignment(record, tiers)
    return LinkExample(records=tuple(records), assignments=assignments)


def propose(source: SameFolderSource, example: LinkExample) -> list[Edge]:
    return list(source.propose(list(example.records), dict(example.assignments)))


def pairs(edges: Iterable[Edge]) -> set[tuple[str, str]]:
    return {(e.src_record_id, e.dst_record_id) for e in edges}


def both_ways(a: CanonicalRecord, b: CanonicalRecord) -> set[tuple[str, str]]:
    return {(a.record_id, b.record_id), (b.record_id, a.record_id)}


# --- the conformance suite ------------------------------------------------------


class TestSameFolderSourceConforms(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return SameFolderSource(episode_parent="episodes")

    @pytest.fixture
    def example(self) -> LinkExample:
        """Episode e1 holds compositions 1 (Tier 0), 2 (two entries, Tiers 1
        and 0) and 3 (Tier 2); e2 holds 4 and, in a sub-folder, 5. Composition
        6 is in another EHR's e1, 7 in a folder that is not an episode, 8 in
        the episodes folder itself."""
        return example_of(
            [
                (filed(1, "episodes/e1"), {0}),
                (filed(2, "episodes/e1"), {1}),
                (filed(2, "episodes/e1", path=MEDICATION), {0}),
                (filed(3, "episodes/e1"), {2}),
                (filed(4, "episodes/e2"), {1}),
                (filed(5, "episodes/e2/notes"), {0}),
                (filed(6, "episodes/e1", ehr_id=EHR_B), {1}),
                (filed(7, "other/e1"), {1}),
                (filed(8, "episodes"), {1}),
            ]
        )


# --- criterion 2 ----------------------------------------------------------------


def test_compositions_in_the_same_episode_folder_are_linked_both_ways() -> None:
    a, b = filed(1, "episodes/e1"), filed(2, "episodes/e1")
    example = example_of([(a, {0}), (b, {1})])

    edges = propose(SameFolderSource(episode_parent="episodes"), example)

    assert pairs(edges) == both_ways(a, b)
    for edge in edges:
        assert edge.edge_type == "same_folder"
        assert edge.source == "same_folder"
        assert dict(edge.evidence) == {"folder": "episodes/e1"}
        assert edge.weight == 1.0


def test_entries_in_the_same_tier_are_linked_too() -> None:
    """Only shared codes and composition context are limited to links across tiers."""
    a, b = filed(1, "episodes/e1"), filed(2, "episodes/e1")
    example = example_of([(a, {1}), (b, {1})])

    assert pairs(propose(SameFolderSource(episode_parent="episodes"), example)) == both_ways(a, b)


def test_compositions_in_different_episodes_are_not_linked() -> None:
    a, b = filed(1, "episodes/e1"), filed(2, "episodes/e2")
    example = example_of([(a, {0}), (b, {1})])

    assert propose(SameFolderSource(episode_parent="episodes"), example) == []


def test_a_composition_in_a_sub_folder_of_an_episode_belongs_to_the_episode() -> None:
    a, b = filed(1, "episodes/e1"), filed(2, "episodes/e1/results/blood")
    example = example_of([(a, {0}), (b, {1})])

    edges = propose(SameFolderSource(episode_parent="episodes"), example)

    assert pairs(edges) == both_ways(a, b)
    assert {dict(e.evidence)["folder"] for e in edges} == {"episodes/e1"}


def test_folders_that_are_not_episodes_give_no_edge() -> None:
    """The episode parent itself, folders outside it, and the root are no episodes."""
    for folder in ("episodes", "other/e1", "episodes-old/e1", ""):
        a, b = filed(1, folder), filed(2, folder)
        example = example_of([(a, {0}), (b, {1})])
        assert propose(SameFolderSource(episode_parent="episodes"), example) == [], folder


def test_the_episode_parent_is_configuration() -> None:
    a, b = filed(1, "care/2026/e1"), filed(2, "care/2026/e1")
    example = example_of([(a, {0}), (b, {1})])

    assert propose(SameFolderSource(episode_parent="episodes"), example) == []
    nested = propose(SameFolderSource(episode_parent="care/2026"), example)
    assert pairs(nested) == both_ways(a, b)
    assert propose(SameFolderSource(episode_parent="care"), example) != []


def test_an_empty_episode_parent_makes_the_folders_below_the_root_episodes() -> None:
    a, b = filed(1, "e1"), filed(2, "e1/notes")
    example = example_of([(a, {0}), (b, {1})])

    edges = propose(SameFolderSource(episode_parent=""), example)

    assert pairs(edges) == both_ways(a, b)
    assert {dict(e.evidence)["folder"] for e in edges} == {"e1"}


def test_entries_of_one_composition_are_not_linked_by_their_folder() -> None:
    """That relation is ``same_composition``'s."""
    a, b = filed(1, "episodes/e1"), filed(1, "episodes/e1", path=MEDICATION)
    example = example_of([(a, {0}), (b, {1})])

    assert propose(SameFolderSource(episode_parent="episodes"), example) == []


def test_the_same_folder_path_in_two_ehrs_is_not_the_same_folder() -> None:
    a, b = filed(1, "episodes/e1"), filed(2, "episodes/e1", ehr_id=EHR_B)
    example = example_of([(a, {0}), (b, {1})])

    assert propose(SameFolderSource(episode_parent="episodes"), example) == []


def test_two_shared_episodes_give_one_edge_per_episode_and_direction() -> None:
    a = filed(1, "episodes/e1", "episodes/e2")
    b = filed(2, "episodes/e2", "episodes/e1")
    example = example_of([(a, {0}), (b, {1})])

    edges = propose(SameFolderSource(episode_parent="episodes"), example)

    assert sorted((e.src_record_id, dict(e.evidence)["folder"]) for e in edges) == sorted(
        [
            (a.record_id, "episodes/e1"),
            (a.record_id, "episodes/e2"),
            (b.record_id, "episodes/e1"),
            (b.record_id, "episodes/e2"),
        ]
    )


def test_two_folders_of_one_episode_give_one_edge() -> None:
    a = filed(1, "episodes/e1", "episodes/e1/notes")
    b = filed(2, "episodes/e1/results")
    example = example_of([(a, {0}), (b, {1})])

    edges = propose(SameFolderSource(episode_parent="episodes"), example)

    assert len(edges) == 2
    assert pairs(edges) == both_ways(a, b)


# --- what the suite cannot check (ADR-0020) -------------------------------------


def test_weight_does_not_depend_on_how_many_compositions_share_the_folder() -> None:
    a, b = filed(1, "episodes/e1"), filed(2, "episodes/e1")
    crowd = [(filed(n, "episodes/e1"), {2}) for n in range(10, 15)]
    small = example_of([(a, {0}), (b, {1})])
    crowded = example_of([(a, {0}), (b, {1}), *crowd])

    source = SameFolderSource(episode_parent="episodes", weight=0.25)
    in_small = set(propose(source, small))
    in_crowded = {
        e for e in propose(source, crowded) if (e.src_record_id, e.dst_record_id) in both_ways(a, b)
    }

    assert in_small == in_crowded
    assert {e.weight for e in in_small} == {0.25}


def test_name_and_weight_are_configuration() -> None:
    a, b = filed(1, "episodes/e1"), filed(2, "episodes/e1")
    example = example_of([(a, {0}), (b, {1})])

    edges = propose(SameFolderSource(episode_parent="episodes", name="episode", weight=3), example)

    assert {(e.source, e.weight) for e in edges} == {("episode", 3.0)}


@pytest.mark.parametrize("parent", ["/episodes", "episodes/", "a//b", " ", "episodes "])
def test_a_malformed_episode_parent_is_refused(parent: str) -> None:
    with pytest.raises(ValueError, match="episode_parent"):
        SameFolderSource(episode_parent=parent)


@pytest.mark.parametrize("weight", [math.inf, math.nan])
def test_a_weight_that_is_not_finite_is_refused(weight: float) -> None:
    with pytest.raises(ValueError, match="weight"):
        SameFolderSource(episode_parent="episodes", weight=weight)


def test_a_blank_name_is_refused() -> None:
    with pytest.raises(ValueError, match="name"):
        SameFolderSource(episode_parent="episodes", name="")


# --- folder paths from a directory -----------------------------------------------


def _ref(object_id: UUID, *, version: str = "", kind: str = "VERSIONED_COMPOSITION") -> Any:
    return {
        "_type": "OBJECT_REF",
        "namespace": "local",
        "type": kind,
        "id": {"_type": "HIER_OBJECT_ID", "value": f"{object_id}{version}"},
    }


def _folder(name: str, *, items: Sequence[Any] = (), folders: Sequence[Any] = ()) -> Any:
    folder: dict[str, Any] = {
        "_type": "FOLDER",
        "archetype_node_id": "openEHR-EHR-FOLDER.generic.v1",
        "name": {"_type": "DV_TEXT", "value": name},
    }
    if items:
        folder["items"] = list(items)
    if folders:
        folder["folders"] = list(folders)
    return folder


def test_folder_paths_are_the_names_below_the_root_joined_by_slashes() -> None:
    one, two, three = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    directory = _folder(
        "root",
        items=[_ref(three)],
        folders=[
            _folder(
                "episodes",
                folders=[
                    _folder("e1", items=[_ref(one), _ref(two, version="::local.ehrbase.org::2")]),
                    _folder("e2", items=[_ref(two)], folders=[_folder("notes", items=[_ref(one)])]),
                ],
            ),
            _folder("empty"),
        ],
    )

    paths = folder_paths_by_composition(directory)

    assert paths == {
        one: ("episodes/e1", "episodes/e2/notes"),
        two: ("episodes/e1", "episodes/e2"),
    }


def test_folder_paths_ignore_references_that_are_not_compositions() -> None:
    composition, party = uuid.uuid4(), uuid.uuid4()
    directory = _folder(
        "root",
        folders=[_folder("e1", items=[_ref(composition), _ref(party, kind="PARTY")])],
    )

    assert folder_paths_by_composition(directory) == {composition: ("e1",)}


def test_folder_paths_of_an_empty_directory_are_empty() -> None:
    assert folder_paths_by_composition(_folder("root")) == {}


def test_a_folder_whose_name_holds_a_slash_is_left_out_with_its_sub_folders(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A name with ``/`` would give a path that another folder also has.

    EHRbase 2.40.0 accepts a root folder named ``episodes/e2`` beside
    ``episodes`` > ``e2``; both would be ``episodes/e2``, and compositions in
    unrelated folders would look filed together. Such a folder, and every
    folder below it, gets no path; that is logged without the name.
    """
    filed_in_episode, filed_in_slash, below_slash = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    directory = _folder(
        "root",
        folders=[
            _folder("episodes", folders=[_folder("e2", items=[_ref(filed_in_episode)])]),
            _folder(
                "episodes/e2",
                items=[_ref(filed_in_slash)],
                folders=[_folder("notes", items=[_ref(below_slash)])],
            ),
        ],
    )

    with caplog.at_level(logging.DEBUG, logger="ehr_strata.links.folder"):
        paths = folder_paths_by_composition(directory)

    assert paths == {filed_in_episode: ("episodes/e2",)}
    logged = [r for r in caplog.records if r.name == "ehr_strata.links.folder"]
    assert len(logged) == 1
    assert logged[0].levelno == logging.WARNING
    assert "episodes/e2" not in logged[0].getMessage()
    assert "/" in logged[0].getMessage()


def test_compositions_in_a_folder_with_a_slash_and_in_the_episode_it_mimics_are_not_linked() -> (
    None
):
    one, two = uuid.uuid4(), uuid.uuid4()
    directory = _folder(
        "root",
        folders=[
            _folder("episodes", folders=[_folder("e2", items=[_ref(one)])]),
            _folder("episodes/e2", items=[_ref(two)]),
        ],
    )
    paths = folder_paths_by_composition(directory)
    a = filed(1, *paths.get(one, ()))
    b = filed(2, *paths.get(two, ()))
    example = example_of([(a, {0}), (b, {1})])

    assert propose(SameFolderSource(episode_parent="episodes"), example) == []
