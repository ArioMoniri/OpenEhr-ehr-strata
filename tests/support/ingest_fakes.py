"""Stand-ins for EHRbase and the index store, for the unit tests of ``ehr_strata.ingest``.

The unit tests check the worker's own logic: what it writes, what it skips,
how it moves the watermark and what it does when one composition fails. The
real EHRbase and the real store are exercised by
``tests/integration/test_ingest.py``; nothing here replaces those tests.

``FakeCdr`` keeps versions of compositions in memory and answers the two AQL
queries of ``ehr_strata.ingest.changes`` (it tells them apart by their
parameters, as the real server sees them) and ``get_composition`` by version
UID. As in EHRbase 2.40.0, AQL sees only the latest version of each live
composition, a deleted composition disappears from AQL, and every version
that was not deleted stays readable by its version UID.

``RecordingStore`` is the in-memory reference store with the methods beyond
the protocol that the worker and the link builder use, ``meta``,
``update_meta``, ``iter_records`` and ``iter_edges``, and a count of every
write.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from ehr_strata.contracts import CanonicalRecord, Edge, EdgeType, Tier, TierAssignment
from ehr_strata.index.migrations import IndexMeta
from ehr_strata.index.store import StoredEdge, StoredRecord
from ehr_strata.openehr import (
    AqlColumn,
    AqlResult,
    CompositionDeletedError,
    CompositionFormat,
    CompositionVersion,
    ServerError,
)
from support.memory_index_store import MemoryIndexStore

SYSTEM_ID = "local.ehrbase.org"
CHANGE_COLUMNS = ("ehr_id", "uid", "committed", "change_type")
LIVE_COLUMNS = ("ehr_id", "uid", "committed")
_CHANGE_CODES = {1: "249"}


def _dv_date_time(moment: datetime) -> dict[str, str]:
    """A commit time as EHRbase returns it: trailing zeros of the fraction dropped, ``Z``."""
    text = moment.isoformat(timespec="microseconds").replace("+00:00", "Z")
    head, _, rest = text.partition(".")
    fraction = rest.partition("Z")[0]
    fraction = fraction.rstrip("0")
    return {"_type": "DV_DATE_TIME", "value": f"{head}.{fraction or '0'}Z"}


@dataclass
class _Version:
    ehr_id: UUID
    object_id: UUID
    number: int
    committed: datetime
    body: dict[str, Any] | None
    """``None`` for a deletion."""

    @property
    def uid(self) -> str:
        return f"{self.object_id}::{SYSTEM_ID}::{self.number}"


@dataclass
class FakeCdr:
    """Versions of compositions in memory, answering the worker's queries."""

    versions: list[_Version] = field(default_factory=list)
    queries: list[tuple[str, dict[str, Any], int | None]] = field(default_factory=list)
    fetched: list[str] = field(default_factory=list)
    failing: set[str] = field(default_factory=set)
    """Version UIDs whose fetch answers 500."""
    vanishing: set[str] = field(default_factory=set)
    """Version UIDs whose fetch answers 204, as if deleted after the live listing."""

    def _latest(self, object_id: UUID) -> _Version:
        return max((v for v in self.versions if v.object_id == object_id), key=lambda v: v.number)

    def _with_uid(self, body: Mapping[str, Any], uid: str) -> dict[str, Any]:
        stored = copy.deepcopy(dict(body))
        if stored.get("_type") == "COMPOSITION":
            stored["uid"] = {"_type": "OBJECT_VERSION_ID", "value": uid}
        return stored

    def commit(self, ehr_id: UUID, body: Mapping[str, Any], committed: datetime) -> str:
        """Store a new composition; return its version UID."""
        version = _Version(ehr_id, uuid.uuid4(), 1, committed, None)
        version.body = self._with_uid(body, version.uid)
        self.versions.append(version)
        return version.uid

    def update(self, uid: str, body: Mapping[str, Any], committed: datetime) -> str:
        """Store a new version of the composition of ``uid``; return its version UID."""
        latest = self._latest(UUID(uid.split("::")[0]))
        version = _Version(latest.ehr_id, latest.object_id, latest.number + 1, committed, None)
        version.body = self._with_uid(body, version.uid)
        self.versions.append(version)
        return version.uid

    def delete(self, uid: str, committed: datetime) -> None:
        """Delete the composition of ``uid``."""
        latest = self._latest(UUID(uid.split("::")[0]))
        self.versions.append(
            _Version(latest.ehr_id, latest.object_id, latest.number + 1, committed, None)
        )

    def _live(self) -> list[_Version]:
        objects = {v.object_id for v in self.versions}
        latest = [self._latest(object_id) for object_id in objects]
        return [v for v in latest if v.body is not None]

    async def query(
        self,
        q: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        offset: int | None = None,
        fetch: int | None = None,
    ) -> AqlResult:
        """Answer the change query (it has ``$from``) or the live listing (it has none)."""
        params = dict(parameters or {})
        self.queries.append((q, params, fetch))
        # A reader whose keyset does not advance would page forever.
        assert len(self.queries) < 1000, "too many AQL queries: does the keyset advance?"
        assert offset is None, "the worker pages by keyset, never by offset"
        live = self._live()
        if "from" in params:
            start = datetime.fromisoformat(params["from"])
            rows = sorted(
                (v for v in live if v.committed >= start), key=lambda v: (v.committed, v.uid)
            )
            if "after_time" in params:
                after = (datetime.fromisoformat(params["after_time"]), params["after_uid"])
                rows = [v for v in rows if (v.committed, v.uid) > after]
            columns = CHANGE_COLUMNS
            values = [
                (
                    str(v.ehr_id),
                    v.uid,
                    _dv_date_time(v.committed),
                    _CHANGE_CODES.get(v.number, "251"),
                )
                for v in rows
            ]
        else:
            rows = sorted(live, key=lambda v: v.uid)
            if "after_uid" in params:
                rows = [v for v in rows if v.uid > params["after_uid"]]
            columns = LIVE_COLUMNS
            values = [(str(v.ehr_id), v.uid, _dv_date_time(v.committed)) for v in rows]
        if fetch is not None:
            values = values[:fetch]
        return AqlResult(
            columns=tuple(AqlColumn(name=name) for name in columns),
            rows=tuple(values),
        )

    async def get_composition(self, ehr_id: UUID, uid: str | UUID) -> CompositionVersion:
        """Return the version ``uid``; a deletion raises as the real client does."""
        uid = str(uid)
        self.fetched.append(uid)
        if uid in self.vanishing:
            raise CompositionDeletedError(
                "GET -> 204: the composition has been deleted", status=204
            )
        if uid in self.failing:
            raise ServerError(
                "GET /rest/openehr/v1/ehr/{ehr_id}/composition/{uid} -> 500 Internal Server Error",
                status=500,
            )
        (version,) = [v for v in self.versions if v.uid == uid and v.ehr_id == ehr_id]
        if version.body is None:
            raise CompositionDeletedError(
                "GET -> 204: the composition has been deleted", status=204
            )
        return CompositionVersion(
            uid=uid,
            ehr_id=ehr_id,
            format=CompositionFormat.CANONICAL,
            body=copy.deepcopy(version.body),
        )


