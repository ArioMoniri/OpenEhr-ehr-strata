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
6. if an edge hook is given (``edges``, the link builder of #31), hands it
   the EHRs whose edges may have changed, and lets it bring their edges in
   step with the records now stored;
7. writes the new watermark, after every other write of the cycle.

Each record is upserted with its assignment, so it lands in exactly its
tiers and a Tier 2 record only in the Tier 2 index; the store enforces that.
A write is skipped when the stored record, text, tiers, band, rule trace and
``as_of`` are already what the cycle computed, so a second cycle without a
change in EHRbase writes nothing.

Failures fail closed. A composition whose new version cannot be processed
completely (the fetch fails, flattening, assignment or embedding raises, or
the store refuses an upsert with a ``ValueError``) is withdrawn: all of its
records are removed from every tier in the same cycle, whether they belong to
an earlier version or were written in part from this one. There is one
exception: when the cycle wrote nothing for it, every stored record is
already at the live version, that version was committed strictly before the
watermark the cycle started with, and every stored record's tiers, band and
rule trace are what the current rules and overrides give, the stored set is
known to be complete and right and is kept (``_Cycle._complete`` gives the
argument). Either way the composition is logged with its version UID and a
reason code (the exception's class name) only, listed in
``CycleReport.failed``, and the cycle goes on. The watermark is held at its
commit time, moved back if need be, so every following cycle reads it again
and reports it again until a version is processed completely. A composition
the flattener can read only in part (entries reported as ``entry_skipped``)
is not a failure: its readable entries are stored, records of the skipped
entries from earlier versions are removed, and it is logged with its UID and
the problem codes and listed in ``CycleReport.partial``. Retrying it would
give the same result.

Crashes. Writes are idempotent and the watermark is written last, so a cycle
that stops half way (an exception from the store, a lost connection, a killed
process) leaves a watermark that makes the next cycle read the same window
again, compare, and finish the work. Before any write for a composition
committed before the watermark in ``meta``, the watermark is first moved back
to its commit time in ``meta``, so a crash after that write still leaves the
composition inside the next window. Compositions are visited in commit order.
Within a composition, writes that narrow come first: a removal, or an upsert
that takes a record out of a tier it is stored in (into Tier 2, say). One
such write is made before the others; with more than one, the composition is
withdrawn first and written whole. Each store call is one transaction, so
from the first write of an update on, no record is in a tier the new version
excludes, whenever a crash comes (rule 6). After a crash the index can be
stale (a composition at its earlier version, or at two versions), or lack a
composition that was withdrawn, but the next cycle reads every such
composition again: none is forgotten. If the store
fails during a withdraw (``delete_composition`` raises), the cycle stops
there, the stale copy stays readable until the store works again, and the
watermark is not written, so the next cycle retries.

Edges. With an ``edges`` hook (the link builder, ``run_linked_cycle`` in
``ehr_strata.links.builder``), the hook is awaited after every record write
of the cycle and before the watermark, with the EHRs of the change window
and every EHR written or deleted (``CycleReport.linked_ehrs``); compositions
that are no longer live are removed after it, not before (``EdgeHook``). The
store removes an edge row when either of its records leaves the row's tier,
so a crash between the record writes and the edge writes leaves edges that
are stale, never wider than the tiers of the records now stored, and none
for a withdrawn or deleted record; the watermark is then not written, and
the next cycle hands the same EHRs over again. If the hook raises, the cycle
raises and the watermark is not written.

Only records whose text changed are embedded; a record whose text is stored
already keeps its vector. An idle cycle embeds nothing.

Nothing from the content of a composition is logged: only version UIDs,
counts, problem codes and exception class names. Only one worker may write to
an index at a time. The openEHR client's HTTP libraries log more than that:
whoever wires the worker into a service must set the logger ``httpx2`` to
``WARNING`` (at ``INFO`` it writes every URL, with EHR IDs) and keep the
``httpcore2`` loggers above ``DEBUG`` (response headers with version UIDs);
``ehr_strata.cli`` does the first (``docs/openehr-client.md``).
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
    EPOCH,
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

EdgeHook = Callable[[frozenset[UUID], frozenset[str]], Awaitable[object]]
"""Brings the edges of the given EHRs in step with the records stored (#31).

Called once per cycle, after every record write and before the watermark is
written, with :attr:`CycleReport.linked_ehrs` and the versioned object IDs of
the compositions that are no longer live, whose records it must leave out.
Those compositions are removed after the hook has run, whether it returned or
raised. After: a deletion can give edges (a group that shrinks under the
bound of ADR-0020), and a deleted composition is not in the next change
window, so the hook must see its EHR before it goes; if the process is
killed in between, the composition is still in the index, and the next
cycle finds it again and hands its EHR over. Whether the hook returned or
raised: a deletion narrows the index and never waits for the edges. If the
hook raises, the removals are still made, the hook's error is raised (as the
context of a removal's error, if one fails too) and the watermark is not
written, so the next cycle reads the same window again. The deleted EHR's
edges may then be missing (never wider) until it is handed over again; the
link builder keeps the EHRs of a failed update and recomputes them in its
next one. ``LinkBuilder.update`` of ``ehr_strata.links.builder`` is the hook
(ADR-0008, amendment for #31)."""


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
    linked_ehrs: frozenset[UUID] = frozenset()
    """EHRs handed to the edge hook: those with a composition in the change
    window, or written or deleted in this cycle. Empty without a hook."""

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


def _narrows(stored: Mapping[str, StoredRecord], entry: _Entry) -> bool:
    """Whether writing ``entry`` takes its record out of a tier it is stored in."""
    current = stored.get(entry.record.record_id)
    return current is not None and not current.tiers <= entry.assignment.tiers


def _is_stored(stored: Mapping[str, StoredRecord], entry: _Entry) -> bool:
    current = stored.get(entry.record.record_id)
    return current is not None and _unchanged(current, entry)


def _stored_text(stored: Mapping[str, StoredRecord], entry: _Entry) -> str | None:
    current = stored.get(entry.record.record_id)
    return None if current is None else current.text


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
        watermark: datetime | None,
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
        self.persisted = watermark
        """The watermark as it is in ``meta`` now."""
        self.watermark_before = watermark
        """The watermark as it was in ``meta`` when the cycle started."""
        self.meta_written = False
        self.gone: dict[str, Mapping[str, StoredRecord]] = {}
        """Compositions no longer live whose removal waits for the edge hook."""
        self.defer_deletes = False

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
        """Remove every record of a composition that is no longer live.

        With ``defer_deletes`` (an edge hook is given) it is only noted in
        ``gone``, and :meth:`flush_deletes` removes it after the hook.
        """
        if self.defer_deletes:
            self.gone[object_id] = stored
            return
        await self._remove(object_id, stored)

    async def flush_deletes(self) -> None:
        """Remove the compositions noted in ``gone``."""
        for object_id, stored in self.gone.items():
            await self._remove(object_id, stored)
        self.gone.clear()

    async def _remove(self, object_id: str, stored: Mapping[str, StoredRecord]) -> None:
        removed = await self.store.delete_composition(object_id)
        self.tally.compositions_deleted += 1
        self.tally.records_removed += removed
        self.tally.touched.update(s.record.provenance.ehr_id for s in stored.values())
        logger.info("composition %s deleted: %d records removed", object_id, removed)

    async def refresh(self, version: VersionRow, stored: Mapping[str, StoredRecord]) -> bool:
        """Bring one composition to ``version``; return ``False`` if it failed.

        On failure the composition is withdrawn from the index (see
        :meth:`_fail`); the caller keeps it for retry.
        """
        object_id = version.versioned_object_id
        try:
            fetched = await self.cdr.get_composition(version.ehr_id, version.uid)
        except CompositionDeletedError:
            # Deleted after the live listing: what the index holds goes.
            if stored:
                await self.delete(object_id, stored)
            return True
        except OpenEhrError as exc:
            await self._fail(version, stored, 0, exc)
            return False
        self.tally.compositions_read += 1
        try:
            paths = await self._paths(version.ehr_id, object_id)
            result = self._flattened(version, fetched, paths)
            entries, unassigned, empty = self._entries(result)
            pending = [e for e in entries if not _is_stored(stored, e)]
            # A vector depends on the text alone (one model per index), so only
            # a new text is embedded; an idle cycle embeds nothing.
            new_texts = [e for e in pending if _stored_text(stored, e) != e.text]
            embedded = self.embedder.embed([e.text for e in new_texts]) if new_texts else []
            vectors = {e.record.record_id: v for e, v in zip(new_texts, embedded, strict=True)}
        except Exception as exc:
            await self._fail(version, stored, 0, exc)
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
        stale = [s for rid, s in stored.items() if rid not in wanted]
        # Rule 6 across a crash. A narrowing write is a removal or an upsert
        # that takes a record out of a tier it is stored in. Each store call
        # is one transaction. One narrowing write is made first; with more
        # than one, the composition is withdrawn first (one call) and then
        # written whole. So once the first write of an update is made, no
        # record is in a tier that the new version's assignment excludes,
        # whenever a crash comes.
        narrowing = [e for e in pending if _narrows(stored, e)]
        written = removed = 0
        try:
            if pending or stale:
                await self._keep_for_retry(version)
            if (stale and not entries) or len(stale) + len(narrowing) > 1:
                if stored:
                    removed += await self.store.delete_composition(object_id)
                writes = entries
            else:
                for gone in stale:
                    await self.store.upsert(
                        gone.record, _removal(gone, self.rules, self.as_of), gone.text, gone.vector
                    )
                    removed += 1
                writes = [*narrowing, *(e for e in pending if not _narrows(stored, e))]
            for entry in writes:
                record_id = entry.record.record_id
                vector = vectors.get(record_id)
                if vector is None:
                    vector = list(stored[record_id].vector)
                await self.store.upsert(entry.record, entry.assignment, entry.text, vector)
                written += 1
        except ValueError as exc:
            self._count(version.ehr_id, written, removed)
            await self._fail(version, stored, written + removed, exc)
            return False
        self._count(version.ehr_id, written, removed)
        if written or removed:
            logger.info(
                "composition %s: %d records written, %d removed", version.uid, written, removed
            )
        return True

    def _count(self, ehr_id: UUID, written: int, removed: int) -> None:
        self.tally.records_written += written
        self.tally.records_removed += removed
        if written or removed:
            self.tally.touched.add(ehr_id)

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

    async def _keep_for_retry(self, version: VersionRow) -> None:
        """Make sure a crash after the next write cannot make ``version`` be forgotten.

        Called before any write (upsert, removal or withdraw) for ``version``.
        If the watermark in ``meta`` is past its commit time (it became visible
        late, or the index held it at another version), it is moved back to
        that commit time *before* the write. A crash after the write then
        leaves a watermark that brings the composition back: the index is
        stale but recoverable, or empty but recoverable, never empty and
        forgotten. It also means records of a version are only ever written
        while the watermark in ``meta`` is at or before its commit time, which
        :meth:`_complete` relies on. Compositions are visited in commit order,
        so this costs at most one extra ``meta`` write in a cycle: after it,
        every later composition has a commit time at or after the new value.
        """
        if self.persisted is not None and version.committed < self.persisted:
            await self.store.update_meta(
                rules_version=self.rules.version,
                as_of=self.as_of,
                ingestion_watermark=version.committed,
            )
            self.persisted = version.committed
            self.meta_written = True

    async def _withdraw(self, version: VersionRow) -> int:
        await self._keep_for_retry(version)
        removed = await self.store.delete_composition(version.versioned_object_id)
        self._count(version.ehr_id, 0, removed)
        return removed

    def _complete(self, version: VersionRow, stored: Mapping[str, StoredRecord]) -> bool:
        """Whether what the index holds of a composition is known to be right without its content.

        True when all of these hold:

        - the index holds records of it, and every one is at the live version;
        - the live version's commit time is strictly before the watermark that
          was in ``meta`` when this cycle started;
        - every stored record, assigned again with this cycle's rules,
          ``as_of`` and overrides, has the tiers, band and rule trace stored.

        The second condition is what makes the stored set complete: records
        of a version are written only while the watermark in ``meta`` is at or
        before its commit time (:meth:`_keep_for_retry`), and the watermark
        only passes that time at the end of a cycle that read the version in
        full. A set left in part by a crash therefore always has a watermark
        at or before its commit time and is withdrawn. The caller also never
        asks when this cycle wrote anything for the composition.
        """
        if not stored or self.watermark_before is None:
            return False
        if not version.committed < self.watermark_before:
            return False
        for current in stored.values():
            if current.record.provenance.composition_uid != version.uid:
                return False
            try:
                assignment = assign(current.record, self.rules, self.as_of, self.overrides)
            except ValueError:
                return False
            if not _unchanged(current, _Entry(current.record, assignment, current.text)):
                return False
        return True

    async def _fail(
        self,
        version: VersionRow,
        stored: Mapping[str, StoredRecord],
        written: int,
        exc: BaseException,
    ) -> None:
        """Report a failed composition and, unless it is known to be right, withdraw it.

        Fail closed (rule 6): the new version could not be processed in full,
        so neither an earlier version nor part of this one may stay readable;
        the new version could, for example, have moved an entry to Tier 2.
        A composition that this cycle did not change and whose stored records
        are all at the live version with current assignments is kept
        (:meth:`_complete`). Either way the caller holds the watermark for retry.
        """
        reason = type(exc).__name__
        self.tally.failed.append(CompositionProblem(version.uid, reason))
        if (stored or written) and (written or not self._complete(version, stored)):
            removed = await self._withdraw(version)
            outcome = f"{removed} records withdrawn"
        else:
            outcome = "index unchanged"
        # The text of an exception may quote content: only its class name is logged.
        logger.warning(
            "composition %s failed and will be retried (%s): %s", version.uid, outcome, reason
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
    edges: EdgeHook | None = None,
) -> CycleReport:
    """Run one ingestion cycle: make the index reflect EHRbase as it is now.

    The module docstring describes the steps, the failure handling and why a
    crash leaves every composition recoverable.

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
        edges: the edge hook (:data:`EdgeHook`); without it no edge is
            written. It is awaited after every record write of the cycle and
            before the watermark.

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

    cycle = _Cycle(
        cdr,
        store,
        rules,
        embedder,
        as_of,
        overrides,
        folder_paths,
        meta.ingestion_watermark,
    )
    indexed = await cycle.indexed()
    changes = await read_changes(cdr, start, page_size=page_size)
    live = await read_live_versions(cdr, page_size=page_size)

    changed = {row.versioned_object_id for row in changes}
    held: list[datetime] = []

    def commit_order(object_id: str) -> tuple[datetime, str]:
        version = live.get(object_id)
        return (EPOCH if version is None else version.committed, object_id)

    # With an edge hook, a composition that is no longer live is removed after
    # the edges: see ``EdgeHook``.
    cycle.defer_deletes = edges is not None
    for object_id in sorted(changed | set(indexed), key=commit_order):
        stored = indexed.get(object_id, {})
        version = live.get(object_id)
        if version is None:
            if stored:
                await cycle.delete(object_id, stored)
            continue
        versions = {s.record.provenance.composition_uid for s in stored.values()}
        if object_id not in changed and versions == {version.uid}:
            continue
        if not await cycle.refresh(version, stored):
            # Kept for retry: only the window brings back what was withdrawn.
            held.append(version.committed)

    tally = cycle.tally
    linked: frozenset[UUID] = frozenset()
    if edges is not None:
        # The window, not only what was written: a cycle that stopped between
        # its record writes and its edge writes left its watermark behind, so
        # the next cycle reads the same window and the hook sees those EHRs
        # again (ADR-0008, amendment for #31). Every composition read is in
        # the window or was read for a version other than the stored one; the
        # latter is always written or withdrawn, so it is in ``touched``.
        leaving = {
            s.record.provenance.ehr_id for stored in cycle.gone.values() for s in stored.values()
        }
        linked = frozenset({row.ehr_id for row in changes} | tally.touched | leaving)
        try:
            await edges(linked, frozenset(cycle.gone))
        finally:
            # A deletion narrows the index: it never waits for the edges to
            # succeed. If the hook raised, its error stands (or is the context
            # of a failed removal) and the watermark is not written.
            await cycle.flush_deletes()

    watermark = meta.ingestion_watermark
    if changes:
        newest = max(row.committed for row in changes)
        watermark = newest if watermark is None else max(watermark, newest)
    if held:
        watermark = min(held)
    if watermark != cycle.persisted:
        await store.update_meta(
            rules_version=rules.version, as_of=as_of, ingestion_watermark=watermark
        )
        meta_written = True
    meta_written = meta_written or cycle.meta_written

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
        linked_ehrs=linked,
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
    "EdgeHook",
    "FolderPaths",
    "IngestStateError",
    "IngestStore",
    "run_cycle",
]
