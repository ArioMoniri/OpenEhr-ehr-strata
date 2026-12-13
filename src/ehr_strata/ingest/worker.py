"""The ingestion worker: one cycle brings the index in step with EHRbase (ADR-0008).

:func:`run_cycle` is the whole of it. A cycle

1. checks that the index was built with this embedder, these rules and this
   ``as_of``, and records the rules version and ``as_of`` in ``meta`` the
   first time;
2. reads what the index holds, composition by composition (``iter_records``);
3. reads the change window, ``watermark - overlap`` onwards
   (:func:`ehr_strata.ingest.changes.read_changes`), and then the latest
   version of every live composition
   (:func:`~ehr_strata.ingest.changes.read_live_versions`);
4. for every composition that changed in the window, or that the index holds
   at another version than the live one, fetches that version as canonical
   JSON, flattens it, assigns tiers, serialises and embeds the records,
   upserts every record that differs from what is stored and removes the
   stored records of entries the version no longer has;
5. removes every composition the index holds that is no longer live (a
   deletion; AQL never shows one);
6. writes the new watermark, after every other write of the cycle.

Each record is upserted with its assignment, so it lands in exactly its
tiers and a Tier 2 record only in the Tier 2 index; the store enforces that.
A write is skipped when the stored record, text, tiers, band, rule trace and
``as_of`` are already what the cycle computed, so a second cycle without a
change in EHRbase writes nothing.

Failures. A composition that cannot be fetched, whose flattening, assignment
or embedding raises, or that the store refuses with a ``ValueError``, is
logged with its version UID and the exception's class name and listed in
``CycleReport.failed``; the cycle goes on. Its earlier records, if any, stay
as they were. The watermark does not pass the commit time of a failed
composition the index does not hold yet, so the next cycle reads it again; a
failed update of a composition the index does hold is retried by the version
comparison of step 4 on every cycle. A composition the flattener can read
only in part (entries reported as ``entry_skipped``) is not a failure: its
readable entries are stored, records of the skipped entries from earlier
versions are removed, and it is logged with its UID and the problem codes and
listed in ``CycleReport.partial``. Retrying it would give the same result.

Crashes. Writes are idempotent and the watermark is written last, so a cycle
that stops half way (an exception from the store, a lost connection, a killed
process) leaves a watermark that makes the next cycle read the same window
again, compare, and finish the work. Nothing is lost; at most a composition is
briefly in the index at two versions.

Nothing from the content of a composition is logged: only version UIDs,
counts, problem codes and exception class names. Only one worker may write to
an index at a time.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from ehr_strata.canonical import FlattenResult, flatten, versioned_object_id
from ehr_strata.contracts import (
    CanonicalRecord,
    Embedder,
    IndexStore,
    Tier,
    TierAssignment,
)
from ehr_strata.contracts.records import ensure_aware
from ehr_strata.embed import serialise
from ehr_strata.index.migrations import IndexMeta
from ehr_strata.index.store import StoredRecord
from ehr_strata.ingest.changes import (
    DEFAULT_OVERLAP,
    DEFAULT_PAGE_SIZE,
    AqlSource,
    VersionRow,
    read_changes,
    read_live_versions,
    window_start,
)
from ehr_strata.openehr import CompositionDeletedError, CompositionVersion, OpenEhrError
from ehr_strata.tiers import EMPTY, OverrideSet, RuleSet, assign

logger = logging.getLogger("ehr_strata.ingest")

FolderPaths = Callable[[UUID], Awaitable[Mapping[UUID, Sequence[str]]]]
"""Returns, for one EHR, the folder paths of each composition by versioned object ID.