class RecordingStore(MemoryIndexStore):
    """The in-memory reference store with ``meta``, ``update_meta``, ``iter_records``.

    ``writes`` counts every call that changes something: ``upsert``,
    ``delete_composition``, ``replace_edges`` and ``update_meta``.
    ``fail_upsert_after`` makes the n-th upsert from now (1-based) raise
    ``RuntimeError``, to stand for a crash between two writes. ``refused``
    holds record IDs whose upsert with tiers is refused with ``ValueError``,
    as the real store refuses a vector it cannot store.
    ``fail_edges_after`` does for ``replace_edges`` what ``fail_upsert_after``
    does for ``upsert``. ``edge_calls`` lists the EHR of every
    ``replace_edges`` call that was made.
    """

    def __init__(self, dim: int, model_id: str) -> None:
        super().__init__(dim)
        self._meta = IndexMeta(
            embedding_model_id=model_id,
            embedding_dim=dim,
            embedding_type="vector",
            fts_config="simple",
            rules_version=None,
            as_of=None,
            ingestion_watermark=None,
        )
        self.writes = 0
        self.fail_upsert_after: int | None = None
        self.fail_edges_after: int | None = None
        self.refused: set[str] = set()
        self.edge_calls: list[UUID] = []

    async def upsert(
        self, rec: CanonicalRecord, asg: TierAssignment, text: str, vector: Sequence[float]
    ) -> None:
        if self.fail_upsert_after is not None:
            self.fail_upsert_after -= 1
            if self.fail_upsert_after == 0:
                self.fail_upsert_after = None
                raise RuntimeError("simulated crash")
        if rec.record_id in self.refused and asg.tiers:
            raise ValueError("vector refused")
        self.writes += 1
        await super().upsert(rec, asg, text, vector)

    async def delete_composition(self, versioned_object_id: str) -> int:
        self.writes += 1
        return await super().delete_composition(versioned_object_id)

    async def replace_edges(self, ehr_id: UUID, edges: Iterable[Edge]) -> None:
        if self.fail_edges_after is not None:
            self.fail_edges_after -= 1
            if self.fail_edges_after == 0:
                self.fail_edges_after = None
                raise RuntimeError("simulated crash")
        self.writes += 1
        self.edge_calls.append(ehr_id)
        await super().replace_edges(ehr_id, edges)

    async def iter_edges(
        self,
        *,
        ehr_id: UUID | None = None,
        edge_types: Collection[EdgeType] | None = None,
        batch_size: int = 1000,
    ) -> AsyncIterator[StoredEdge]:
        """Yield the stored edge rows, as ``PostgresIndexStore.iter_edges`` does."""
        for row in list(self._state.edges):
            if ehr_id is not None and row.ehr_id != ehr_id:
                continue
            if edge_types is not None and row.edge.edge_type not in edge_types:
                continue
            yield StoredEdge(row.ehr_id, row.edge, row.src_tier, row.dst_tier)

    def edge_rows(self) -> list[StoredEdge]:
        """Every stored edge row (synchronously)."""
        return [StoredEdge(r.ehr_id, r.edge, r.src_tier, r.dst_tier) for r in self._state.edges]

    async def meta(self) -> IndexMeta:
        return self._meta

    async def update_meta(
        self,
        *,
        rules_version: str | None,
        as_of: datetime | None,
        ingestion_watermark: datetime | None,
    ) -> None:
        self.writes += 1
        self._meta = replace(
            self._meta,
            rules_version=rules_version,
            as_of=as_of,
            ingestion_watermark=ingestion_watermark,
        )

    def set_watermark(self, watermark: datetime | None) -> None:
        """Set the watermark without counting a write (test set-up)."""
        self._meta = replace(self._meta, ingestion_watermark=watermark)

    async def iter_records(
        self, *, ehr_id: UUID | None = None, tier: Tier | None = None, batch_size: int = 500
    ) -> AsyncIterator[StoredRecord]:
        found: dict[str, StoredRecord] = {}
        for row_tier, rows in self._state.tiers.items():
            for record_id, row in rows.items():
                if ehr_id is not None and row.record.provenance.ehr_id != ehr_id:
                    continue
                stored = found.get(record_id)
                hits = dict(stored.hits) if stored else {}
                hits[row_tier] = row.hit(row_tier)
                found[record_id] = StoredRecord(
                    record=row.record, text=row.text, vector=row.vector, hits=hits
                )
        for record_id in sorted(found):
            if tier is None or tier in found[record_id].hits:
                yield found[record_id]

    def records_of(self, ehr_id: UUID) -> dict[str, StoredRecord]:
        """Return the stored records of one EHR by record ID (synchronously)."""
        found: dict[str, StoredRecord] = {}
        for row_tier, rows in self._state.tiers.items():
            for record_id, row in rows.items():
                if row.record.provenance.ehr_id == ehr_id:
                    stored = found.get(record_id)
                    hits = dict(stored.hits) if stored else {}
                    hits[row_tier] = row.hit(row_tier)
                    found[record_id] = StoredRecord(
                        record=row.record, text=row.text, vector=row.vector, hits=hits
                    )
        return found

    def without_tier2_records(self, ehr_id: UUID) -> dict[str, StoredRecord]:
        """What a reader without the Tier 2 scope sees of one EHR."""
        found = {}
        for record_id, stored in self.records_of(ehr_id).items():
            hits = {tier: hit for tier, hit in stored.hits.items() if tier != 2}
            if hits:
                found[record_id] = replace(stored, hits=hits)
        return found
