"""Episode FOLDER edges end to end on EHRbase (issue 29, criterion 2).

Criterion 2: compositions in the same episode FOLDER get ``same_folder``
edges. The test commits synthetic compositions, files them into episode
folders through the directory API, reads the directory back from EHRbase,
turns it into folder paths with ``folder_paths_by_composition``, checks that
EHRbase resolves each path to a folder that holds the composition, and then
checks the edges of ``SameFolderSource``. Nothing is mocked; the test fails,
through the ``stack`` fixture, when the Compose stack is not running.

Every test creates its own EHR. All content is synthetic (see
``support.committed_records``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.contracts import CanonicalRecord, Edge, Tier, TierAssignment
from ehr_strata.links.folder import SameFolderSource, folder_paths_by_composition
from ehr_strata.openehr import CompositionVersion, Ehr, OpenEhrClient, ValidationError
from support.committed_records import commit_synthetic, ensure_template, record_of
from support.index_examples import make_assignment

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


@pytest.fixture
async def client(stack: Any) -> AsyncIterator[OpenEhrClient]:
    async with OpenEhrClient(str(stack.ehrbase_url)) as openehr:
        yield openehr


@pytest.fixture
async def ehr(client: OpenEhrClient, repo_root: Path) -> Ehr:
    await ensure_template(client, repo_root)
    return await client.create_ehr()


def _folder(
    name: str, *, items: Sequence[CompositionVersion] = (), folders: Sequence[Any] = ()
) -> dict[str, Any]:
    folder: dict[str, Any] = {
        "_type": "FOLDER",
        "archetype_node_id": "openEHR-EHR-FOLDER.generic.v1",
        "name": {"_type": "DV_TEXT", "value": name},
    }
    if items:
        folder["items"] = [
            {
                "_type": "OBJECT_REF",
                "namespace": "local",
                "type": "VERSIONED_COMPOSITION",
                "id": {"_type": "HIER_OBJECT_ID", "value": str(item.versioned_object_id)},
            }
            for item in items
        ]
    if folders:
        folder["folders"] = list(folders)
    return folder


def _holds(folder: dict[str, Any], object_id: UUID) -> bool:
    ids = {str(item["id"]["value"]).split("::")[0] for item in folder.get("items", [])}
    return str(object_id) in ids


def _pairs(edges: Sequence[Edge]) -> set[tuple[str, str, str]]:
    return {(e.src_record_id, e.dst_record_id, e.evidence["folder"]) for e in edges}


async def test_compositions_in_the_same_episode_folder_get_same_folder_edges(
    client: OpenEhrClient, ehr: Ehr
) -> None:
    a, b, c, d, e = [await commit_synthetic(client, ehr.ehr_id, f"folder-{n}") for n in "abcde"]
    # episodes/ep-1 holds a and b; episodes/ep-2 holds c and, one level down,
    # d. "misc" is not an episode folder although a and c are both in it; e is
    # filed in the root only.
    root = _folder(
        "root",
        items=[e],
        folders=[
            _folder(
                "episodes",
                folders=[
                    _folder("ep-1", items=[a, b]),
                    _folder("ep-2", items=[c], folders=[_folder("notes", items=[d])]),
                ],
            ),
            _folder("misc", items=[a, c]),
        ],
    )
    await client.create_directory(ehr.ehr_id, root)

    directory = await client.get_directory(ehr.ehr_id)
    assert directory.body is not None
    paths = folder_paths_by_composition(directory.body)

    # CompositionVersion holds a dict and is not hashable: key by versioned object ID.
    expected_paths = {
        a.versioned_object_id: ("episodes/ep-1", "misc"),
        b.versioned_object_id: ("episodes/ep-1",),
        c.versioned_object_id: ("episodes/ep-2", "misc"),
        d.versioned_object_id: ("episodes/ep-2/notes",),
    }
    assert paths == expected_paths
    # The paths are the directory API's own: EHRbase resolves each one to a
    # folder that holds the composition.
    for object_id, folder_paths in expected_paths.items():
        for path in folder_paths:
            sub_folder = await client.get_directory(ehr.ehr_id, path=path)
            assert sub_folder.body is not None
            assert _holds(sub_folder.body, object_id), path

    tiers: dict[UUID, set[Tier]] = {
        a.versioned_object_id: {0},
        b.versioned_object_id: {1},
        c.versioned_object_id: {1},
        d.versioned_object_id: {2},
        e.versioned_object_id: {0},
    }
    records: list[CanonicalRecord] = []
    assignments: dict[str, TierAssignment] = {}
    for stored in (a, b, c, d, e):
        record = await record_of(
            client, stored, folder_paths=paths.get(stored.versioned_object_id, ())
        )
        records.append(record)
        assignments[record.record_id] = make_assignment(record, tiers[stored.versioned_object_id])
    ra, rb, rc, rd, _ = (r.record_id for r in records)

    edges = list(SameFolderSource(episode_parent="episodes").propose(records, assignments))

    assert _pairs(edges) == {
        (ra, rb, "episodes/ep-1"),
        (rb, ra, "episodes/ep-1"),
        (rc, rd, "episodes/ep-2"),
        (rd, rc, "episodes/ep-2"),
    }
    assert {e.edge_type for e in edges} == {"same_folder"}
    # Every edge leads back to two compositions on the server (invariant I2).
    by_id = {r.record_id: r for r in records}
    for edge in edges:
        for end in (edge.src_record_id, edge.dst_record_id):
            provenance = by_id[end].provenance
            found = await client.get_composition(ehr.ehr_id, provenance.composition_uid)
            assert found.uid == provenance.composition_uid


async def test_moving_a_composition_to_another_episode_moves_its_edges(
    client: OpenEhrClient, ehr: Ehr
) -> None:
    a, b, c = [await commit_synthetic(client, ehr.ehr_id, f"move-{n}") for n in "abc"]

    def directory(first: list[CompositionVersion], second: list[CompositionVersion]) -> Any:
        return _folder(
            "root",
            folders=[
                _folder(
                    "episodes",
                    folders=[_folder("ep-1", items=first), _folder("ep-2", items=second)],
                )
            ],
        )

    created = await client.create_directory(ehr.ehr_id, directory([a, b], [c]))

    async def edges() -> set[tuple[str, str, str]]:
        read = await client.get_directory(ehr.ehr_id)
        assert read.body is not None
        paths = folder_paths_by_composition(read.body)
        records = [
            await record_of(client, s, folder_paths=paths.get(s.versioned_object_id, ()))
            for s in (a, b, c)
        ]
        assignments = {r.record_id: make_assignment(r, {1}) for r in records}
        source = SameFolderSource(episode_parent="episodes")
        return _pairs(list(source.propose(records, assignments)))

    ra, rb, rc = [(await record_of(client, s)).record_id for s in (a, b, c)]
    assert await edges() == {(ra, rb, "episodes/ep-1"), (rb, ra, "episodes/ep-1")}

    await client.update_directory(ehr.ehr_id, created.uid, directory([a], [b, c]))

    assert await edges() == {(rb, rc, "episodes/ep-2"), (rc, rb, "episodes/ep-2")}


async def test_a_folder_name_with_a_slash_does_not_join_an_episode(
    client: OpenEhrClient, ehr: Ehr
) -> None:
    """EHRbase accepts a root folder named ``episodes/e2`` beside ``episodes`` > ``e2``.

    Its compositions must not look filed in the episode ``episodes/e2``.
    """
    in_episode, in_slash_folder = [
        await commit_synthetic(client, ehr.ehr_id, f"slash-{n}") for n in "ab"
    ]
    root = _folder(
        "root",
        folders=[
            _folder("episodes", folders=[_folder("e2", items=[in_episode])]),
            _folder("episodes/e2", items=[in_slash_folder]),
        ],
    )
    await client.create_directory(ehr.ehr_id, root)

    read = await client.get_directory(ehr.ehr_id)
    assert read.body is not None
    # EHRbase stored the folder under its name as given.
    assert [f["name"]["value"] for f in read.body["folders"]] == ["episodes", "episodes/e2"]
    paths = folder_paths_by_composition(read.body)

    assert paths == {in_episode.versioned_object_id: ("episodes/e2",)}
    records = [
        await record_of(client, s, folder_paths=paths.get(s.versioned_object_id, ()))
        for s in (in_episode, in_slash_folder)
    ]
    assignments = {r.record_id: make_assignment(r, {1}) for r in records}
    assert list(SameFolderSource(episode_parent="episodes").propose(records, assignments)) == []


async def test_ehrbase_refuses_sibling_folders_with_the_same_name(
    client: OpenEhrClient, ehr: Ehr
) -> None:
    """Sibling names are unique, so a folder path names one folder (ADR-0020 amendment).

    EHRbase 2.40.0 refuses a duplicate name among siblings, on create and on
    update, below the root and directly in it. Names that differ only in case
    or in a trailing space are different names and are accepted; they also
    give different paths. If an upgrade starts accepting duplicates, this test
    fails and ``folder_paths_by_composition`` has to deal with them.
    """
    a, b = [await commit_synthetic(client, ehr.ehr_id, f"dup-{n}") for n in "ab"]

    def nested(first: str, second: str) -> dict[str, Any]:
        return _folder(
            "root",
            folders=[
                _folder("episodes", folders=[_folder(first, items=[a]), _folder(second, items=[b])])
            ],
        )

    in_root = _folder("root", folders=[_folder("e1", items=[a]), _folder("e1", items=[b])])

    for directory in (nested("e1", "e1"), in_root):
        with pytest.raises(ValidationError) as on_create:
            await client.create_directory(ehr.ehr_id, directory)
        assert on_create.value.status == 400
        assert "Duplicate folder name" in on_create.value.server_message

    created = await client.create_directory(ehr.ehr_id, nested("e1", "e2"))
    for directory in (nested("e1", "e1"), in_root):
        with pytest.raises(ValidationError) as on_update:
            await client.update_directory(ehr.ehr_id, created.uid, directory)
        assert on_update.value.status == 400
        assert "Duplicate folder name" in on_update.value.server_message
    # Nothing was changed by the refused updates.
    assert (await client.get_directory(ehr.ehr_id)).uid == created.uid

    updated = await client.update_directory(ehr.ehr_id, created.uid, nested("e1", "E1"))
    read = await client.get_directory(ehr.ehr_id)
    assert read.uid == updated.uid
    assert read.body is not None
    assert folder_paths_by_composition(read.body) == {
        a.versioned_object_id: ("episodes/e1",),
        b.versioned_object_id: ("episodes/E1",),
    }
