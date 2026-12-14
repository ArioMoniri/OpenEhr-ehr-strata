"""The link builder: every link source, run during ingestion, and the edges kept current (#31).

:class:`LinkBuilder` runs the link sources of ``ehr_strata.links`` (ADR-0020)
over the records the index holds, checks every edge they propose, and writes
each EHR's edges with ``replace_edges`` when they differ from what is stored.
:func:`run_linked_cycle` is one ingestion cycle (``ehr_strata.ingest.worker``)
with the builder as its edge hook: the records of the cycle are written
first, then the edges, then the watermark (ADR-0008, amendment for #31).

What is built from what
-----------------------
Edges are derived from the records the index stores, never from anything else
the index holds (project rule 1): the record JSON of every row (ADR-0017), the
tiers it is stored in, the configuration (:class:`LinkConfig`), the relative
links and the variant catalogue given at construction, and, only for
``item_tag``, the tags read through the openEHR client. The same index and
configuration give the same edges, so after any sequence of cycles the edges
equal those of a rebuild, with the exceptions listed under "What only a
rebuild repairs".

The sources and their configuration:

========================  ============================  ===========================
source                    edge type                     configured by
========================  ============================  ===========================
``rm_link``               ``rm_link``                   nothing
``shared_code``           ``shared_code``               ``common_codes``,
                                                        ``ignored_terminologies``
``same_composition``      ``same_composition``          nothing
``same_folder``           ``same_folder``               ``episode_parent``; none
                                                        without it
``item_tag``              ``item_tag``                  a tag reader; none
                                                        without it
``hereditary_family_      ``condition_to_family_        nothing
history``                 history``
``hereditary_condition_   ``condition_to_variant``      ``condition_map``; the
variant``                                               committed catalogue
``hereditary_relative``   ``patient_to_relative``       the relative links; none
                                                        without them
========================  ============================  ===========================

Folder paths reach the records through the worker's ``folder_paths`` hook:
:meth:`LinkBuilder.folder_paths` reads an EHR's directory through the client
and computes them with ``folder_paths_by_composition``.

Which EHR carries an edge
-------------------------
An edge is written by the ``replace_edges`` call of the EHR of its source
record, on every cycle and every rebuild. Only ``patient_to_relative`` joins
two EHRs (ADR-0012); its source is the proband's entry, so the proband's EHR
carries it. Every other source links records of one EHR only, and the
builder refuses an edge of another type whose ends are in two EHRs.

What a cycle recomputes
-----------------------
For every EHR in the set the worker hands over (an EHR with a composition in
the change window, or one written or deleted in the cycle), the builder
reads its records from the index, runs every source over them, and compares
the edge rows that would be stored, tier pair by tier pair, with the rows
stored (``iter_edges``). Only an EHR whose rows differ is written, so an idle
cycle writes no edge. Every source but ``hereditary_relative`` links records
of one EHR, so recomputing the whole EHR covers every edge a change of one
of its compositions can create, change or remove, including edges to its
other compositions (a shared code, a folder, a LINK). Compositions that are
no longer live are left out, and the worker removes them after the edges
(``ehr_strata.ingest.worker.EdgeHook``).

``patient_to_relative`` edges depend on records of two EHRs and on the
relative links. On every cycle the builder reads every Tier 2 record of the
whole index, computes these edges from them and compares them with the
stored ones (``iter_edges`` of that type alone); every proband whose rows
differ is recomputed too. So a new Tier 2 record of a relative, a link whose
disclosure is withdrawn, and a link taken out of the configuration all reach
the index in the next cycle, without a change in EHRbase and without a
rebuild.

The bound on group size
-----------------------
``same_composition``, ``same_folder``, ``shared_code`` and ``item_tag`` link
every pair of a group, so a group of ``n`` members gives up to
``n * (n - 1)`` edges. Each is built with ``LinkConfig.max_group_size``
(default :data:`DEFAULT_MAX_GROUP_SIZE`, 64, provisional until #86): a group
with more members than that outside Tier 2 gives no edge; a group within it
outside Tier 2 but over it with its Tier 2 members gives only the edges
between its members outside Tier 2 (``ehr_strata.links.groups``). An
oversized group is skipped in linear work, never paired. The decision is a
function of the EHR's records and the configuration only, so incremental
cycles and a rebuild agree; it never lets a Tier 2 record add or remove an
edge with no end in Tier 2 (project rule 6). The groups held back are
counted per source in :attr:`LinkReport.limited` and logged at WARNING with
counts only. These counts, like ``rows`` and ``largest``, depend on Tier 2
records and are for operators holding the Tier 2 scope, as the worker does;
they must not be shown to a caller without it.

Cost per cycle: one read of every Tier 2 record of the index and of every
stored ``patient_to_relative`` row, whatever changed (global); then, per EHR
handed over, one read of its records and of its edge rows, the sources'
work, which the bound keeps within ``max_group_size ** 2`` pairs per group
(linear in the members otherwise), and a ``replace_edges`` if the rows
differ. An EHR with more edge rows than ``edge_warning`` is logged at WARNING
with the count only.

Crashes and failures
--------------------
The worker writes records first; an edge row exists only while both its end
records are stored in its two tiers (the store's trigger removes the rows of
a record that leaves a tier, ADR-0017). So whenever a cycle stops, no edge
leads to or from a record in a tier its stored version is not in, and a
record the worker withdrew has no edge. A cycle that stops after some record
writes and before its edge writes leaves edges that are stale (the evidence
of the earlier version, rows missing for a tier a record has newly joined,
or edges a group under the bound again has not been given yet), never
wider: and since the watermark is written after the edges, the next cycle
reads the same window, hands over the same EHRs and writes their edges. A
composition that is no longer live is not in any later window, so the
worker removes it after the hook, whether the hook returned or raised: a
process killed before that leaves it in the index, where the next cycle
finds it again. If the update raised, the composition is gone and no window
hands its EHR over, so the builder keeps the EHRs of the failed update and
recomputes them in its next one; until then (or, after a restart, until a
rebuild or the EHR's next change) its edges can be missing, never wider.

Checks
------
Every proposed edge is checked before it is written. An edge that breaks the
source's contract (ADR-0020) means a bug in the source, and the builder
raises :class:`LinkSourceError`, which stops the cycle before its watermark:
the wrong source name, an edge from a record to itself, an end that was not
given (which covers an end in no tier: every stored record is in one), two
EHRs joined by an edge other than ``patient_to_relative``, a hereditary edge
with no end in Tier 2, and an edge proposed twice. Two checks refuse the
edge instead, count it per source and reason, log the count at WARNING and
report it in :attr:`LinkReport.refused`: blank evidence (``shared_code``
proposes it for a code that is only white space, which the flattener keeps:
a gap of the data, not of the source), and a hereditary edge with an end
that is in Tier 2 and also another tier (never written by the worker, whose
Tier 2 records are in Tier 2 only; refused so that a hereditary row can never
reach ``public.edges``).

What only a rebuild repairs
---------------------------
None of these widens a tier: each leaves edges that are missing or stale,
and every edge row is still stored in the tiers of its two records.

* A change of the directory alone (a composition filed into another folder,
  or taken out of one, without a new version of it): the records keep the
  folder paths they were flattened with, so a ``same_folder`` edge stays
  after a composition leaves its folder. EHRbase 2.40.0 refuses
  ``CONTAINS FOLDER`` in AQL ("an experimental feature and currently
  disabled"), so no change query sees directory versions. Folder paths are
  part of the stored records, so only a rebuild of the index from EHRbase,
  or a new version of the composition, repairs it; :meth:`LinkBuilder.rebuild`
  does not.
* A change of an ITEM_TAG, including a removed one: tags are not versions of
  the composition, so the change window does not show them.
* A change of :class:`LinkConfig` (``max_group_size`` included) or of the
  catalogue, for any source but ``hereditary_relative``.
* Tiers changed outside the worker (retier, #25; a record moved from Tier 1
  to Tiers 0 and 1, say, lacks the rows of its new tier) until the EHR is
  handed over again; retier must call :meth:`LinkBuilder.update` for what it
  moved.

:meth:`LinkBuilder.rebuild` recomputes the edges of every EHR in the index
without a CDR cycle and repairs the last three.

Evidence of ``patient_to_relative`` edges carries the relative link's ID
(``link_id``), stored in ``tier2.edges``: link IDs must not encode an
identity.

Logging
-------
The builder logs counts, source names, edge types and reasons only; never an
EHR ID, a code, a folder name or any evidence. The sources log on their own:
``rm_link`` logs the carrier's record ID with a LINK that gives no edge, at
WARNING (ADR-0020), and ``hereditary_relative`` the ID of a relative link it
closes; the others log counts only. The client's
HTTP libraries write every URL, with EHR IDs, at ``INFO``:
:func:`run_linked_cycle` calls :func:`quiet_http_logging`, which raises the
logger ``httpx2`` to ``WARNING`` and the loggers under ``httpcore2`` to
``INFO`` when they are lower. These are process-wide logger levels, set on
every linked cycle and never lowered again; an application that wants the
request lines must lower them after each cycle, or run the worker in a
process of its own. ``ehr_strata.cli`` raises ``httpx2`` too.
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from ehr_strata.contracts import (
    HEREDITARY_EDGE_TYPES,
    CanonicalRecord,
    Edge,
    EdgeType,
    Embedder,
    LinkSource,
    Tier,
    TierAssignment,
)
from ehr_strata.data.variants import Variant, VariantCondition, load_catalogue, load_conditions
from ehr_strata.index.store import StoredEdge, StoredRecord
from ehr_strata.ingest.changes import DEFAULT_OVERLAP, DEFAULT_PAGE_SIZE
from ehr_strata.ingest.worker import CompositionSource, CycleReport, IngestStore, run_cycle
from ehr_strata.links.context import SameCompositionSource
from ehr_strata.links.folder import SameFolderSource, folder_paths_by_composition
from ehr_strata.links.hereditary import (
    ConditionVariantLinkSource,
    FamilyHistoryLinkSource,
    RelativeLinkSource,
)
from ehr_strata.links.item_tag import ItemTagSource, TagReader, read_item_tags
from ehr_strata.links.rm_link import RmLinkSource
from ehr_strata.links.shared_code import DEFAULT_IGNORED_TERMINOLOGIES, SharedCodeSource
from ehr_strata.openehr import Directory, NotFoundError
from ehr_strata.tiers import EMPTY, OverrideSet, RuleSet

__all__ = [
    "DEFAULT_EDGE_WARNING",
    "DEFAULT_MAX_GROUP_SIZE",
    "HTTP_LOGGERS",
    "ConditionMapping",
    "DirectoryReader",
    "EdgeStore",
    "LinkBuilder",
    "LinkConfig",
    "LinkReport",
    "LinkSourceError",
    "LinkedCycleReport",
    "LinkedStore",
    "quiet_http_logging",
    "run_linked_cycle",
]

logger = logging.getLogger("ehr_strata.links")

DEFAULT_EDGE_WARNING: Final = 10_000
"""Edge rows of one EHR above which a warning is logged (issue #86)."""

DEFAULT_MAX_GROUP_SIZE: Final = 64
"""The most members of a group that are linked (ADR-0020 amendment for #31).
Provisional: #86 fixes the value from the cohort."""

FATAL: Final = frozenset(
    {
        "wrong_source",
        "self_edge",
        "end_not_given",
        "crosses_ehrs",
        "hereditary_outside_tier2",
        "duplicate",
    }
)
"""Reasons that mean a source broke its contract (ADR-0020): the builder raises."""


class LinkSourceError(RuntimeError):
    """A link source proposed an edge that breaks its contract (ADR-0020).

    A bug in the source: the cycle stops before its watermark, nothing more
    is written, and the next cycle tries again. The message names the source
    and the reason only.
    """

    def __init__(self, source: str, reason: str) -> None:
        """Name the source and the reason, nothing of the edge."""
        super().__init__(
            f"link source {source!r} proposed an edge that breaks its contract: {reason}"
        )
        self.source = source
        self.reason = reason


HTTP_LOGGERS: Final[Mapping[str, int]] = {"httpx2": logging.WARNING, "httpcore2": logging.INFO}
"""The client's HTTP loggers and the lowest level each may have in the worker:
``httpx2`` writes every URL at ``INFO``, ``httpcore2`` response headers at
``DEBUG`` (``docs/openehr-client.md``)."""

RELATIVE_EDGE_TYPE: Final[EdgeType] = "patient_to_relative"


def quiet_http_logging() -> None:
    """Raise the client's HTTP loggers to the levels of :data:`HTTP_LOGGERS`.

    A logger already at that level or above is left as it is.
    """
    for name, level in HTTP_LOGGERS.items():
        found = logging.getLogger(name)
        if found.getEffectiveLevel() < level:
            found.setLevel(level)


class ConditionMapping(BaseModel, frozen=True, extra="forbid"):
    """One row of the condition map: a problem's code to a MONDO condition (ADR-0012)."""

    terminology: str = Field(min_length=1)
    code: str = Field(min_length=1)
    condition: str = Field(min_length=1)
    """A MONDO identifier, ``MONDO:<7 digits>``."""


class LinkConfig(BaseModel, frozen=True, extra="forbid"):
    """The configuration of the link sources: data, not code.

    Build it from the ``links`` section of a configuration file with
    ``LinkConfig.model_validate(section)``; an unknown key is refused. Each
    value is checked again by the source it configures when the builder is
    built.
    """

    episode_parent: str | None = None
    """Folder path whose direct sub-folders are the episode folders
    (``SameFolderSource``); ``""`` for the root. ``None``: no ``same_folder``
    edges."""
    common_codes: tuple[tuple[str, str], ...] = ()
    """``(terminology, code)`` pairs too common to link (``SharedCodeSource``).
    Empty by default: no list has been sourced (ADR-0020). Must not be derived
    from Tier 2 records."""
    ignored_terminologies: tuple[str, ...] = tuple(sorted(DEFAULT_IGNORED_TERMINOLOGIES))
    """Terminologies whose codes ``SharedCodeSource`` does not compare."""
    condition_map: tuple[ConditionMapping, ...] = ()
    """Codes of problems to MONDO conditions (``ConditionVariantLinkSource``).
    Empty by default: no map is in the repository."""
    edge_warning: int = Field(default=DEFAULT_EDGE_WARNING, ge=1)
    """Edge rows of one EHR above which a warning is logged."""
    max_group_size: int = Field(default=DEFAULT_MAX_GROUP_SIZE, ge=1, strict=True)
    """The most members of one group (a composition, an episode folder, a
    code, a tag) that are linked; a bigger group is held back
    (``ehr_strata.links.groups``). Provisional until #86."""


class EdgeStore(Protocol):
    """What the builder needs of the index: ``PostgresIndexStore`` has all three."""

    def iter_records(
        self, *, ehr_id: UUID | None = None, tier: Tier | None = None, batch_size: int = 500
    ) -> AsyncIterator[StoredRecord]:
        """Yield the stored records; see ``PostgresIndexStore.iter_records``."""
        ...

    def iter_edges(
        self,
        *,
        ehr_id: UUID | None = None,
        edge_types: Collection[EdgeType] | None = None,
        batch_size: int = 1000,
    ) -> AsyncIterator[StoredEdge]:
        """Yield the stored edge rows; see ``PostgresIndexStore.iter_edges``."""
        ...

    async def replace_edges(self, ehr_id: UUID, edges: Iterable[Edge]) -> None:
        """Replace the edges of one EHR; see ``IndexStore.replace_edges``."""
        ...


class LinkedStore(IngestStore, EdgeStore, Protocol):
    """A store the worker and the builder can both use."""


class DirectoryReader(Protocol):
    """What :meth:`LinkBuilder.folder_paths` needs of the openEHR client."""

    async def get_directory(self, ehr_id: UUID) -> Directory:
        """Read the directory of an EHR; see ``OpenEhrClient.get_directory``."""
        ...


@dataclass(frozen=True, slots=True)
class LinkReport:
    """What one update of the edges checked and wrote. Holds counts, no content."""

    checked: frozenset[UUID]
    """EHRs whose edges were recomputed and compared."""
    replaced: frozenset[UUID]
    """EHRs whose edges differed and were written."""
    edges_by_source: Mapping[str, int]
    """Edges of the EHRs checked, by source, after the checks."""
    rows: int
    """Edge rows of the EHRs checked (an edge has one row per pair of tiers)."""
    largest: int
    """The most edge rows of one EHR checked."""
    refused: Mapping[tuple[str, str], int]
    """Edges not written, by (source, reason)."""
    limited: Mapping[str, int] = field(default_factory=dict)
    """Groups over ``max_group_size`` whose edges were held back, by source."""

    @property
    def edges(self) -> int:
        """Edges of the EHRs checked, every source together."""
        return sum(self.edges_by_source.values())


@dataclass(frozen=True, slots=True)
class LinkedCycleReport:
    """One ingestion cycle with its edge update."""

    cycle: CycleReport
    links: LinkReport


_RowKey = tuple[UUID, str, str, int, int, str, str, str, float]


def _evidence_key(edge: Edge) -> str:
    return json.dumps(dict(edge.evidence), sort_keys=True)


def _identity(edge: Edge) -> tuple[str, str, str, str, str]:
    """Everything that makes an edge what it is: all of it but the weight (ADR-0017)."""
    return (
        edge.src_record_id,
        edge.dst_record_id,
        edge.edge_type,
        edge.source,
        _evidence_key(edge),
    )


def _row_key(ehr_id: UUID, edge: Edge, src_tier: int, dst_tier: int) -> _RowKey:
    return (
        ehr_id,
        edge.src_record_id,
        edge.dst_record_id,
        src_tier,
        dst_tier,
        edge.edge_type,
        edge.source,
        _evidence_key(edge),
        edge.weight,
    )


def _stored_key(row: StoredEdge) -> _RowKey:
    return _row_key(row.ehr_id, row.edge, row.src_tier, row.dst_tier)


def _assignment(stored: StoredRecord) -> TierAssignment:
    """The record's assignment as the index stores it: what the sources read.

    The sources read the tiers only (ADR-0020). The store keeps tiers, band,
    rule trace and ``as_of`` but not which override decided a record, so a
    record an override placed has an empty trace here; the assignment is
    therefore built without validation, from the stored values alone, and is
    never written anywhere.
    """
    hits = stored.hits
    first = next(iter(hits.values()))
    trace = hits[2].rules_fired if 2 in hits else first.rules_fired
    return TierAssignment.model_construct(
        record_id=stored.record.record_id,
        tiers=stored.tiers,
        band=hits[0].band if 0 in hits else None,
        rules_fired=trace,
        rules_version="stored",
        as_of=first.as_of,
        override=None,
    )


def _blank(evidence: Mapping[str, str]) -> bool:
    return any(not key.strip() or not value.strip() for key, value in evidence.items())


class _Batch:
    """Records given to the sources together, and the checks every edge must pass."""

    def __init__(self, stored: Iterable[StoredRecord]) -> None:
        self.stored: dict[str, StoredRecord] = {s.record.record_id: s for s in stored}
        self.records: list[CanonicalRecord] = [
            self.stored[rid].record for rid in sorted(self.stored)
        ]
        self.assignments: dict[str, TierAssignment] = {
            rid: _assignment(s) for rid, s in self.stored.items()
        }

    def tiers(self, record_id: str) -> frozenset[Tier]:
        return self.stored[record_id].tiers

    def problem(self, source: LinkSource, edge: Edge) -> str | None:
        """Why ``edge`` from ``source`` must not be written, or ``None``.

        A reason in :data:`FATAL` means the source broke its contract. An end
        that is not given covers an end in no tier too: every stored record
        is in a tier.
        """
        if edge.source != source.name:
            return "wrong_source"
        if edge.src_record_id == edge.dst_record_id:
            return "self_edge"
        src = self.stored.get(edge.src_record_id)
        dst = self.stored.get(edge.dst_record_id)
        if src is None or dst is None:
            return "end_not_given"
        crosses = src.record.provenance.ehr_id != dst.record.provenance.ehr_id
        if crosses and edge.edge_type != RELATIVE_EDGE_TYPE:
            return "crosses_ehrs"
        hereditary = edge.edge_type in HEREDITARY_EDGE_TYPES
        if hereditary and 2 not in src.tiers | dst.tiers:
            return "hereditary_outside_tier2"
        if _blank(edge.evidence):
            return "blank_evidence"
        # A Tier 2 record is in Tier 2 only (ADR-0020); were one also in
        # another tier, a hereditary edge would get a row in public.edges.
        if hereditary and any(2 in t and len(t) > 1 for t in (src.tiers, dst.tiers)):
            return "tier2_end_in_other_tier"
        return None


class _Tally:
    def __init__(self) -> None:
        self.by_source: Counter[str] = Counter()
        self.refused: Counter[tuple[str, str]] = Counter()
        self.limited: Counter[str] = Counter()
        self.rows = 0
        self.largest = 0


class LinkBuilder:
    """Runs every link source over the index and keeps each EHR's edges current.

    See the module docstring for what is recomputed when, which EHR carries an
    edge, and what a crash leaves.
    """

    def __init__(
        self,
        config: LinkConfig | None = None,
        *,
        relative_links: Iterable[object] = (),
        directory: DirectoryReader | None = None,
        tags: TagReader | None = None,
        catalogue: tuple[Iterable[Variant], Iterable[VariantCondition]] | None = None,
    ) -> None:
        """Build the sources from the configuration and the data given.

        Args:
            config: the configuration of the sources; the defaults of
                :class:`LinkConfig` without it.
            relative_links: ``RelativeLink`` objects or mappings of their
                fields (ADR-0012). Without them no ``patient_to_relative``
                edge is proposed: hereditary links are closed by default.
            directory: where folder paths come from (the openEHR client);
                without it every record has none.
            tags: where ITEM_TAGs come from (the openEHR client); without it,
                or with tags disabled in it, no ``item_tag`` edge is proposed.
            catalogue: the variant catalogue and its per-condition rows;
                the catalogue committed in the package without it.

        Raises:
            ValueError, TypeError: if a value of ``config`` is refused by the
                source it configures.
        """
        self.config = config or LinkConfig()
        rows, conditions = catalogue or (load_catalogue(), load_conditions())
        condition_map = {
            (row.terminology, row.code): row.condition for row in self.config.condition_map
        }
        sources: list[LinkSource] = [
            RmLinkSource(),
            SharedCodeSource(
                common_codes=self.config.common_codes,
                ignored_terminologies=self.config.ignored_terminologies,
                max_group_size=self.config.max_group_size,
            ),
            SameCompositionSource(max_group_size=self.config.max_group_size),
            FamilyHistoryLinkSource(),
            ConditionVariantLinkSource(rows, conditions, condition_map),
        ]
        if self.config.episode_parent is not None:
            sources.append(
                SameFolderSource(
                    episode_parent=self.config.episode_parent,
                    max_group_size=self.config.max_group_size,
                )
            )
        self._sources: tuple[LinkSource, ...] = tuple(sources)
        self._relative = RelativeLinkSource(relative_links)
        self._no_tags = ItemTagSource(None)
        self._directory = directory
        self._tags = tags
        self._pending: frozenset[UUID] = frozenset()
        names = [s.name for s in (*self._sources, self._relative, self._no_tags)]
        if len(set(names)) != len(names):
            raise ValueError(f"two link sources share a name: {sorted(names)}")
        self.names: tuple[str, ...] = tuple(sorted(names))
        """The names of every source the builder runs."""

    @property
    def reads_directory(self) -> bool:
        """Whether :meth:`folder_paths` reads directories (a reader was given)."""
        return self._directory is not None

    async def folder_paths(self, ehr_id: UUID) -> Mapping[UUID, tuple[str, ...]]:
        """Return the folder paths of each composition of an EHR, by versioned object ID.

        The worker's ``folder_paths`` hook. An EHR without a directory has none.

        Raises:
            OpenEhrError: if the directory cannot be read for another reason;
                the worker then fails the composition and retries it.
        """
        if self._directory is None:
            return {}
        try:
            directory = await self._directory.get_directory(ehr_id)
        except NotFoundError:
            return {}
        return folder_paths_by_composition(directory.body or {})

    async def _tag_source(self, records: Sequence[CanonicalRecord]) -> LinkSource:
        if self._tags is None:
            return self._no_tags
        tags = await read_item_tags(self._tags, records)
        if tags is None:
            return self._no_tags
        return ItemTagSource(tags, max_group_size=self.config.max_group_size)

    def _admit(
        self,
        source: LinkSource,
        batch: _Batch,
        tally: _Tally,
        seen: dict[tuple[str, str, str, str, str], Edge],
    ) -> None:
        """Run ``source`` over ``batch`` and keep, in ``seen``, the edges that pass.

        Raises:
            LinkSourceError: if an edge breaks the source's contract.
        """
        own: set[tuple[str, str, str, str, str]] = set()
        for edge in source.propose(batch.records, batch.assignments):
            problem = batch.problem(source, edge)
            identity = _identity(edge)
            if problem is None and identity in own:
                problem = "duplicate"
            if problem in FATAL:
                raise LinkSourceError(source.name, problem)
            if problem is not None:
                tally.refused[(source.name, problem)] += 1
                continue
            own.add(identity)
            seen[identity] = edge
        limited = getattr(source, "limited", None)
        if limited is not None:
            tally.limited[source.name] += limited(batch.records, batch.assignments)

    @staticmethod
    def _rows(ehr_id: UUID, edges: Iterable[Edge], *batches: _Batch) -> set[_RowKey]:
        def tiers(record_id: str) -> frozenset[Tier]:
            for batch in batches:
                if record_id in batch.stored:
                    return batch.tiers(record_id)
            return frozenset()

        return {
            _row_key(ehr_id, edge, src_tier, dst_tier)
            for edge in edges
            for src_tier in tiers(edge.src_record_id)
            for dst_tier in tiers(edge.dst_record_id)
        }

    async def update(
        self,
        store: EdgeStore,
        ehrs: Collection[UUID],
        excluded: Collection[str] = frozenset(),
    ) -> LinkReport:
        """Bring the edges of ``ehrs``, and of every proband whose relative edges changed, in step.

        The edge hook of the worker (``run_cycle(edges=...)``). Writes an EHR's
        edges only when the rows differ from the stored ones.

        Args:
            store: the index, with the Tier 2 scope (a ``strata_writer`` login).
            ehrs: the EHRs to recompute; others are recomputed when their
                ``patient_to_relative`` rows differ.
            excluded: versioned object IDs of compositions whose records are
                left out: those the worker removes after the edges, because
                they are no longer live (``EdgeHook``).

        The EHRs of an update that raised are recomputed by the next update
        of the same builder, with those it is given: the worker removes
        deleted compositions even when the hook raises, and no later change
        window would hand their EHRs over again.

        Raises:
            TierAccessError: if the store may not read Tier 2.
            OpenEhrError: if tags are to be read and cannot be. Nothing more
                is written then; the worker does not write its watermark.
            LinkSourceError: if a source breaks its contract.
        """
        requested = frozenset(ehrs) | self._pending
        try:
            report = await self._update(store, requested, frozenset(excluded))
        except BaseException:
            self._pending = requested
            raise
        self._pending = frozenset()
        return report

    async def _update(
        self, store: EdgeStore, ehrs: frozenset[UUID], gone: frozenset[str]
    ) -> LinkReport:
        tally = _Tally()

        def kept(stored: StoredRecord) -> bool:
            return stored.record.provenance.composition_uid.split("::", 1)[0] not in gone

        tier2 = _Batch([s async for s in store.iter_records(tier=2) if kept(s)])
        relative: dict[tuple[str, str, str, str, str], Edge] = {}
        self._admit(self._relative, tier2, tally, relative)
        by_proband: dict[UUID, list[Edge]] = defaultdict(list)
        for edge in relative.values():
            by_proband[tier2.stored[edge.src_record_id].record.provenance.ehr_id].append(edge)
        stored_relative: dict[UUID, set[_RowKey]] = defaultdict(set)
        async for row in store.iter_edges(edge_types=(RELATIVE_EDGE_TYPE,)):
            stored_relative[row.ehr_id].add(_stored_key(row))
        moved = {
            ehr_id
            for ehr_id in set(by_proband) | set(stored_relative)
            if self._rows(ehr_id, by_proband.get(ehr_id, ()), tier2)
            != stored_relative.get(ehr_id, set())
        }
        candidates = sorted(set(ehrs) | moved, key=str)
        replaced: set[UUID] = set()
        for ehr_id in candidates:
            # Every source but the relative one links records of one EHR, so
            # the EHR's own records are all they need; its relative edges were
            # computed above, from every Tier 2 record.
            batch = _Batch([s async for s in store.iter_records(ehr_id=ehr_id) if kept(s)])
            seen: dict[tuple[str, str, str, str, str], Edge] = {}
            for source in (*self._sources, await self._tag_source(batch.records)):
                self._admit(source, batch, tally, seen)
            for edge in by_proband.get(ehr_id, ()):
                seen[_identity(edge)] = edge
            edges = list(seen.values())
            rows = self._rows(ehr_id, edges, batch, tier2)
            for edge in edges:
                tally.by_source[edge.source] += 1
            tally.rows += len(rows)
            tally.largest = max(tally.largest, len(rows))
            if len(rows) > self.config.edge_warning:
                logger.warning(
                    "an EHR has %d edge rows, more than the warning threshold of %d (issue #86)",
                    len(rows),
                    self.config.edge_warning,
                )
            stored = {_stored_key(row) async for row in store.iter_edges(ehr_id=ehr_id)}
            if rows != stored:
                await store.replace_edges(ehr_id, edges)
                replaced.add(ehr_id)
        for (source_name, reason), count in sorted(tally.refused.items()):
            logger.warning("%s: %d edges refused (%s)", source_name, count, reason)
        limited = {name: n for name, n in sorted(tally.limited.items()) if n}
        for source_name, count in limited.items():
            logger.warning(
                "%s: groups over the bound of %d members held back: %d (issue #86)",
                source_name,
                self.config.max_group_size,
                count,
            )
        report = LinkReport(
            checked=frozenset(candidates),
            replaced=frozenset(replaced),
            edges_by_source=dict(sorted(tally.by_source.items())),
            rows=tally.rows,
            largest=tally.largest,
            refused=dict(sorted(tally.refused.items())),
            limited=limited,
        )
        logger.info(
            "edges: %d EHRs checked, %d written, %d edges in %d rows",
            len(report.checked),
            len(report.replaced),
            report.edges,
            report.rows,
        )
        return report

    async def rebuild(self, store: EdgeStore) -> LinkReport:
        """Recompute the edges of every EHR the index holds records or edges of.

        For what a cycle does not see (see "What only a rebuild repairs" in
        the module docstring). Writes only the EHRs whose rows differ.
        """
        ehrs = {s.record.provenance.ehr_id async for s in store.iter_records()}
        ehrs |= {row.ehr_id async for row in store.iter_edges()}
        return await self.update(store, ehrs)


async def run_linked_cycle(
    cdr: CompositionSource,
    store: LinkedStore,
    *,
    builder: LinkBuilder,
    rules: RuleSet,
    embedder: Embedder,
    as_of: datetime,
    overrides: OverrideSet = EMPTY,
    overlap: timedelta = DEFAULT_OVERLAP,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> LinkedCycleReport:
    """Run one ingestion cycle with the link builder as its edge hook.

    Records first, then edges, then the watermark: see the module docstring
    and ``ehr_strata.ingest.worker.run_cycle``, whose arguments these are.
    The client's HTTP loggers are quieted first (:func:`quiet_http_logging`).

    Raises:
        Whatever ``run_cycle`` or :meth:`LinkBuilder.update` raises; the
        watermark is not written then.
    """
    quiet_http_logging()
    reports: list[LinkReport] = []

    async def hook(ehrs: frozenset[UUID], excluded: frozenset[str]) -> None:
        reports.append(await builder.update(store, ehrs, excluded))

    cycle = await run_cycle(
        cdr,
        store,
        rules=rules,
        embedder=embedder,
        as_of=as_of,
        overrides=overrides,
        overlap=overlap,
        folder_paths=builder.folder_paths if builder.reads_directory else None,
        page_size=page_size,
        edges=hook,
    )
    (links,) = reports
    return LinkedCycleReport(cycle=cycle, links=links)
