"""Synthetic link scenarios committed to EHRbase, and the edges stored for them (issue 31).

A scenario is data: patients, each with compositions of named entries (built
by ``support.link_compositions``), the episode folder a composition is filed
in, ITEM_TAGs on it, clinician overrides that place an entry in a tier,
LINKs to earlier entries, and relative links between patients. ``commit_scenario`` creates it
on the server and returns what the link builder and the worker need;
``stored_edges`` reads the index back by entry name, so a test compares with
expectations written by hand. Every name, text and code is synthetic.
"""

from __future__ import annotations

import collections
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import asyncpg

from ehr_strata.contracts import EntryRef, RelativeLink
from ehr_strata.index.store import PostgresIndexStore
from ehr_strata.openehr import ItemTag, OpenEhrClient
from ehr_strata.tiers import Override, OverrideSet
from support.link_compositions import (
    MOTHER,
    OBSERVATION,
    Spec,
    build,
    entry_path,
    folder,
    link_target,
)

PLACED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

EdgeKey = tuple[str, str, str, str, int, int, str]
"""(src name, dst name, edge type, source, src tier, dst tier, table)."""


@dataclass(frozen=True)
class Entry:
    """Where an entry of the scenario was committed."""

    ehr_id: UUID
    object_id: UUID
    uid: str
    path: str
    path_name: str | None
    """The name in ``path``; ``None`` for the only entry of its composition."""


@dataclass
class Committed:
    """A scenario on the server."""

    ehrs: dict[str, UUID] = field(default_factory=dict)
    entries: dict[str, Entry] = field(default_factory=dict)
    compositions: dict[str, str] = field(default_factory=dict)
    overrides: list[Override] = field(default_factory=list)
    relative_links: list[RelativeLink] = field(default_factory=list)

    def override_set(self) -> OverrideSet:
        return OverrideSet(tuple(self.overrides))

    @property
    def names(self) -> dict[UUID, str]:
        return {ehr_id: key for key, ehr_id in self.ehrs.items()}


def _code(value: Sequence[str] | None) -> tuple[str, str] | None:
    if value is None:
        return None
    terminology, code = value
    return (str(terminology), str(code))


def _tree(filed: Mapping[str, list[UUID]]) -> dict[str, Any]:
    """A directory with one folder per ``a/b`` path, holding the compositions filed there."""
    root: dict[str, Any] = {}
    for path, items in sorted(filed.items()):
        node = root
        for part in path.split("/"):
            node = node.setdefault(part, {})
        node.setdefault("", []).extend(items)

    def make(name: str, node: dict[str, Any]) -> dict[str, Any]:
        children = [make(k, v) for k, v in sorted(node.items()) if k]
        return folder(name, items=node.get("", ()), folders=children)

    return make("root", root)


async def commit_scenario(
    client: OpenEhrClient, example: Mapping[str, Any], scenario: Mapping[str, Any]
) -> Committed:
    """Create the scenario's EHRs, compositions and directories on the server."""
    committed = Committed()
    for key in scenario["patients"]:
        committed.ehrs[key] = (await client.create_ehr()).ehr_id
    for key, patient in scenario["patients"].items():
        ehr_id = committed.ehrs[key]
        filed: dict[str, list[UUID]] = collections.defaultdict(list)
        for comp_key, comp in patient["compositions"].items():
            entries = comp["entries"]
            named = len(entries) > 1
            specs = [
                Spec(
                    e["name"],
                    code=_code(e.get("code")),
                    relative=bool(e.get("relative", False)),
                    links=tuple(
                        link_target(
                            committed.entries[t].ehr_id,
                            committed.entries[t].object_id,
                            committed.entries[t].path_name,
                        )
                        for t in e.get("links", ())
                    ),
                    text=f"SYNTHETIC {e['name']}",
                )
                for e in entries
            ]
            version = await client.create_composition(ehr_id, build(example, specs))
            object_id = UUID(version.uid.split("::")[0])
            committed.compositions[comp_key] = version.uid
            for e in entries:
                path_name = e["name"] if named else None
                path = entry_path(path_name)
                committed.entries[e["name"]] = Entry(
                    ehr_id, object_id, version.uid, path, path_name
                )
                if "tiers" in e:
                    tiers = frozenset(int(t) for t in e["tiers"])
                    committed.overrides.append(
                        Override(
                            override_id=f"SYNTHETIC-{e['name']}",
                            versioned_object_id=object_id,
                            entry_path=path,
                            archetype_id=OBSERVATION,
                            tiers=tiers,  # type: ignore[arg-type]
                            band="current" if 0 in tiers else None,
                            author="SYNTHETIC author",
                            time=PLACED,
                            reason="SYNTHETIC golden placement",
                        )
                    )
            if comp.get("tags"):
                await client.put_composition_tags(
                    ehr_id,
                    version.uid,
                    [ItemTag(key=t["key"], value=t.get("value")) for t in comp["tags"]],
                )
            if "filed" in comp:
                filed[comp["filed"]].append(object_id)
        if filed:
            await client.create_directory(ehr_id, _tree(filed))
    for link in scenario.get("relatives", ()):
        committed.relative_links.append(
            RelativeLink(
                link_id=link["id"],
                proband_ehr_id=committed.ehrs[link["proband"]],
                relative_ehr_id=committed.ehrs[link["relative"]],
                proband_entries=frozenset(
                    EntryRef(
                        versioned_object_id=committed.entries[n].object_id,
                        entry_path=committed.entries[n].path,
                    )
                    for n in link["entries"]
                ),
                relationship_terminology=MOTHER[0],
                relationship_code=MOTHER[1],
                disclosure_allowed=bool(link.get("disclosure", False)),
            )
        )
    return committed


async def stored_edges(
    store: PostgresIndexStore, committed: Committed
) -> dict[UUID, collections.Counter[EdgeKey]]:
    """Every edge row the store holds for the scenario's EHRs, by carrier EHR and entry name."""
    names: dict[str, str] = {}
    for ehr_id in committed.ehrs.values():
        async for stored in store.iter_records(ehr_id=ehr_id):
            names[stored.record.record_id] = stored.record.name
    found: dict[UUID, collections.Counter[EdgeKey]] = {}
    for ehr_id in committed.ehrs.values():
        async for row in store.iter_edges(ehr_id=ehr_id):
            table = "tier2" if 2 in (row.src_tier, row.dst_tier) else "public"
            key = (
                names[row.edge.src_record_id],
                names[row.edge.dst_record_id],
                row.edge.edge_type,
                row.edge.source,
                row.src_tier,
                row.dst_tier,
                table,
            )
            found.setdefault(row.ehr_id, collections.Counter())[key] += 1
    return found


async def physical_rows(
    admin: asyncpg.Connection, ehr_ids: Iterable[UUID]
) -> dict[str, list[asyncpg.Record]]:
    """The rows of ``public.edges`` and ``tier2.edges`` for ``ehr_ids``, read as superuser."""
    ids = list(ehr_ids)
    return {
        table: await admin.fetch(
            f"SELECT * FROM {table}.edges WHERE ehr_id = ANY($1::uuid[])",
            ids,
        )
        for table in ("public", "tier2")
    }
