"""The flat AQL mode: what a client could do against the CDR alone (issue 36).

The baseline of the evaluation without an index (SPEC section 1, ADR-0022).
It reads EHRbase through AQL over the openEHR REST API and nothing else: no
index, no embedding, no clock. It tiers the entries it reads itself, with
the flattener and the rule file, so that the Tier 2 scope holds without the
index, and it orders them by entry time, newest first.

What it does, for a request ``req`` and a scope ``scope``:

1. The mode, then the scope (``plan_tiers``: ``EhrAccessError`` for an EHR
   outside it) are checked, and the filters' values (``check_filters``),
   before anything is read. If no tier is searched, nothing is read.
2. One query of :mod:`ehr_strata.retrieval.aql_library`, chosen by the
   filters (``select_query``), reads the requested EHR's compositions, each
   row with its version UID, commit time and canonical JSON. Only that EHR
   is read, and no edge or link is followed.
3. Each composition is flattened (``ehr_strata.canonical.flatten``) with the
   row's UID and commit time. The flattener walks the canonical JSON in
   document order; an item's entry path is the one it gives, never an AQL
   row position (ADR-0021, amendment). A record whose composition UID or EHR
   is not the row's gives no item, nor does an entry the flattener skips
   (it fails closed for Tier 2), nor a row it cannot read.
4. Each record is tiered by ``tiering`` (the rule file and the overrides,
   :class:`RuleTiering`) at ``req.as_of``, or at the instant the retriever
   was configured with, which the evaluation sets to the index's ``as_of``.
   A record whose override cannot be applied (``OverrideConflictError``,
   ``OverrideMismatchError``) gives no item, for every caller alike, so no
   error and no difference depends on Tier 2.
5. A record whose tiers within the scope include no searched tier is
   dropped here, before anything else is read from it: a Tier 2 record for
   a caller without the Tier 2 scope contributes nothing to any other item,
   count, score or order. Every other record must match every filter
   (``StructuredFilter.matches``: numbers compared as numbers, project rule
   5) and share at least one word with the question (:func:`question_terms`
   over the question and over the record's text).
6. Each searched tier, ascending, lists its newest ``k_per_tier`` records not
   listed under a lower tier: the score is the entry time
   (:func:`time_score`), ties broken by record ID, undated records last.
   An item's ``tiers`` are its tiers within the scope, its text the
   record's serialised text (``ehr_strata.embed.serialise``, the text the
   index holds), and its provenance the record's.

The question is matched by words, never parsed for numbers or meaning, and
the time weighting of the request is not read: the flat baselines have fixed
orders of their own (ADR-0022). The score is a ranking signal and nothing
else (project rule 4). Decisions are in ADR-0022, amendment for issue 36.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID

from ehr_strata.canonical import FlattenResult, flatten
from ehr_strata.contracts import (
    CanonicalRecord,
    ContextItem,
    IndexVersion,
    LayeredContext,
    RetrievalMode,
    RetrievalRequest,
    Scope,
    Tier,
    TierAssignment,
    plan_tiers,
)
from ehr_strata.contracts.records import ensure_aware
from ehr_strata.embed.serialise import serialise
from ehr_strata.openehr import AqlResult
from ehr_strata.openehr.models import parse_datetime
from ehr_strata.retrieval.aql_library import COLUMNS, select_query
from ehr_strata.retrieval.filters import check_filters, matches_all
from ehr_strata.tiers import (
    EMPTY,
    OverrideConflictError,
    OverrideMismatchError,
    OverrideSet,
    RuleSet,
    assign,
)

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "UNDATED_SCORE",
    "AqlReader",
    "FlatAqlRetriever",
    "Flattener",
    "RuleTiering",
    "Tiering",
    "question_terms",
    "time_score",
]

DEFAULT_PAGE_SIZE: Final = 100
"""Rows per AQL page. Each row holds a whole composition."""

UNDATED_SCORE: Final = -1.0e12
"""The score of a record without an entry time: below the score of every
dated one (the earliest ``datetime``, year 1, scores about ``-6.2e10``)."""

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND: Final = timedelta(microseconds=1)
_WORD: Final = re.compile(r"[a-z0-9]+")


def time_score(entry_time: datetime | None) -> float:
    """Return the score of an entry at ``entry_time``: seconds since the Unix epoch.

    Newer entries score higher. The instant is read as an instant, whatever
    offset or zone it is written in (whole microseconds since the epoch,
    then divided by a million: exact for every instant of the next hundred
    thousand years). ``None`` gives :data:`UNDATED_SCORE`.
    """
    if entry_time is None:
        return UNDATED_SCORE
    return ((ensure_aware(entry_time) - _EPOCH) // _MICROSECOND) / 1_000_000


def question_terms(text: str) -> frozenset[str]:
    """Return the words of ``text``: lower-cased runs of the letters a-z and digits.

    The same split as the index's lexical search (``index.store``): "ng/L"
    is the two words "ng" and "l". No stemming and no stop words.
    """
    return frozenset(_WORD.findall(text.lower()))


class AqlReader(Protocol):
    """What the mode needs of the CDR: one AQL query, all its pages.

    ``ehr_strata.openehr.OpenEhrClient`` has it.
    """

    async def query_all(
        self,
        q: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        page_size: int = 1000,
    ) -> AqlResult:
        """Run ``q`` with ``parameters`` page by page and return every row."""
        ...


class Flattener(Protocol):
    """Turns one composition into its records, as ``ehr_strata.canonical.flatten`` does."""

    def __call__(
        self,
        composition: object,
        *,
        ehr_id: UUID,
        time_committed: datetime,
        composition_uid: str,
    ) -> FlattenResult:
        """Return the records of ``composition`` in document order."""
        ...


class Tiering(Protocol):
    """Assigns a record its tiers at an instant; :class:`RuleTiering` is the real one."""

    @property
    def rules_version(self) -> str:
        """The version of the rule file the assignments come from."""
        ...

    def assign(self, record: CanonicalRecord, as_of: datetime) -> TierAssignment:
        """Return the tiers of ``record`` at ``as_of``."""
        ...


@dataclass(frozen=True, slots=True)
class RuleTiering:
    """Tiers with a rule file and clinician overrides, as the index does (SPEC section 7)."""

    rules: RuleSet
    """From ``ehr_strata.tiers.load_rules``."""
    overrides: OverrideSet = EMPTY
    """From ``ehr_strata.tiers.load_overrides``; none by default."""

    @property
    def rules_version(self) -> str:
        """The rule file's ``version``."""
        return self.rules.version

    def assign(self, record: CanonicalRecord, as_of: datetime) -> TierAssignment:
        """Return ``ehr_strata.tiers.assign`` of ``record`` at ``as_of``.

        Raises:
            OverrideConflictError: as ``assign``.
            OverrideMismatchError: as ``assign``.
        """
        return assign(record, self.rules, as_of, self.overrides)


