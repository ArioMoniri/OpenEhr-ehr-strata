"""Episode FOLDERs: ``same_folder`` edges and folder paths (issue 29, ADR-0020).

The loader files event compositions into per-episode FOLDERs through the
directory API (SPEC section 5). Compositions filed in one episode belong to
one episode of care, and a ``same_folder`` edge links their entries, in both
directions, whatever their tiers. The edge says only that both were filed in
that folder (project rule 4).

**Folder paths.** A composition's folder paths are the paths of the FOLDERs
of its EHR's directory whose ``items`` reference it, each written as the
names of the nested folders below the root joined by ``/``: the form
``OpenEhrClient.get_directory(path=)`` takes. The root has the empty path and
is not listed: a composition filed only in the root has no folder path.
EHRbase 2.40.0 accepts a folder name that holds ``/`` (a root folder named
``episodes/e2`` beside ``episodes`` > ``e2``); its path would be the same as
another folder's, so such a folder is left out together with every folder
below it, and that is logged without the name. Two sibling folders cannot
share a name: EHRbase 2.40.0 refuses that on create and on update of the
directory (400 "Duplicate folder name"), so a path names one folder.
:func:`folder_paths_by_composition` computes them from a directory read
through the client; the flattener puts them in ``CanonicalRecord.folder_paths``,
so the source itself needs no client call (ADR-0020) and its edges can be
rebuilt from the index alone (ADR-0017).

**Episode folders.** Which folders are episodes is configuration: the path of
the folder that holds them, ``episode_parent``. Each direct sub-folder of it
is one episode folder; a composition filed in that sub-folder or in any
folder below it belongs to the episode. ``episode_parent`` itself is not an
episode, nor is any folder outside it, so the root never is. An empty
``episode_parent`` makes the direct sub-folders of the root the episodes.

Folder names are copied verbatim into evidence, which is public for edges
with no end in Tier 2, so they must not encode hereditary information. Each
episode links every pair of its entries, so the edges grow with the square
of its size (a known limit, ADR-0020 amendment).

Folder paths are local to an EHR's directory, so only compositions of the
same EHR are linked; and entries of one composition are not linked by this
source (``same_composition`` links them).
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from typing import Any
from uuid import UUID

from ehr_strata.contracts import CanonicalRecord, Edge, TierAssignment
from ehr_strata.links.groups import bounded, check_bound

__all__ = ["SameFolderSource", "folder_paths_by_composition"]

logger = logging.getLogger(__name__)

# OBJECT_REF types of a FOLDER item that name a composition.
_COMPOSITION_REF_TYPES = frozenset({"VERSIONED_COMPOSITION", "COMPOSITION"})


def folder_paths_by_composition(directory: Mapping[str, Any]) -> dict[UUID, tuple[str, ...]]:
    """Return the folder paths of every composition the directory references.

    Args:
        directory: the root FOLDER of an EHR as canonical JSON, as
            ``OpenEhrClient.get_directory`` returns it in ``body``.

    Returns:
        For each versioned object ID referenced by a folder below the root,
        its folder paths, sorted and distinct. A reference by version UID
        (``<uuid>::<system>::<n>``) counts for its versioned object;
        references of other types (a PARTY, for example) and IDs that are not
        UUIDs are left out. A folder whose name holds ``/`` is left out with
        its sub-folders, and one warning without names says how many were.
    """
    found: dict[UUID, set[str]] = defaultdict(set)
    skipped = 0

    def walk(folder: Mapping[str, Any], path: str) -> None:
        if path:
            for item in folder.get("items") or ():
                object_id = _composition_of(item)
                if object_id is not None:
                    found[object_id].add(path)
        for child in folder.get("folders") or ():
            if not isinstance(child, Mapping):
                continue
            name = (child.get("name") or {}).get("value")
            if not isinstance(name, str) or not name:
                continue
            if "/" in name:
                nonlocal skipped
                skipped += 1
                continue
            walk(child, f"{path}/{name}" if path else name)

    walk(directory, "")
    if skipped:
        logger.warning(
            "%d folder(s) with '/' in the name left out of the folder paths, "
            "with their sub-folders",
            skipped,
        )
    return {object_id: tuple(sorted(paths)) for object_id, paths in found.items()}


def _composition_of(item: Any) -> UUID | None:
    """Return the versioned object ID an OBJECT_REF names, if it is a composition."""
    if not isinstance(item, Mapping):
        return None
    if item.get("type", "VERSIONED_COMPOSITION") not in _COMPOSITION_REF_TYPES:
        return None
    value = (item.get("id") or {}).get("value")
    if not isinstance(value, str):
        return None
    try:
        return UUID(value.split("::", 1)[0])
    except ValueError:
        return None


def _check_folder_path(path: str) -> None:
    if path and (path != path.strip() or any(not part.strip() for part in path.split("/"))):
        raise ValueError(
            "episode_parent must be folder names joined by '/', without a leading "
            "or trailing '/', or empty for the root"
        )


class SameFolderSource:
    """Links the entries of compositions filed in one episode FOLDER, both ways.

    The evidence is ``{"folder": <episode folder path>}``; compositions that
    share two episodes are linked once per episode. The weight is the one
    given at construction, the same for every edge: it does not count the
    compositions in the folder, so an edge with no end in Tier 2 does not
    depend on the Tier 2 records filed beside it (project rule 6).
    """

    def __init__(
        self,
        *,
        episode_parent: str,
        name: str = "same_folder",
        weight: float = 1.0,
        max_group_size: int | None = None,
    ) -> None:
        """Configure the source.

        Args:
            episode_parent: the folder path of the folder whose direct
                sub-folders are the episode folders; ``""`` for the root.
            name: names the source in every edge; distinct between sources.
            weight: the weight of every edge; finite.
            max_group_size: the most entries filed in one episode that are
                linked (``ehr_strata.links.groups``); ``None``: no bound.

        Raises:
            ValueError: if ``episode_parent`` is not a folder path, ``name``
                is blank, ``weight`` is not finite or ``max_group_size`` is
                not a positive int.
        """
        _check_folder_path(episode_parent)
        if not name.strip():
            raise ValueError("name must not be blank")
        if not math.isfinite(weight):
            raise ValueError("weight must be finite")
        self.name = name
        self.episode_parent = episode_parent
        self._prefix = f"{episode_parent}/" if episode_parent else ""
        self._weight = float(weight)
        self._bound = check_bound(max_group_size)

    def episodes(self, record: CanonicalRecord) -> frozenset[str]:
        """Return the paths of the episode folders the record's composition is filed in."""
        found: set[str] = set()
        for path in record.folder_paths:
            if not path.startswith(self._prefix):
                continue
            name = path[len(self._prefix) :].split("/", 1)[0]
            if name.strip():
                found.add(self._prefix + name)
        return frozenset(found)

    def _groups(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[tuple[str, list[CanonicalRecord], bool]]:
        members: dict[tuple[UUID, str], list[CanonicalRecord]] = defaultdict(list)
        for record in records:
            if assignments[record.record_id].tiers:
                for episode in self.episodes(record):
                    members[(record.provenance.ehr_id, episode)].append(record)
        for (_, episode), filed in members.items():
            kept, held = bounded(filed, lambda r: 2 in assignments[r.record_id].tiers, self._bound)
            yield episode, kept, held

    def limited(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> int:
        """The episodes whose edges the bound held back, in whole or in part."""
        return sum(held for _, _, held in self._groups(records, assignments))

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> list[Edge]:
        """Return an edge per direction and episode for entries of different compositions.

        Args:
            records: The records to link, with distinct record IDs.
            assignments: The tier assignment of every record, keyed by record
                ID. A record with no tiers is the end of no edge.
        """
        edges: list[Edge] = []
        for episode, filed, _ in self._groups(records, assignments):
            for src in filed:
                for dst in filed:
                    if _object_id(src) == _object_id(dst):
                        continue
                    edges.append(
                        Edge(
                            src_record_id=src.record_id,
                            dst_record_id=dst.record_id,
                            edge_type="same_folder",
                            source=self.name,
                            evidence={"folder": episode},
                            weight=self._weight,
                        )
                    )
        return edges


def _object_id(record: CanonicalRecord) -> str:
    """Return the versioned object ID of the record's composition."""
    return record.provenance.composition_uid.split("::", 1)[0]
