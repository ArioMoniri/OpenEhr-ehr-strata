"""ITEM_TAG: ``item_tag`` edges from tags on compositions (issue 29, ADR-0020).

An ITEM_TAG is a key, optionally with a value, that someone attached to a
versioned composition, or to a part of it named by ``target_path``. ITEM_TAG
is experimental in EHRbase and off by default there; the client has its own
switch, ``openehr.item_tags_enabled`` (``docs/openehr-client.md``). Two
entries of one EHR that carry the same tag (the same key and the same value,
or both no value) get an ``item_tag`` edge in each direction, whatever their
tiers. The evidence is the tag key and value and nothing else; the edge says
only that both carry the tag (project rule 4).

A tag without a ``target_path``, or with the composition's root path
``/``, applies to every entry of the composition. A tag with a
``target_path`` applies to the entry at that path or containing it, that is,
an entry whose ``entry_path`` equals the target path or is followed in it by
``/``; a target path outside every entry (``/context``, say) applies to none.
The target path is compared as a literal string: EHRbase 2.40.0 stores it
verbatim and checks its syntax only, and it refuses the flattener's ``#<n>``
ordinal, so a tag cannot address a repeated entry by path (ADR-0020
amendment). Tag keys and values are copied verbatim into evidence, which is
public for edges with no end in Tier 2, so tags must not encode hereditary
information; a composition-level tag applies to all its entries, whatever
their tiers.

Reading tags is I/O, so it happens before the source is built, once per
batch of records (ADR-0020): :func:`read_item_tags` reads them through the
client. With tags switched off in the client, or a server without the tag
endpoints, it returns ``None``, and a source built with ``None`` proposes no
edges and logs that once (at INFO, with no identifiers or tag content).

**These edges cannot be rebuilt from the index alone.** Every other edge type
is recomputed from the canonical records the index stores (ADR-0017), but
tags are not part of a canonical record: rebuilding ``item_tag`` edges needs
the tags read from EHRbase again (ADR-0020).
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Protocol
from uuid import UUID

from ehr_strata.contracts import CanonicalRecord, Edge, TierAssignment
from ehr_strata.links.groups import bounded, check_bound
from ehr_strata.openehr import ItemTag, ItemTagsDisabledError

__all__ = ["ItemTagSource", "TagReader", "read_item_tags"]

logger = logging.getLogger(__name__)

# The paths that name the whole composition.
_ROOT_PATHS = frozenset({"", "/"})


class TagReader(Protocol):
    """What :func:`read_item_tags` needs of the openEHR client."""

    @property
    def item_tags_enabled(self) -> bool:
        """Whether the client may use the tag endpoints."""
        ...

    async def get_composition_tags(
        self, ehr_id: UUID, composition_uid: str | UUID
    ) -> tuple[ItemTag, ...]:
        """Return the tags of a versioned composition."""
        ...


def _versioned_object_id(record: CanonicalRecord) -> UUID | None:
    try:
        return UUID(record.provenance.composition_uid.split("::", 1)[0])
    except ValueError:
        return None


async def read_item_tags(
    client: TagReader, records: Iterable[CanonicalRecord]
) -> dict[UUID, tuple[ItemTag, ...]] | None:
    """Read the tags of the records' compositions, one request per composition.

    Args:
        client: the openEHR client (``OpenEhrClient``).
        records: the records the tag source will be given.

    Returns:
        The tags of each composition, keyed by versioned object ID (a
        composition without tags maps to ``()``), or ``None`` when tags are
        disabled: switched off in the client, in which case nothing is sent,
        or not served by EHRbase. Build ``ItemTagSource`` with the result.

    Raises:
        OpenEhrError: any other failure of the client, such as an unknown EHR.
    """
    if not client.item_tags_enabled:
        return None
    compositions: dict[UUID, UUID] = {}
    for record in records:
        object_id = _versioned_object_id(record)
        if object_id is not None:
            compositions[object_id] = record.provenance.ehr_id
    tags: dict[UUID, tuple[ItemTag, ...]] = {}
    for object_id, ehr_id in sorted(compositions.items(), key=lambda pair: str(pair[0])):
        try:
            tags[object_id] = tuple(await client.get_composition_tags(ehr_id, object_id))
        except ItemTagsDisabledError:
            return None
    return tags


def _applies(target_path: str | None, entry_path: str) -> bool:
    """Whether a tag with ``target_path`` applies to the entry at ``entry_path``."""
    if target_path is None or target_path.strip() in _ROOT_PATHS:
        return True
    return target_path == entry_path or target_path.startswith(entry_path + "/")


class ItemTagSource:
    """Links entries of one EHR that carry the same ITEM_TAG, both ways.

    The evidence is ``{"tag_key": <key>, "tag_value": <value>}``, without
    ``tag_value`` for a tag that has no value; entries that share two tags
    are linked once per tag. The weight is the one given at construction,
    the same for every edge: it does not count the entries that carry the
    tag, so an edge with no end in Tier 2 does not depend on Tier 2 records
    (project rule 6).
    """

    def __init__(
        self,
        tags: Mapping[UUID, Sequence[ItemTag]] | None,
        *,
        name: str = "item_tag",
        weight: float = 1.0,
        max_group_size: int | None = None,
    ) -> None:
        """Configure the source with the tags read beforehand.

        Args:
            tags: the tags of the compositions, keyed by versioned object ID,
                as :func:`read_item_tags` returns them; ``None`` when tags are
                disabled, and the source then proposes nothing. The tags are
                copied.
            name: names the source in every edge; distinct between sources.
            weight: the weight of every edge; finite.
            max_group_size: the most entries carrying one tag that are
                linked (``ehr_strata.links.groups``); ``None``: no bound.

        Raises:
            ValueError: if ``name`` is blank, ``weight`` is not finite or
                ``max_group_size`` is not a positive int.
        """
        if not name.strip():
            raise ValueError("name must not be blank")
        if not math.isfinite(weight):
            raise ValueError("weight must be finite")
        self.name = name
        self._weight = float(weight)
        self._bound = check_bound(max_group_size)
        self._tags: dict[UUID, tuple[tuple[str, str | None, str | None], ...]] | None = None
        if tags is not None:
            self._tags = {
                object_id: tuple(
                    (
                        tag.key,
                        tag.value if tag.value and tag.value.strip() else None,
                        tag.target_path,
                    )
                    for tag in composition_tags
                    if tag.key.strip()
                )
                for object_id, composition_tags in tags.items()
            }
        self._logged_disabled = False

    @property
    def enabled(self) -> bool:
        """Whether the source was given tags; without them it proposes nothing."""
        return self._tags is not None

    def _groups(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[tuple[str, str | None, list[str], bool]]:
        if self._tags is None:
            return
        carriers: dict[tuple[UUID, str, str | None], dict[str, CanonicalRecord]] = defaultdict(dict)
        for record in records:
            object_id = _versioned_object_id(record)
            if object_id is None or not assignments[record.record_id].tiers:
                continue
            for key, value, target_path in self._tags.get(object_id, ()):
                if _applies(target_path, record.provenance.entry_path):
                    carriers[(record.provenance.ehr_id, key, value)][record.record_id] = record
        for (_, key, value), tagged in carriers.items():
            kept, held = bounded(list(tagged), lambda rid: 2 in assignments[rid].tiers, self._bound)
            yield key, value, kept, held

    def limited(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> int:
        """The tags whose edges the bound held back, in whole or in part."""
        return sum(held for _, _, _, held in self._groups(records, assignments))

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> list[Edge]:
        """Return an edge per direction and tag for entries of one EHR with the same tag.

        With tags disabled, return no edge and log that once per source.

        Args:
            records: The records to link, with distinct record IDs.
            assignments: The tier assignment of every record, keyed by record
                ID. A record with no tiers is the end of no edge.
        """
        if self._tags is None:
            if not self._logged_disabled:
                self._logged_disabled = True
                logger.info(
                    "%s: item tags are disabled (openehr.item_tags_enabled is off or "
                    "EHRbase does not serve them); this source proposes no edges",
                    self.name,
                )
            return []
        edges: list[Edge] = []
        for key, value, tagged, _ in self._groups(records, assignments):
            evidence = {"tag_key": key} if value is None else {"tag_key": key, "tag_value": value}
            for src in tagged:
                for dst in tagged:
                    if src == dst:
                        continue
                    edges.append(
                        Edge(
                            src_record_id=src,
                            dst_record_id=dst,
                            edge_type="item_tag",
                            source=self.name,
                            evidence=evidence,
                            weight=self._weight,
                        )
                    )
        return edges