@dataclass(frozen=True, slots=True)
class _Candidate:
    record: CanonicalRecord
    assignment: TierAssignment
    tiers: frozenset[Tier]
    """The record's tiers within the scope."""
    text: str

    @property
    def record_id(self) -> str:
        return self.record.record_id

    @property
    def key(self) -> tuple[float, str]:
        return (-time_score(self.record.entry_time), self.record_id)


class FlatAqlRetriever:
    """The ``flat_aql`` mode over EHRbase; implements ``Retriever``.

    ``cdr`` runs the library's AQL (an ``OpenEhrClient``). ``tiering`` tiers
    every record read (:class:`RuleTiering` with the configured rule file
    and overrides). ``as_of`` is the instant tiers are assigned at when the
    request gives none; the evaluation sets it to the index's ``as_of``, and
    the clock is never read. ``text`` and ``flattener`` default to the
    index's serialised text and the flattener; ``page_size`` is the number
    of rows per AQL page.
    """

    mode: RetrievalMode = "flat_aql"

    def __init__(
        self,
        cdr: AqlReader,
        tiering: Tiering,
        *,
        as_of: datetime,
        text: Callable[[CanonicalRecord], str] = serialise,
        flattener: Flattener = flatten,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        """Serve the EHRs ``cdr`` reads, tiered by ``tiering`` at ``as_of`` by default.

        Raises:
            ValueError: if ``as_of`` has no UTC offset, or ``page_size`` is
                below 1.
        """
        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        self._cdr = cdr
        self._tiering = tiering
        self._as_of = ensure_aware(as_of)
        self._text = text
        self._flattener = flattener
        self._page_size = page_size

    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext:
        """Return the newest matching entries of each searched tier, as far as ``scope`` allows.

        Raises:
            ValueError: if ``req.mode`` is not ``flat_aql``.
            EhrAccessError: if ``req.ehr_id`` is not in ``scope.ehr_ids``.
            FilterValueError: if a filter compares a value no record can hold.
            ehr_strata.openehr.OpenEhrError: as the client raises it.
        """
        if req.mode != self.mode:
            raise ValueError(f"this retriever implements mode {self.mode!r}, not {req.mode!r}")
        plan = plan_tiers(req, scope)
        check_filters(req.filters)
        as_of = req.as_of or self._as_of
        version = IndexVersion(
            rules_version=self._tiering.rules_version,
            as_of=as_of,
            embedding_model_id=None,
            fts_config=None,
            ingestion_watermark=None,
        )
        lists: dict[Tier, tuple[ContextItem, ...]] = {0: (), 1: (), 2: ()}
        if plan.searched:
            candidates = await self._candidates(req, scope, frozenset(plan.searched), as_of)
            listed: set[str] = set()
            for tier in plan.searched:
                pool = [c for c in candidates if tier in c.tiers and c.record_id not in listed]
                chosen = sorted(pool, key=lambda c: c.key)[: req.k_per_tier]
                lists[tier] = tuple(_item(c) for c in chosen)
                listed |= {c.record_id for c in chosen}
        return LayeredContext(
            ehr_id=req.ehr_id,
            mode=req.mode,
            as_of=as_of,
            tier0=lists[0],
            tier1=lists[1],
            tier2=lists[2],
            searched_tiers=plan.searched,
            withheld_tiers=plan.withheld,
            not_requested_tiers=plan.not_requested,
            ablations=req.ablations,
            index_version=version,
        )

    async def _candidates(
        self, req: RetrievalRequest, scope: Scope, searched: frozenset[Tier], as_of: datetime
    ) -> list[_Candidate]:
        """Read, flatten and tier the EHR's compositions; keep what may be listed."""
        selected = select_query(req.ehr_id, req.filters)
        if selected is None:
            return []
        query, params = selected
        result = await self._cdr.query_all(query.text, params, page_size=self._page_size)
        terms = question_terms(req.question)
        candidates: dict[str, _Candidate] = {}
        for uid, committed, composition in _rows(result):
            for record in self._records(req.ehr_id, uid, committed, composition):
                try:
                    assignment = self._tiering.assign(record, as_of)
                except (OverrideConflictError, OverrideMismatchError):
                    continue
                tiers = assignment.tiers & scope.tiers
                if not tiers & searched:
                    continue  # never read further: withheld, not requested or unassigned
                if not matches_all(req.filters, record):
                    continue
                text = self._text(record)
                if terms & question_terms(text):
                    candidates[record.record_id] = _Candidate(record, assignment, tiers, text)
        return list(candidates.values())

    def _records(
        self, ehr_id: UUID, uid: str, committed: datetime, composition: Mapping[str, Any]
    ) -> Sequence[CanonicalRecord]:
        """The records of one composition, or none if one is not the row's."""
        result = self._flattener(
            composition, ehr_id=ehr_id, time_committed=committed, composition_uid=uid
        )
        records = result.records
        if any(
            r.provenance.composition_uid != uid or r.provenance.ehr_id != ehr_id for r in records
        ):
            return ()
        return records


def _rows(result: AqlResult) -> list[tuple[str, datetime, Mapping[str, Any]]]:
    """The rows of a library query that can be read, each composition once.

    A row without a UID, a commit time or a composition gives nothing; so
    does a second row of a composition (paging can repeat one).

    Raises:
        RuntimeError: if the result does not have the library's columns.
    """
    names = result.column_names
    if names != COLUMNS:
        raise RuntimeError(f"an AQL result of the library has the columns {COLUMNS}")
    rows: list[tuple[str, datetime, Mapping[str, Any]]] = []
    seen: set[str] = set()
    for uid, committed, composition in result.rows:
        when = _committed(committed)
        if not isinstance(uid, str) or uid in seen or when is None:
            continue
        if not isinstance(composition, Mapping):
            continue
        seen.add(uid)
        rows.append((uid, when, composition))
    return rows


def _committed(value: object) -> datetime | None:
    """The commit time of a ``DV_DATE_TIME`` as the query returns it, or ``None``."""
    if not isinstance(value, Mapping) or not isinstance(value.get("value"), str):
        return None
    try:
        return parse_datetime(value["value"])
    except ValueError:
        return None


def _item(candidate: _Candidate) -> ContextItem:
    record = candidate.record
    return ContextItem(
        record_id=record.record_id,
        tiers=candidate.tiers,
        band=candidate.assignment.band if 0 in candidate.tiers else None,
        text=candidate.text,
        codes=record.codes,
        quantities=record.quantities,
        entry_time=record.entry_time,
        score=time_score(record.entry_time),
        reached_by=(),
        rules_fired=candidate.assignment.rules_fired,
        provenance=record.provenance,
    )