``ehr_strata.links.folder.folder_paths_by_composition`` over the EHR's
directory is the intended source (#31)."""


class CompositionSource(AqlSource, Protocol):
    """What the worker needs of ``ehr_strata.openehr.OpenEhrClient``."""

    async def get_composition(self, ehr_id: UUID, uid: str) -> CompositionVersion:
        """Return one version of a composition as canonical JSON; see ``OpenEhrClient``."""
        ...


class IngestStore(IndexStore, Protocol):
    """The ``IndexStore`` contract plus what ``PostgresIndexStore`` offers beyond it.

    ``meta``, ``update_meta`` and ``iter_records`` are methods of the concrete
    store only (ADR-0017, amendment for #22); the worker needs all three.
    """

    async def meta(self) -> IndexMeta:
        """Return ``public.meta``."""
        ...

    async def update_meta(
        self,
        *,
        rules_version: str | None,
        as_of: datetime | None,
        ingestion_watermark: datetime | None,
    ) -> None:
        """Write the ingestion state."""
        ...

    def iter_records(
        self, *, ehr_id: UUID | None = None, tier: Tier | None = None, batch_size: int = 500
    ) -> AsyncIterator[StoredRecord]:
        """Yield every stored record."""
        ...


class IngestStateError(ValueError):
    """The index was built with another embedder, rule set or reference instant.

    One index holds one of each (ADR-0003, ADR-0013). A different model needs
    a rebuild; different rules or another ``as_of`` need retier, not a cycle
    that would leave the index with two of them.
    """


@dataclass(frozen=True, slots=True)
class CompositionProblem:
    """A composition that could not be indexed, or only in part. Holds no content."""

    composition_uid: str
    """The version UID that was read."""
    reason: str
    """``"flattener"`` or ``"serialiser"`` for a partial composition, else the
    exception's class name."""
    problems: tuple[str, ...] = ()
    """The distinct diagnostic problem codes of the flattener, sorted."""
    skipped_entries: int = 0
    """Entries that are not indexed: ``entry_skipped`` diagnostics, or records
    without text."""


@dataclass(frozen=True, slots=True)
class CycleReport:
    """What one cycle read and wrote. Holds identifiers and counts, never content."""

    window_start: datetime
    watermark_before: datetime | None
    watermark_after: datetime | None
    changes_read: int
    """Rows of the change query in the window."""
    compositions_read: int
    """Compositions fetched from EHRbase and flattened."""
    compositions_deleted: int
    records_written: int
    records_removed: int
    meta_written: bool
    unassigned: tuple[str, ...]
    """Record IDs the rules put in no tier; they are not stored (SPEC section 6)."""
    partial: tuple[CompositionProblem, ...]
    failed: tuple[CompositionProblem, ...]
    touched_ehrs: frozenset[UUID]
    """EHRs whose records changed: the ones whose edges need rebuilding (#31)."""

    @property
    def writes(self) -> int:
        """Every write of the cycle: records written, records removed, ``meta``."""
        return self.records_written + self.records_removed + int(self.meta_written)


@dataclass
class _Tally:
    compositions_read: int = 0
    compositions_deleted: int = 0
    records_written: int = 0
    records_removed: int = 0
    unassigned: list[str] = field(default_factory=list)
    partial: list[CompositionProblem] = field(default_factory=list)
    failed: list[CompositionProblem] = field(default_factory=list)
    touched: set[UUID] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class _Entry:
    record: CanonicalRecord
    assignment: TierAssignment
    text: str


def _check_state(meta: IndexMeta, rules: RuleSet, embedder: Embedder, as_of: datetime) -> None:
    if (meta.embedding_model_id, meta.embedding_dim) != (embedder.model_id, embedder.dim):
        raise IngestStateError(
            f"the index was built for model {meta.embedding_model_id!r} with "
            f"{meta.embedding_dim} dimensions, not {embedder.model_id!r} with {embedder.dim}; "
            "drop it and rebuild"
        )
    if meta.rules_version not in (None, rules.version):
        raise IngestStateError(
            f"the index was assigned with rules version {meta.rules_version!r}, "
            f"not {rules.version!r}; run retier first"
        )
    if meta.as_of not in (None, as_of):
        raise IngestStateError(
            f"the index was assigned as_of {meta.as_of.isoformat()}, "
            f"not {as_of.isoformat()}; run retier first"
        )


def _unchanged(stored: StoredRecord, entry: _Entry) -> bool:
    """Whether ``stored`` already is what an upsert of ``entry`` would write."""
    asg = entry.assignment
    if stored.record != entry.record or stored.text != entry.text or stored.tiers != asg.tiers:
        return False
    hidden = 2 in asg.tiers
    for tier, hit in stored.hits.items():
        rules_fired = () if hidden and tier != 2 else asg.rules_fired
        band = asg.band if tier == 0 else None
        if (hit.band, hit.rules_fired, hit.as_of) != (band, rules_fired, asg.as_of):
            return False
    return True


def _removal(stored: StoredRecord, rules: RuleSet, as_of: datetime) -> TierAssignment:
    """An assignment to no tier: an upsert with it removes the record from every tier."""
    return TierAssignment(
        record_id=stored.record.record_id,
        tiers=frozenset(),
        band=None,
        rules_fired=(),
        rules_version=rules.version,
        as_of=as_of,
        override=None,
    )


class _Cycle:
    """The state of one cycle; see :func:`run_cycle`."""

    def __init__(
        self,
        cdr: CompositionSource,
        store: IngestStore,
        rules: RuleSet,
        embedder: Embedder,
        as_of: datetime,
        overrides: OverrideSet,
        folder_paths: FolderPaths | None,
    ) -> None:
        self.cdr = cdr
        self.store = store
        self.rules = rules
        self.embedder = embedder
        self.as_of = as_of
        self.overrides = overrides
        self.folder_paths = folder_paths
        self.tally = _Tally()
        self._folders: dict[UUID, Mapping[UUID, Sequence[str]]] = {}

    async def indexed(self) -> dict[str, dict[str, StoredRecord]]:
        """The stored records, by versioned object ID and record ID."""
        found: dict[str, dict[str, StoredRecord]] = defaultdict(dict)
        async for stored in self.store.iter_records():
            object_id = versioned_object_id(stored.record.provenance.composition_uid)
            found[object_id][stored.record.record_id] = stored
        return found

    async def _paths(self, ehr_id: UUID, object_id: str) -> Sequence[str]:
        if self.folder_paths is None:
            return ()
        if ehr_id not in self._folders:
            self._folders[ehr_id] = await self.folder_paths(ehr_id)
        return tuple(self._folders[ehr_id].get(UUID(object_id), ()))

    def _flattened(
        self, version: VersionRow, fetched: CompositionVersion, paths: Sequence[str]
    ) -> FlattenResult:
        return flatten(
            fetched.body,
            ehr_id=version.ehr_id,
            time_committed=version.committed,
            folder_paths=paths,
            composition_uid=version.uid,
        )

    async def delete(self, object_id: str, stored: Mapping[str, StoredRecord]) -> None:
        """Remove every record of a composition that is no longer live."""
        removed = await self.store.delete_composition(object_id)
        self.tally.compositions_deleted += 1
        self.tally.records_removed += removed
        self.tally.touched.update(s.record.provenance.ehr_id for s in stored.values())
        logger.info("composition %s deleted: %d records removed", object_id, removed)

    async def refresh(self, version: VersionRow, stored: Mapping[str, StoredRecord]) -> bool:
        """Bring one composition to ``version``; return ``False`` if it failed."""
        object_id = version.versioned_object_id
        try:
            fetched = await self.cdr.get_composition(version.ehr_id, version.uid)
        except CompositionDeletedError:
            # Deleted after the live listing: what the index holds goes.
            if stored:
                await self.delete(object_id, stored)
            return True
        except OpenEhrError as exc:
            # str() of a client error is safe to log (docs/openehr-client.md).
            self._fail(version, exc, str(exc))
            return False
        self.tally.compositions_read += 1
        try:
            paths = await self._paths(version.ehr_id, object_id)
            result = self._flattened(version, fetched, paths)
            entries, unassigned, empty = self._entries(result)
            vectors = self.embedder.embed([entry.text for entry in entries])
        except Exception as exc:
            self._fail(version, exc, None)
            return False
        self._report_partial(version, result)
        self.tally.unassigned.extend(unassigned)
        if empty:
            # The embedder contract: empty text is not embedded or indexed.
            self.tally.partial.append(
                CompositionProblem(version.uid, "serialiser", ("empty_text",), empty)
            )
            logger.warning(
                "composition %s: %d records have no text and are not indexed", version.uid, empty
            )

        wanted = {entry.record.record_id for entry in entries}
        written = removed = 0
        try:
            for entry, vector in zip(entries, vectors, strict=True):
                current = stored.get(entry.record.record_id)
                if current is not None and _unchanged(current, entry):
                    continue
                await self.store.upsert(entry.record, entry.assignment, entry.text, vector)
                written += 1
            stale = [s for rid, s in stored.items() if rid not in wanted]
            if stale and not entries:
                removed += await self.store.delete_composition(object_id)
            else:
                for gone in stale:
                    await self.store.upsert(
                        gone.record, _removal(gone, self.rules, self.as_of), gone.text, gone.vector
                    )
                    removed += 1
        except ValueError as exc:
            self._fail(version, exc, None)
            return False
        finally:
            self.tally.records_written += written
            self.tally.records_removed += removed
            if written or removed:
                self.tally.touched.add(version.ehr_id)
        if written or removed:
            logger.info(
                "composition %s: %d records written, %d removed", version.uid, written, removed
            )
        return True

    def _entries(self, result: FlattenResult) -> tuple[list[_Entry], list[str], int]:
        """The assigned records with their texts, the unassigned IDs, the count without text."""
        entries: list[_Entry] = []
        unassigned: list[str] = []
        empty = 0
        for record in result.records:
            assignment = assign(record, self.rules, self.as_of, self.overrides)
            if not assignment.tiers:
                unassigned.append(record.record_id)
                continue
            text = serialise(record)
            if not text:
                empty += 1
                continue
            entries.append(_Entry(record, assignment, text))
        return entries, unassigned, empty

    def _report_partial(self, version: VersionRow, result: FlattenResult) -> None:
        if not result.diagnostics:
            return
        counts = Counter(d.problem for d in result.diagnostics)
        problems = tuple(sorted(counts))
        skipped = counts.get("entry_skipped", 0)
        if skipped:
            self.tally.partial.append(
                CompositionProblem(version.uid, "flattener", problems, skipped)
            )
            logger.warning(
                "composition %s: %d entries skipped by the flattener (%s); "
                "the other %d records are indexed",
                version.uid,
                skipped,
                ", ".join(problems),
                len(result.records),
            )
        else:
            logger.info(
                "composition %s: values the flattener could not read (%s)",
                version.uid,
                ", ".join(problems),
            )

    def _fail(self, version: VersionRow, exc: BaseException, detail: str | None) -> None:
        reason = type(exc).__name__
        self.tally.failed.append(CompositionProblem(version.uid, reason))
        # The text of an arbitrary exception may quote content; only its class
        # name is logged, or the text of an openEHR client error, which is safe.
        logger.warning(
            "composition %s failed and will be retried: %s",
            version.uid,
            detail if detail is not None else reason,
        )


async def run_cycle(
    cdr: CompositionSource,
    store: IngestStore,
    *,
    rules: RuleSet,
    embedder: Embedder,
    as_of: datetime,
    overrides: OverrideSet = EMPTY,
    overlap: timedelta = DEFAULT_OVERLAP,
    folder_paths: FolderPaths | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> CycleReport:
    """Run one ingestion cycle: make the index reflect EHRbase as it is now.

    The module docstring describes the steps, the failure handling and why a
    crash loses nothing.

    Args:
        cdr: the openEHR client (``ehr_strata.openehr.OpenEhrClient``).
        store: the index, opened with the Tier 2 scope (a ``strata_writer``
            login): an upsert decides about every tier.
        rules: the tier rules; their version is recorded in ``meta``.
        embedder: the embedder the index was built for.
        as_of: the reference instant of the tier assignment (ADR-0013),
            recorded in ``meta``. It is an input, never read from a clock.
        overrides: clinician overrides (ADR-0019); none by default.
        overlap: how far before the watermark the change window starts;
            longer than the longest write request EHRbase serves.
        folder_paths: where the folder paths of each composition come from;
            without it every record has none. Asked once per EHR that has a
            composition to read in this cycle.
        page_size: rows per AQL page.

    Returns:
        What the cycle read and wrote.

    Raises:
        IngestStateError: if the index was built with another model, rules
            version or ``as_of``. Nothing is written then.
        ValueError: if ``as_of`` is naive or ``overlap`` is negative.
        OpenEhrError: if a change or live query fails. Nothing of this
            cycle's watermark is written then.
        Exception: whatever the store raises other than ``ValueError``; the
            watermark is not advanced, and the next cycle repeats the work.
    """
    ensure_aware(as_of)
    meta = await store.meta()
    _check_state(meta, rules, embedder, as_of)
    start = window_start(meta.ingestion_watermark, overlap)
    meta_written = False
    if meta.rules_version is None or meta.as_of is None:
        # Before any record is written, so no record has an as_of that meta lacks.
        await store.update_meta(
            rules_version=rules.version,
            as_of=as_of,
            ingestion_watermark=meta.ingestion_watermark,
        )
        meta_written = True

    cycle = _Cycle(cdr, store, rules, embedder, as_of, overrides, folder_paths)
    indexed = await cycle.indexed()
    changes = await read_changes(cdr, start, page_size=page_size)
    live = await read_live_versions(cdr, page_size=page_size)

    changed = {row.versioned_object_id for row in changes}
    held: list[datetime] = []
    for object_id in sorted(changed | set(indexed)):
        stored = indexed.get(object_id, {})
        version = live.get(object_id)
        if version is None:
            if stored:
                await cycle.delete(object_id, stored)
            continue
        versions = {s.record.provenance.composition_uid for s in stored.values()}
        if object_id not in changed and versions == {version.uid}:
            continue
        ok = await cycle.refresh(version, stored)
        if not ok and not stored:
            held.append(version.committed)

    watermark = meta.ingestion_watermark
    if changes:
        newest = max(row.committed for row in changes)
        watermark = newest if watermark is None else max(watermark, newest)
    if held:
        watermark = min(held)
    if watermark != meta.ingestion_watermark:
        await store.update_meta(
            rules_version=rules.version, as_of=as_of, ingestion_watermark=watermark
        )
        meta_written = True

    tally = cycle.tally
    report = CycleReport(
        window_start=start,
        watermark_before=meta.ingestion_watermark,
        watermark_after=watermark,
        changes_read=len(changes),
        compositions_read=tally.compositions_read,
        compositions_deleted=tally.compositions_deleted,
        records_written=tally.records_written,
        records_removed=tally.records_removed,
        meta_written=meta_written,
        unassigned=tuple(tally.unassigned),
        partial=tuple(tally.partial),
        failed=tuple(tally.failed),
        touched_ehrs=frozenset(tally.touched),
    )
    logger.info(
        "cycle: %d changes read, %d compositions read, %d deleted, %d records written, "
        "%d removed, %d unassigned, %d partial, %d failed",
        report.changes_read,
        report.compositions_read,
        report.compositions_deleted,
        report.records_written,
        report.records_removed,
        len(report.unassigned),
        len(report.partial),
        len(report.failed),
    )
    return report


__all__ = [
    "CompositionProblem",
    "CompositionSource",
    "CycleReport",
    "FolderPaths",
    "IngestStateError",
    "IngestStore",
    "run_cycle",
]
