"""The ingestion worker (issue 23, ADR-0008), on the in-memory ``FakeCdr`` and store.

Criterion 1: after a composition is created, updated or deleted, one cycle
makes the index reflect it. Criterion 3: a second cycle with no CDR change
writes nothing. Criterion 4: a composition that fails to flatten is logged
with its UID and does not stop the cycle. Also: rebuild equals incremental
ingestion, a crash between two writes loses nothing, and the watermark does
not pass a composition that failed. The same behaviour against EHRbase and
PostgreSQL is in ``tests/integration/test_ingest.py``.

The composition is the synthetic ``encounter.json`` fixture of the flattener
tests (every free text starts with ``SYNTHETIC``; its sources are listed in
``tests/unit/canonical/test_flatten.py``).
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import ehr_strata.ingest.worker as worker_module
from ehr_strata.canonical import flatten
from ehr_strata.contracts import Embedder, TierAssignment
from ehr_strata.embed import HashingEmbedder
from ehr_strata.ingest.worker import CycleReport, IngestStateError, run_cycle
from ehr_strata.tiers import Override, OverrideSet, RuleSet, assign, load_rules
from support.ingest_fakes import FakeCdr, RecordingStore

pytestmark = pytest.mark.anyio

FIXTURE = Path(__file__).parents[1] / "canonical" / "fixtures" / "encounter.json"
EHR = UUID("11111111-1111-4111-8111-111111111111")
OTHER_EHR = UUID("22222222-2222-4222-8222-222222222222")
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
OVERLAP = timedelta(minutes=5)
ACTION = "openEHR-EHR-ACTION.medication.v1"
FAMILY = "openEHR-EHR-EVALUATION.family_history.v2"
ADMIN = "openEHR-EHR-ADMIN_ENTRY.translation_requirements.v1"
PROBLEM = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
STORED_UID = "c0000000-0000-4000-8000-000000000016::local.ehrbase.org::1"


class CountingEmbedder:
    """Counts embed calls and texts, and embeds with the wrapped embedder."""

    def __init__(self, inner: Embedder) -> None:
        self.model_id = inner.model_id
        self.dim = inner.dim
        self._inner = inner
        self.calls = 0
        self.texts = 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        self.texts += len(texts)
        return self._inner.embed(texts)


class FailingEmbedder(CountingEmbedder):
    """Raises ``OSError`` for every batch (``always``) or for a text with ``marker``."""

    def __init__(self, inner: Embedder, *, always: bool = False, marker: str = "") -> None:
        super().__init__(inner)
        self._always = always
        self._marker = marker

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._always or any(self._marker and self._marker in t for t in texts):
            raise OSError("model unavailable")
        return super().embed(texts)


def encounter() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data


def without(composition: dict[str, Any], archetype_id: str) -> dict[str, Any]:
    changed = copy.deepcopy(composition)
    changed["content"] = [e for e in changed["content"] if e["archetype_node_id"] != archetype_id]
    return changed


def renamed(composition: dict[str, Any], archetype_id: str, name: str) -> dict[str, Any]:
    changed = copy.deepcopy(composition)
    for entry in changed["content"]:
        if entry["archetype_node_id"] == archetype_id:
            entry["name"]["value"] = name
    return changed


@pytest.fixture
def rules() -> RuleSet:
    return load_rules()


@pytest.fixture
def embedder() -> Embedder:
    return HashingEmbedder(dim=16)


def new_store(embedder: Embedder) -> RecordingStore:
    return RecordingStore(embedder.dim, embedder.model_id)


@pytest.fixture
def store(embedder: Embedder) -> RecordingStore:
    return new_store(embedder)


@pytest.fixture
def cdr() -> FakeCdr:
    return FakeCdr()


async def cycle(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder, **kwargs: Any
) -> CycleReport:
    return await run_cycle(
        cdr, store, rules=rules, embedder=embedder, as_of=AS_OF, overlap=OVERLAP, **kwargs
    )


def expected_tiers(uid: str, body: dict[str, Any], rules: RuleSet) -> dict[str, frozenset[int]]:
    """What the flattener and the rules make of ``body``, assigned records only."""
    stored = copy.deepcopy(body)
    stored["uid"] = {"_type": "OBJECT_VERSION_ID", "value": uid}
    result = flatten(stored, ehr_id=EHR, time_committed=T0)
    found = {}
    for record in result.records:
        tiers = assign(record, rules, AS_OF).tiers
        if tiers:
            found[record.record_id] = tiers
    return found


# --- Criterion 1: create, update, delete --------------------------------------------------


async def test_a_new_composition_is_indexed_after_one_cycle(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    uid = cdr.commit(EHR, encounter(), T0)

    report = await cycle(cdr, store, rules, embedder)

    stored = store.records_of(EHR)
    assert {rid: s.tiers for rid, s in stored.items()} == expected_tiers(uid, encounter(), rules)
    assert len(stored) == 9
    for record in stored.values():
        # Every stored record keeps the composition UID and the path within it.
        assert record.record.provenance.composition_uid == uid
        assert record.record.provenance.entry_path.startswith("/content[")
        assert record.record.provenance.time_committed == T0
        assert record.text
    # Tier 2 records are in Tier 2 only.
    family = [s for s in stored.values() if s.record.provenance.archetype_node_id == FAMILY]
    assert [s.tiers for s in family] == [frozenset({2})]
    assert report.watermark_after == T0
    assert report.records_written == 9
    assert report.touched_ehrs == frozenset({EHR})
    assert report.failed == () and report.partial == ()
    meta = await store.meta()
    assert (meta.ingestion_watermark, meta.as_of, meta.rules_version) == (T0, AS_OF, rules.version)


async def test_an_updated_composition_replaces_its_records_after_one_cycle(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    before = store.records_of(EHR)
    (action_id,) = [
        rid for rid, s in before.items() if s.record.provenance.archetype_node_id == ACTION
    ]

    changed = renamed(without(encounter(), ACTION), FAMILY, "SYNTHETIC family history v2")
    second = cdr.update(first, changed, T0 + timedelta(minutes=10))
    report = await cycle(cdr, store, rules, embedder)

    after = store.records_of(EHR)
    assert action_id not in after
    assert set(after) == set(before) - {action_id}
    assert {s.record.provenance.composition_uid for s in after.values()} == {second}
    (family,) = [s for s in after.values() if s.record.provenance.archetype_node_id == FAMILY]
    assert family.record.name == "SYNTHETIC family history v2"
    assert family.tiers == frozenset({2})
    assert report.records_removed == 1
    assert report.watermark_after == T0 + timedelta(minutes=10)


async def test_a_deleted_composition_is_removed_after_one_cycle(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    kept = cdr.commit(EHR, encounter(), T0)
    gone = cdr.commit(OTHER_EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    assert store.records_of(OTHER_EHR)

    cdr.delete(gone, T0 + timedelta(hours=2))
    report = await cycle(cdr, store, rules, embedder)

    assert store.records_of(OTHER_EHR) == {}
    assert {s.record.provenance.composition_uid for s in store.records_of(EHR).values()} == {kept}
    assert report.compositions_deleted == 1
    assert report.records_removed == 9
    assert report.touched_ehrs == frozenset({OTHER_EHR})


async def test_a_deletion_long_after_the_watermark_is_still_found(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    # AQL shows no deletion; the live listing finds it whatever the window.
    gone = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    store.set_watermark(T0 + timedelta(days=30))
    cdr.delete(gone, T0 + timedelta(days=1))

    await cycle(cdr, store, rules, embedder)

    assert store.records_of(EHR) == {}


async def test_an_indexed_composition_whose_version_changed_outside_the_window_is_refreshed(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    second = cdr.update(first, without(encounter(), ACTION), T0 + timedelta(minutes=1))
    store.set_watermark(T0 + timedelta(days=30))

    await cycle(cdr, store, rules, embedder)

    stored = store.records_of(EHR)
    assert len(stored) == 8
    assert {s.record.provenance.composition_uid for s in stored.values()} == {second}


# --- Criterion 3: idempotence -------------------------------------------------------------


async def test_a_second_cycle_without_change_writes_nothing(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    cdr.commit(EHR, encounter(), T0)
    cdr.commit(OTHER_EHR, without(encounter(), FAMILY), T0 + timedelta(seconds=1))
    await cycle(cdr, store, rules, embedder)
    fingerprint = await store.fingerprint()
    meta = await store.meta()
    writes = store.writes

    report = await cycle(cdr, store, rules, embedder)

    assert store.writes == writes
    assert report.writes == 0
    assert report.records_written == report.records_removed == 0
    assert report.touched_ehrs == frozenset()
    assert await store.fingerprint() == fingerprint
    assert await store.meta() == meta
    # The overlap is read again, and found unchanged.
    assert report.changes_read == 2


async def test_a_cycle_on_an_empty_cdr_writes_only_the_reference_instant(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    report = await cycle(cdr, store, rules, embedder)
    assert report.watermark_after is None
    meta = await store.meta()
    assert (meta.as_of, meta.rules_version, meta.ingestion_watermark) == (
        AS_OF,
        rules.version,
        None,
    )

    again = await cycle(cdr, store, rules, embedder)
    assert again.writes == 0


# --- Criterion 4: a composition that fails ------------------------------------------------


async def test_a_composition_with_entries_that_cannot_be_flattened_is_logged_and_kept_partial(
    cdr: FakeCdr,
    store: RecordingStore,
    rules: RuleSet,
    embedder: Embedder,
    caplog: pytest.LogCaptureFixture,
) -> None:
    damaged = encounter()
    # A subject that may be a relative: the flattener skips the entry (fail closed).
    for entry in damaged["content"]:
        if entry["archetype_node_id"] == ACTION:
            del entry["subject"]
    broken = cdr.commit(EHR, damaged, T0)
    unreadable = encounter()
    del unreadable["category"]
    hopeless = cdr.commit(EHR, unreadable, T0 + timedelta(seconds=1))
    good = cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=2))

    with caplog.at_level(logging.INFO, logger="ehr_strata.ingest"):
        report = await cycle(cdr, store, rules, embedder)

    # The cycle went on: the other compositions are indexed.
    assert {s.record.provenance.composition_uid for s in store.records_of(OTHER_EHR).values()} == {
        good
    }
    # What is stored for the damaged one: exactly the entries the flattener could read.
    stored = store.records_of(EHR)
    assert {s.record.provenance.composition_uid for s in stored.values()} == {broken}
    assert ACTION not in {s.record.provenance.archetype_node_id for s in stored.values()}
    assert len(stored) == 8
    partial = {p.composition_uid: p for p in report.partial}
    assert set(partial) == {broken, hopeless}
    assert partial[broken].skipped_entries == 1
    assert "unknown_subject" in partial[broken].problems
    assert partial[hopeless].skipped_entries == 9
    assert "unknown_composition_category" in partial[hopeless].problems
    assert report.failed == ()
    # Diagnostics are deterministic: retrying would give the same, so the
    # watermark moves on and the warning names the UID and the problem codes.
    assert report.watermark_after == T0 + timedelta(seconds=2)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(broken in m and "unknown_subject" in m for m in warnings)
    assert any(hopeless in m and "unknown_composition_category" in m for m in warnings)


async def test_an_entry_that_is_skipped_in_a_new_version_loses_its_old_record(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    damaged = encounter()
    for entry in damaged["content"]:
        if entry["archetype_node_id"] == ACTION:
            entry["subject"] = {"_type": "SOMETHING_ELSE"}
    cdr.update(first, damaged, T0 + timedelta(minutes=1))

    await cycle(cdr, store, rules, embedder)

    archetypes = {s.record.provenance.archetype_node_id for s in store.records_of(EHR).values()}
    assert ACTION not in archetypes


async def test_a_composition_whose_flattening_raises_is_logged_and_retried(
    cdr: FakeCdr,
    store: RecordingStore,
    rules: RuleSet,
    embedder: Embedder,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good_before = cdr.commit(OTHER_EHR, encounter(), T0)
    bad = cdr.commit(EHR, encounter(), T0 + timedelta(seconds=1))
    good_after = cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=2))
    real_flatten = worker_module.flatten

    def flaky(composition: Any, **kwargs: Any) -> Any:
        if composition["uid"]["value"] == bad:
            raise RuntimeError("SYNTHETIC-secret-value must never be logged")
        return real_flatten(composition, **kwargs)

    monkeypatch.setattr(worker_module, "flatten", flaky)
    with caplog.at_level(logging.INFO, logger="ehr_strata.ingest"):
        report = await cycle(cdr, store, rules, embedder)

    uids = {s.record.provenance.composition_uid for s in store.records_of(OTHER_EHR).values()}
    assert uids == {good_before, good_after}
    assert store.records_of(EHR) == {}
    (failure,) = report.failed
    assert failure.composition_uid == bad
    assert failure.reason == "RuntimeError"
    # The watermark does not pass the failed composition, so it is read again.
    assert report.watermark_after == T0 + timedelta(seconds=1)
    messages = [r.getMessage() for r in caplog.records]
    assert any(bad in m and "RuntimeError" in m for m in messages)
    assert not any("SYNTHETIC" in m for m in messages)

    monkeypatch.setattr(worker_module, "flatten", real_flatten)
    retried = await cycle(cdr, store, rules, embedder)

    assert retried.failed == ()
    assert {s.record.provenance.composition_uid for s in store.records_of(EHR).values()} == {bad}
    assert retried.watermark_after == T0 + timedelta(seconds=2)


async def test_a_composition_that_cannot_be_fetched_is_logged_and_retried(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    bad = cdr.commit(EHR, encounter(), T0)
    good = cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=1))
    cdr.failing.add(bad)

    report = await cycle(cdr, store, rules, embedder)

    assert [f.composition_uid for f in report.failed] == [bad]
    assert report.failed[0].reason == "ServerError"
    assert store.records_of(OTHER_EHR)
    assert report.watermark_after == T0

    cdr.failing.clear()
    await cycle(cdr, store, rules, embedder)
    assert {s.record.provenance.composition_uid for s in store.records_of(EHR).values()} == {bad}
    assert {s.record.provenance.composition_uid for s in store.records_of(OTHER_EHR).values()} == {
        good
    }


async def test_a_failed_fetch_of_a_new_version_withdraws_the_composition(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    # Fail closed (rule 6): the content of the new version is unknown, so
    # nothing of the old one may stay readable.
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    second = cdr.update(first, without(encounter(), ACTION), T0 + timedelta(minutes=1))
    cdr.failing.add(second)

    report = await cycle(cdr, store, rules, embedder)

    assert [(f.composition_uid, f.reason) for f in report.failed] == [(second, "ServerError")]
    assert store.records_of(EHR) == {}
    assert report.records_removed == 9
    assert report.watermark_after == T0 + timedelta(minutes=1)

    again = await cycle(cdr, store, rules, embedder)
    assert [f.composition_uid for f in again.failed] == [second]
    assert again.writes == 0
    assert store.records_of(EHR) == {}

    cdr.failing.clear()
    await cycle(cdr, store, rules, embedder)
    assert {s.record.provenance.composition_uid for s in store.records_of(EHR).values()} == {second}


async def test_a_new_version_that_moves_an_entry_to_tier_2_and_fails_leaves_nothing_readable(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    assert store.without_tier2_records(EHR)
    about_relative = copy.deepcopy(encounter())
    for entry in about_relative["content"]:
        if entry["archetype_node_id"] == ACTION:
            entry["subject"] = {"_type": "PARTY_RELATED", "name": "SYNTHETIC relative"}
    cdr.update(first, about_relative, T0 + timedelta(minutes=1))

    report = await cycle(cdr, store, rules, FailingEmbedder(embedder, always=True))

    assert len(report.failed) == 1
    assert report.failed[0].reason == "OSError"
    assert store.records_of(EHR) == {}
    assert store.without_tier2_records(EHR) == {}

    await cycle(cdr, store, rules, embedder)
    (action,) = [
        s for s in store.records_of(EHR).values() if s.record.provenance.archetype_node_id == ACTION
    ]
    assert action.tiers == frozenset({2})


async def test_a_new_composition_partly_written_and_refused_is_withdrawn_and_retried(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    bad = cdr.commit(EHR, encounter(), T0)
    good = cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=1))
    # The store refuses the last record of the composition: the others were written.
    last = list(expected_tiers(bad, encounter(), rules))[-1]
    store.refused.add(last)

    for _ in range(2):
        report = await cycle(cdr, store, rules, embedder)
        # A store ValueError does not stop the cycle.
        assert {
            s.record.provenance.composition_uid for s in store.records_of(OTHER_EHR).values()
        } == {good}
        # Reported, withdrawn and kept for retry, every cycle until it succeeds.
        assert [(f.composition_uid, f.reason) for f in report.failed] == [(bad, "ValueError")]
        assert store.records_of(EHR) == {}
        assert report.watermark_after == T0

    store.refused.clear()
    done = await cycle(cdr, store, rules, embedder)
    assert done.failed == ()
    assert len(store.records_of(EHR)) == 9
    rebuilt = new_store(embedder)
    await cycle(cdr, rebuilt, rules, embedder)
    assert await rebuilt.fingerprint() == await store.fingerprint()


async def test_a_crash_after_a_withdraw_outside_the_window_does_not_forget_the_composition(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    # X is indexed at v1; v2 is live but committed before the window start.
    x = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    x2 = cdr.update(x, without(encounter(), ACTION), T0 + timedelta(minutes=1))
    store.set_watermark(T0 + timedelta(days=30))
    # Y is in the window and is written after X fails.
    cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(days=30))
    cdr.failing.add(x2)
    store.fail_upsert_after = 1

    with pytest.raises(RuntimeError, match="simulated crash"):
        await cycle(cdr, store, rules, embedder)
    # X was withdrawn; the watermark that brings it back was written first.
    assert store.records_of(EHR) == {}
    assert (await store.meta()).ingestion_watermark == T0 + timedelta(minutes=1)

    cdr.failing.clear()
    for _ in range(3):
        await cycle(cdr, store, rules, embedder)
    assert len(store.records_of(EHR)) == 8
    rebuilt = new_store(embedder)
    await cycle(cdr, rebuilt, rules, embedder)
    assert await rebuilt.fingerprint() == await store.fingerprint()


async def test_a_failed_fetch_of_a_complete_unchanged_composition_does_not_withdraw_it(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    a = cdr.commit(EHR, encounter(), T0)
    cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=1))
    await cycle(cdr, store, rules, embedder)
    before = store.records_of(EHR)
    cdr.failing.add(a)

    report = await cycle(cdr, store, rules, embedder)

    # Every stored record is at the live version and the composition was
    # completed before the watermark: nothing about it is unknown.
    assert [f.composition_uid for f in report.failed] == [a]
    assert store.records_of(EHR) == before
    assert report.records_removed == 0
    # Still retried: the watermark is held at its commit time.
    assert report.watermark_after == T0

    cdr.failing.clear()
    counting = CountingEmbedder(embedder)
    done = await cycle(cdr, store, rules, counting)
    assert done.failed == ()
    assert done.records_written == 0
    assert counting.texts == 0
    assert done.watermark_after == T0 + timedelta(seconds=1)


async def test_a_composition_written_in_part_before_a_crash_is_withdrawn_when_it_fails(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    cdr.commit(OTHER_EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    # X becomes visible late, with a commit time behind the watermark, and the
    # cycle that reads it crashes after two of its nine records.
    x = cdr.commit(EHR, encounter(), T0 - timedelta(minutes=1))
    store.fail_upsert_after = 3
    with pytest.raises(RuntimeError, match="simulated crash"):
        await cycle(cdr, store, rules, embedder)
    assert len(store.records_of(EHR)) == 2
    # Every stored record is at the live version, yet the set is not complete.
    cdr.failing.add(x)

    report = await cycle(cdr, store, rules, embedder)

    assert [f.composition_uid for f in report.failed] == [x]
    assert store.records_of(EHR) == {}
    cdr.failing.clear()
    await cycle(cdr, store, rules, embedder)
    assert len(store.records_of(EHR)) == 9


async def test_a_failed_fetch_withdraws_a_composition_whose_stored_tiers_are_out_of_date(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    a = cdr.commit(EHR, encounter(), T0)
    cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=1))
    await cycle(cdr, store, rules, embedder)
    (admin,) = [
        s for s in store.records_of(EHR).values() if s.record.provenance.archetype_node_id == ADMIN
    ]
    # An override now puts an entry in Tier 2 alone; the stored Tier 0 copy
    # must not stay readable while the composition cannot be read.
    overrides = OverrideSet(
        (
            Override(
                override_id="synthetic-2",
                versioned_object_id=UUID(a.split("::")[0]),
                entry_path=admin.record.provenance.entry_path,
                tiers=frozenset({2}),
                author="synthetic-clinician",
                time=T0,
                reason="SYNTHETIC test of a move to Tier 2",
            ),
        )
    )
    cdr.failing.add(a)

    report = await cycle(cdr, store, rules, embedder, overrides=overrides)

    assert [f.composition_uid for f in report.failed] == [a]
    assert store.without_tier2_records(EHR) == {}
    assert store.records_of(EHR) == {}


async def test_a_failed_refresh_outside_the_window_moves_the_watermark_back_to_retry_it(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    second = cdr.update(first, without(encounter(), ACTION), T0 + timedelta(minutes=1))
    store.set_watermark(T0 + timedelta(days=30))
    cdr.failing.add(second)

    report = await cycle(cdr, store, rules, embedder)

    assert [f.composition_uid for f in report.failed] == [second]
    assert store.records_of(EHR) == {}
    assert report.watermark_after == T0 + timedelta(minutes=1)
    cdr.failing.clear()
    await cycle(cdr, store, rules, embedder)
    assert len(store.records_of(EHR)) == 8


async def test_two_failures_hold_the_watermark_at_the_earlier(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    later = cdr.commit(EHR, encounter(), T0 + timedelta(seconds=5))
    earlier = cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=2))
    cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=9))
    cdr.failing.update({later, earlier})

    report = await cycle(cdr, store, rules, embedder)

    assert {f.composition_uid for f in report.failed} == {later, earlier}
    assert report.watermark_after == T0 + timedelta(seconds=2)


async def test_the_watermark_never_moves_back_without_a_failure(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    # Inside the overlap, so the change read still returns the composition.
    store.set_watermark(T0 + timedelta(minutes=1))

    report = await cycle(cdr, store, rules, embedder)

    assert report.changes_read == 1
    assert report.watermark_after == T0 + timedelta(minutes=1)
    assert report.writes == 0


async def test_a_record_without_text_is_reported_and_not_indexed(
    cdr: FakeCdr,
    store: RecordingStore,
    rules: RuleSet,
    embedder: Embedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = cdr.commit(EHR, encounter(), T0)
    real = worker_module.serialise

    def blank_action(record: Any) -> str:
        return "" if record.provenance.archetype_node_id == ACTION else real(record)

    monkeypatch.setattr(worker_module, "serialise", blank_action)
    report = await cycle(cdr, store, rules, embedder)

    assert len(store.records_of(EHR)) == 8
    (problem,) = report.partial
    assert (problem.composition_uid, problem.reason, problem.problems) == (
        uid,
        "serialiser",
        ("empty_text",),
    )
    assert problem.skipped_entries == 1
    assert report.watermark_after == T0


async def test_a_composition_deleted_between_the_listing_and_the_fetch_is_removed(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    second = cdr.update(first, without(encounter(), ACTION), T0 + timedelta(minutes=1))
    fresh = cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(minutes=1))
    cdr.vanishing.update({second, fresh})

    report = await cycle(cdr, store, rules, embedder)

    assert store.records_of(EHR) == {}
    assert store.records_of(OTHER_EHR) == {}
    assert report.compositions_deleted == 1
    assert report.failed == ()


async def test_an_idle_cycle_embeds_nothing(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    cdr.commit(EHR, encounter(), T0)
    counting = CountingEmbedder(embedder)
    await cycle(cdr, store, rules, counting)
    assert counting.texts == 9

    counting.calls = counting.texts = 0
    await cycle(cdr, store, rules, counting)
    assert (counting.calls, counting.texts) == (0, 0)


async def test_only_what_differs_is_embedded(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    counting = CountingEmbedder(embedder)
    cdr.update(first, renamed(encounter(), FAMILY, "SYNTHETIC renamed"), T0 + timedelta(minutes=1))

    await cycle(cdr, store, rules, counting)

    # Every record carries the new version UID, so each one is written, but
    # only the renamed entry has a new text to embed.
    assert counting.texts == 1


async def test_an_override_that_changes_only_the_band_is_written(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    uid = cdr.commit(EHR, encounter(), T0)
    (admin,) = [
        r
        for r in flatten(
            {**encounter(), "uid": {"_type": "OBJECT_VERSION_ID", "value": uid}},
            ehr_id=EHR,
            time_committed=T0,
        ).records
        if r.provenance.archetype_node_id == ADMIN
    ]

    def pinned(band: str) -> OverrideSet:
        return OverrideSet(
            (
                Override(
                    override_id="synthetic-1",
                    versioned_object_id=UUID(uid.split("::")[0]),
                    entry_path=admin.provenance.entry_path,
                    tiers=frozenset({0}),
                    band=band,
                    author="synthetic-clinician",
                    time=T0,
                    reason="SYNTHETIC test of a band change",
                ),
            )
        )

    await cycle(cdr, store, rules, embedder, overrides=pinned("current"))
    report = await cycle(cdr, store, rules, embedder, overrides=pinned("past"))

    assert report.records_written == 1
    assert store.records_of(EHR)[admin.record_id].hits[0].band == "past"


def test_a_stored_record_is_unchanged_only_with_the_same_band_rules_and_hidden_trace() -> None:
    record = flatten(
        {**encounter(), "uid": {"_type": "OBJECT_VERSION_ID", "value": STORED_UID}},
        ehr_id=EHR,
        time_committed=T0,
    ).records[0]
    first_rule, second_rule = (rule.id for rule in load_rules().rules[:2])
    # Not an assignment the rules make; it is the case where the store hides
    # the rule trace below Tier 2.
    asg = TierAssignment(
        record_id=record.record_id,
        tiers=frozenset({0, 2}),
        band="current",
        rules_fired=(first_rule,),
        rules_version="0.2",
        as_of=AS_OF,
        override=None,
    )
    store = RecordingStore(4, "test")
    asyncio.run(store.upsert(record, asg, "text", [1.0, 0.0, 0.0, 0.0]))
    (stored,) = store.records_of(EHR).values()
    # Below Tier 2 the store keeps no rule names; that is still "unchanged".
    assert stored.hits[0].rules_fired == ()
    entry = worker_module._Entry(record, asg, "text")
    assert worker_module._unchanged(stored, entry)
    other_band = worker_module._Entry(record, asg.model_copy(update={"band": "past"}), "text")
    assert not worker_module._unchanged(stored, other_band)
    other_rules = worker_module._Entry(
        record, asg.model_copy(update={"rules_fired": (second_rule,)}), "text"
    )
    assert not worker_module._unchanged(stored, other_rules)
    assert not worker_module._unchanged(stored, worker_module._Entry(record, asg, "other text"))
    later = worker_module._Entry(record, asg.model_copy(update={"as_of": T0}), "text")
    assert not worker_module._unchanged(stored, later)


async def test_an_embedder_that_fails_fails_the_composition_only(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    uid = cdr.commit(EHR, encounter(), T0)
    report = await cycle(cdr, store, rules, FailingEmbedder(embedder, always=True))

    assert [(f.composition_uid, f.reason) for f in report.failed] == [(uid, "OSError")]
    assert store.records_of(EHR) == {}


# --- Rebuild, crash, reference instant ----------------------------------------------------


async def test_a_rebuild_gives_the_fingerprint_of_incremental_ingestion(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    a = cdr.commit(EHR, encounter(), T0)
    b = cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=1))
    await cycle(cdr, store, rules, embedder)
    cdr.update(a, without(encounter(), ACTION), T0 + timedelta(minutes=1))
    await cycle(cdr, store, rules, embedder)
    cdr.delete(b, T0 + timedelta(minutes=2))
    cdr.commit(OTHER_EHR, without(encounter(), FAMILY), T0 + timedelta(minutes=3))
    await cycle(cdr, store, rules, embedder)

    rebuilt = new_store(embedder)
    await cycle(cdr, rebuilt, rules, embedder)

    assert await rebuilt.fingerprint() == await store.fingerprint()
    assert (await rebuilt.meta()).ingestion_watermark == (await store.meta()).ingestion_watermark


async def test_a_crash_between_two_writes_loses_nothing(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    cdr.commit(EHR, encounter(), T0)
    cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=1))
    store.fail_upsert_after = 12

    with pytest.raises(RuntimeError, match="simulated crash"):
        await cycle(cdr, store, rules, embedder)
    # The watermark is written only after every write of the cycle.
    assert (await store.meta()).ingestion_watermark is None

    await cycle(cdr, store, rules, embedder)
    rebuilt = new_store(embedder)
    await cycle(cdr, rebuilt, rules, embedder)
    assert await store.fingerprint() == await rebuilt.fingerprint()


async def test_the_reference_instant_and_the_rules_are_those_the_index_was_built_with(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)

    with pytest.raises(IngestStateError, match="as_of"):
        await run_cycle(cdr, store, rules=rules, embedder=embedder, as_of=AS_OF + timedelta(days=1))
    other_rules = dataclasses.replace(load_rules(), version="9.9")
    with pytest.raises(IngestStateError, match="rules"):
        await run_cycle(cdr, store, rules=other_rules, embedder=embedder, as_of=AS_OF)
    with pytest.raises(IngestStateError, match="model"):
        await run_cycle(cdr, store, rules=rules, embedder=HashingEmbedder(dim=8), as_of=AS_OF)
    with pytest.raises(ValueError):
        await run_cycle(cdr, store, rules=rules, embedder=embedder, as_of=datetime(2026, 12, 1))


async def test_folder_paths_are_asked_for_once_per_ehr_and_reach_the_records(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    uid = cdr.commit(EHR, encounter(), T0)
    cdr.commit(EHR, without(encounter(), FAMILY), T0 + timedelta(seconds=1))
    asked: list[UUID] = []

    async def folder_paths(ehr_id: UUID) -> dict[UUID, tuple[str, ...]]:
        asked.append(ehr_id)
        return {UUID(uid.split("::")[0]): ("/episodes/SYNTHETIC-1",)}

    await cycle(cdr, store, rules, embedder, folder_paths=folder_paths)

    assert asked == [EHR]
    for stored in store.records_of(EHR).values():
        expected = (
            ("/episodes/SYNTHETIC-1",) if stored.record.provenance.composition_uid == uid else ()
        )
        assert stored.record.folder_paths == expected


async def test_nothing_from_the_content_is_logged(
    cdr: FakeCdr,
    store: RecordingStore,
    rules: RuleSet,
    embedder: Embedder,
    caplog: pytest.LogCaptureFixture,
) -> None:
    damaged = encounter()
    del damaged["content"][3]["subject"]
    cdr.commit(EHR, damaged, T0)
    with caplog.at_level(logging.DEBUG, logger="ehr_strata"):
        await cycle(cdr, store, rules, embedder)
    assert caplog.records
    for record in caplog.records:
        assert "SYNTHETIC" not in record.getMessage()
        assert str(EHR) not in record.getMessage()


def narrowing_update(composition: dict[str, Any], *, drop_admin: bool) -> dict[str, Any]:
    """A next version that moves ACTION to Tier 2 and changes other entries.

    With ``drop_admin`` it drops ADMIN and renames every entry, which also
    gives the problem diagnoses new record IDs (their entry paths move): four
    narrowing writes. Without it, the problem diagnoses keep their names and
    record IDs and nothing is dropped, so the only narrowing write is ACTION's.
    """
    changed = without(composition, ADMIN) if drop_admin else copy.deepcopy(composition)
    for i, entry in enumerate(changed["content"]):
        if drop_admin or entry["archetype_node_id"] != PROBLEM:
            entry["name"]["value"] = f"SYNTHETIC renamed {i}"
        if entry["archetype_node_id"] == ACTION:
            entry["subject"] = {"_type": "PARTY_RELATED", "name": "SYNTHETIC relative"}
    return changed


# The update writes eight records and drops three (ADMIN, and two problem
# diagnoses whose entry paths move up when ADMIN goes): at most eleven upserts,
# however the worker orders them. A position after the last write of the
# chosen strategy does not crash, and the cycle must then be complete.
NARROWING_WRITES = 11


@pytest.mark.parametrize("drop_admin", [True, False], ids=["three-dropped", "one-moved"])
@pytest.mark.parametrize("crash_at", range(1, NARROWING_WRITES + 1))
async def test_a_crash_at_any_write_of_a_narrowing_update_exposes_no_record_beyond_its_tiers(
    rules: RuleSet, embedder: Embedder, crash_at: int, drop_admin: bool
) -> None:
    # "one-moved" has a single narrowing write (ACTION into Tier 2), which is
    # made first; "three-dropped" has four, so the composition is withdrawn
    # (all nine records) and written whole.
    # ``probe`` follows the same CDR without a crash: it shows what the new
    # version assigns.
    cdr, store, probe = FakeCdr(), new_store(embedder), new_store(embedder)
    body = encounter()
    first = cdr.commit(EHR, body, T0)
    await cycle(cdr, store, rules, embedder)
    await cycle(cdr, probe, rules, embedder)
    (action,) = [
        s for s in probe.records_of(EHR).values() if s.record.provenance.archetype_node_id == ACTION
    ]
    assert 2 not in action.tiers
    cdr.update(first, narrowing_update(body, drop_admin=drop_admin), T0 + timedelta(minutes=1))
    report = await cycle(cdr, probe, rules, embedder)
    assert report.records_written == (8 if drop_admin else 9)
    assert report.records_removed == (9 if drop_admin else 0)
    allowed = {rid: s.tiers for rid, s in probe.records_of(EHR).items()}
    assert 2 in allowed[action.record.record_id]

    before = store.records_of(EHR)
    store.fail_upsert_after = crash_at
    try:
        await cycle(cdr, store, rules, embedder)
    except RuntimeError as exc:
        assert str(exc) == "simulated crash"
        after = store.records_of(EHR)
        # Either the crash came before the first write of the update (the
        # index is as it was before the cycle, behind EHRbase as between any
        # two cycles), or no record is in a tier the new version excludes.
        if after != before:
            for record_id, stored in after.items():
                allowed_tiers = allowed.get(record_id, frozenset())
                assert stored.tiers <= allowed_tiers, (record_id, stored.tiers)
    else:
        assert store.fail_upsert_after is not None
        store.fail_upsert_after = None
        assert await store.fingerprint() == await probe.fingerprint()
    await cycle(cdr, store, rules, embedder)
    assert await store.fingerprint() == await probe.fingerprint()


async def test_a_refresh_from_outside_the_window_leaves_the_newest_watermark_in_meta(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    first = cdr.commit(EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder)
    later = T0 + timedelta(days=2)
    store.set_watermark(later)
    cdr.commit(OTHER_EHR, encounter(), later)
    # Version 2 was committed long before the window start; the index holds
    # version 1, so it is read, and meta goes back to its commit time first.
    cdr.update(first, renamed(encounter(), ACTION, "SYNTHETIC renamed"), T0 + timedelta(minutes=1))

    report = await cycle(cdr, store, rules, embedder)

    assert report.failed == ()
    assert report.records_written >= 1
    assert report.watermark_after == later
    assert (await store.meta()).ingestion_watermark == later


async def test_a_failed_fetch_after_an_interrupted_first_cycle_withdraws_what_was_written(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    x = cdr.commit(EHR, encounter(), T0)
    store.fail_upsert_after = 3
    with pytest.raises(RuntimeError, match="simulated crash"):
        await cycle(cdr, store, rules, embedder)
    assert (await store.meta()).ingestion_watermark is None
    assert len(store.records_of(EHR)) == 2
    cdr.failing.add(x)

    report = await cycle(cdr, store, rules, embedder)

    assert [f.composition_uid for f in report.failed] == [x]
    assert store.records_of(EHR) == {}
    assert report.watermark_after == T0


async def test_a_failed_fetch_withdraws_when_the_stored_records_cannot_be_assigned_again(
    cdr: FakeCdr,
    store: RecordingStore,
    rules: RuleSet,
    embedder: Embedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = cdr.commit(EHR, encounter(), T0)
    cdr.commit(OTHER_EHR, encounter(), T0 + timedelta(seconds=1))
    await cycle(cdr, store, rules, embedder)
    cdr.failing.add(a)

    def refuse(record: Any, *args: Any, **kwargs: Any) -> TierAssignment:
        # The fetch of ``a`` fails, so assign sees its records only in the
        # check of what is stored.
        if record.provenance.ehr_id == EHR:
            raise ValueError("cannot assign")
        return assign(record, *args, **kwargs)

    monkeypatch.setattr(worker_module, "assign", refuse)
    report = await cycle(cdr, store, rules, embedder)

    assert [f.composition_uid for f in report.failed] == [a]
    assert store.records_of(EHR) == {}


# --- deletions and a failing edge hook (ADR-0008, amendment for #31) ----------------------


class EdgeHookDown(RuntimeError):
    """What a failing edge hook raises in these tests."""


async def failing_hook(ehrs: frozenset[UUID], excluded: frozenset[str]) -> None:
    raise EdgeHookDown("edge hook down")


async def passing_hook(ehrs: frozenset[UUID], excluded: frozenset[str]) -> None:
    return None


async def test_a_deletion_reaches_the_index_while_the_edge_hook_keeps_failing(
    cdr: FakeCdr, store: RecordingStore, rules: RuleSet, embedder: Embedder
) -> None:
    # A deletion narrows the index and must not wait for the edges: removed
    # in the first failing cycle, with the error raised and the watermark held.
    kept = cdr.commit(EHR, encounter(), T0)
    gone = cdr.commit(OTHER_EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder, edges=passing_hook)
    watermark = (await store.meta()).ingestion_watermark
    assert store.records_of(OTHER_EHR)

    cdr.delete(gone, T0 + timedelta(hours=2))
    new = cdr.commit(EHR, without(encounter(), FAMILY), T0 + timedelta(hours=3))
    for _ in range(3):
        with pytest.raises(EdgeHookDown):
            await cycle(cdr, store, rules, embedder, edges=failing_hook)
        assert store.records_of(OTHER_EHR) == {}
        assert (await store.meta()).ingestion_watermark == watermark
    versions = {s.record.provenance.composition_uid for s in store.records_of(EHR).values()}
    assert versions == {kept, new}


@pytest.mark.parametrize("hook_fails", [True, False])
async def test_a_removal_that_fails_after_the_edge_hook_is_raised_with_the_hook_error_behind_it(
    cdr: FakeCdr,
    store: RecordingStore,
    rules: RuleSet,
    embedder: Embedder,
    monkeypatch: pytest.MonkeyPatch,
    hook_fails: bool,
) -> None:
    gone = cdr.commit(OTHER_EHR, encounter(), T0)
    await cycle(cdr, store, rules, embedder, edges=passing_hook)
    watermark = (await store.meta()).ingestion_watermark
    cdr.delete(gone, T0 + timedelta(hours=2))
    cdr.commit(EHR, encounter(), T0 + timedelta(hours=3))

    class RemovalFailed(RuntimeError):
        pass

    async def refuse(versioned_object_id: str) -> int:
        raise RemovalFailed("removal failed")

    monkeypatch.setattr(store, "delete_composition", refuse)
    with pytest.raises(RemovalFailed) as caught:
        await cycle(cdr, store, rules, embedder, edges=failing_hook if hook_fails else passing_hook)
    # Neither error is lost: the removal's is raised, the hook's is its context.
    if hook_fails:
        assert isinstance(caught.value.__context__, EdgeHookDown)
    else:
        assert caught.value.__context__ is None
    assert store.records_of(OTHER_EHR)
    assert (await store.meta()).ingestion_watermark == watermark
