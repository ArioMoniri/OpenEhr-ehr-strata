"""Property tests: after any sequence of cycles the edges are those of a clean rebuild (issue 31).

Rule 1 of the project: the index is derived and can be dropped and rebuilt
at any time, so incremental ingestion with the link builder must end where a
rebuild ends. Hypothesis generates sequences of commits, updates, deletes
and cycles over two EHRs, some cycles crashing at a record write or at an
edge write, and after one clean cycle the fingerprint of the store, which
covers every edge row of both edge tables, must equal that of a fresh store
built by one cycle. After every cycle, crashed or not, no stored edge row
may have an end outside the tier the row is stored for. A rebuild over the
incrementally built store must then find nothing to replace.

Compositions are built by ``support.link_compositions``: synthetic markers,
the SNOMED CT code ``38341003`` of the client's integration tests and a code
of a test-only terminology; entries about the mother put a record in Tier 2,
an override puts one in Tier 1. Directory filings are made with the commit
they name, because a change to the directory alone is found only by a
rebuild (ADR-0020 amendment).

The link builder is bounded at three members per group, so that groups
straddle the bound and grow past it and shrink back between cycles; entries
of either EHR may be placed in Tier 2 by an override, so the mother's EHR has
Tier 2 records of its own and ``patient_to_relative`` edges come and go
(the recompute of the proband when they change, ADR-0020 amendment).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import anyio
import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from ehr_strata.contracts import EntryRef, RelativeLink
from ehr_strata.embed import HashingEmbedder
from ehr_strata.links.builder import LinkBuilder, LinkConfig, LinkedCycleReport, run_linked_cycle
from ehr_strata.openehr import Directory, NotFoundError
from ehr_strata.tiers import Override, OverrideSet, RuleSet, load_rules
from support.ingest_fakes import FakeCdr, RecordingStore
from support.link_compositions import (
    MOTHER,
    OBSERVATION,
    SNOMED,
    TEST_TERMINOLOGY,
    Spec,
    build,
    entry_path,
    folder,
    link_target,
    unit_base,
)

pytestmark = pytest.mark.property

EHR_A = UUID("aaaaaaaa-0000-4000-8000-0000000000a1")
EHR_B = UUID("bbbbbbbb-0000-4000-8000-0000000000b2")
EHRS = (EHR_A, EHR_B)
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
OVERLAP = timedelta(seconds=30)
"""Shorter than the minute between commits: a cycle re-reads only the newest."""
CODES: tuple[tuple[str, str] | None, ...] = (None, (SNOMED, "38341003"), (TEST_TERMINOLOGY, "T-2"))
RULES: RuleSet = load_rules()
BOUND = 3
"""Small, so that groups straddle the bound and cross it both ways between cycles."""
EMBEDDER = HashingEmbedder(dim=8)


@dataclass(frozen=True)
class EntryPlan:
    code: int
    relative: bool
    chronic: bool
    tier2: bool = False


entries = st.lists(
    st.builds(
        EntryPlan,
        code=st.integers(0, len(CODES) - 1),
        relative=st.booleans(),
        chronic=st.booleans(),
        tier2=st.booleans(),
    ),
    min_size=1,
    max_size=3,
)
crashes = st.one_of(
    st.none(),
    st.tuples(st.just("upsert"), st.integers(1, 4)),
    st.tuples(st.just("edges"), st.integers(1, 3)),
)
operations = st.lists(
    st.one_of(
        st.tuples(
            st.just("commit"), st.sampled_from(EHRS), entries, st.booleans(), st.integers(0, 9)
        ),
        st.tuples(st.just("update"), st.integers(0, 9), entries),
        st.tuples(st.just("delete"), st.integers(0, 9)),
        st.tuples(st.just("cycle"), crashes),
    ),
    max_size=18,
)


@dataclass
class Directories:
    """The FOLDER tree of each EHR: one episode folder holding what was filed."""

    filed: dict[UUID, list[UUID]] = field(default_factory=dict)

    async def get_directory(self, ehr_id: UUID) -> Directory:
        items = self.filed.get(ehr_id)
        if not items:
            raise NotFoundError("GET /rest/openehr/v1/ehr/{ehr_id}/directory -> 404", status=404)
        body = folder("root", folders=[folder("episodes", folders=[folder("e1", items=items)])])
        return Directory(ehr_id=ehr_id, uid="d::local.ehrbase.org::1", body=body)


@dataclass
class World:
    """The CDR, its directories and placements, and what is alive in it."""

    cdr: FakeCdr = field(default_factory=FakeCdr)
    directories: Directories = field(default_factory=Directories)
    overrides: list[Override] = field(default_factory=list)
    live: list[tuple[str, list[str]]] = field(default_factory=list)
    ehr_of: dict[UUID, UUID] = field(default_factory=dict)
    names: int = 0
    minute: int = 0

    def tick(self) -> datetime:
        self.minute += 1
        return T0 + timedelta(minutes=self.minute)

    def specs(self, ehr_id: UUID, uid: str | None, plans: list[EntryPlan]) -> list[Spec]:
        made: list[Spec] = []
        links: tuple[str, ...] = ()
        if self.live:
            target_uid, target_names = self.live[self.names % len(self.live)]
            name = target_names[0] if len(target_names) > 1 else None
            links = (link_target(ehr_id, _object_id(target_uid), name),)
        for i, plan in enumerate(plans):
            self.names += 1
            made.append(
                Spec(
                    f"E{self.names}",
                    code=CODES[plan.code],
                    relative=plan.relative,
                    links=links if i == 0 else (),
                    text=f"SYNTHETIC entry {self.names}",
                )
            )
        return made

    def place(self, uid: str, specs: list[Spec], plans: list[EntryPlan]) -> None:
        # A new version replaces the placements of the old one: they go with
        # the update, which the next cycle reads.
        self.overrides = [o for o in self.overrides if o.versioned_object_id != _object_id(uid)]
        for spec, plan in zip(specs, plans, strict=True):
            if (plan.chronic or plan.tier2) and not plan.relative:
                path = entry_path(spec.name if len(specs) > 1 else None)
                self.overrides.append(
                    Override(
                        override_id=f"SYNTHETIC-{spec.name}",
                        versioned_object_id=_object_id(uid),
                        entry_path=path,
                        archetype_id=OBSERVATION,
                        tiers=frozenset({2} if plan.tier2 else {1}),
                        band=None,
                        author="SYNTHETIC author",
                        time=T0,
                        reason="SYNTHETIC test placement",
                    )
                )

    def apply(self, operation: tuple[Any, ...]) -> None:
        kind = operation[0]
        if kind == "commit":
            _, ehr_id, plans, filed, _ = operation
            specs = self.specs(ehr_id, None, plans)
            uid = self.cdr.commit(ehr_id, build(unit_base(), specs), self.tick())
            self.ehr_of[_object_id(uid)] = ehr_id
            self.place(uid, specs, plans)
            self.live.append((uid, [s.name for s in specs]))
            if filed:
                self.directories.filed.setdefault(ehr_id, []).append(_object_id(uid))
        elif kind == "update" and len(self.live) > 1:
            _, index, plans = operation
            position = 1 + index % (len(self.live) - 1)
            uid, _ = self.live[position]
            ehr_id = self.ehr_of[_object_id(uid)]
            specs = self.specs(ehr_id, uid, plans)
            new_uid = self.cdr.update(uid, build(unit_base(), specs), self.tick())
            self.place(new_uid, specs, plans)
            self.live[position] = (new_uid, [s.name for s in specs])
        elif kind == "delete" and len(self.live) > 1:
            # The first composition holds the entry the relative link names:
            # it stays, so the link's edges change only with the mother's
            # records, which is what makes the builder recompute the proband.
            uid, _ = self.live.pop(1 + operation[1] % (len(self.live) - 1))
            self.cdr.delete(uid, self.tick())

    def builder(self, first: tuple[str, list[str]] | None) -> LinkBuilder:
        links: list[RelativeLink] = []
        if first is not None:
            uid, names = first
            ref = EntryRef(
                versioned_object_id=_object_id(uid),
                entry_path=entry_path(names[-1] if len(names) > 1 else None),
            )
            links.append(
                RelativeLink(
                    link_id="SYNTHETIC-L-1",
                    proband_ehr_id=EHR_A,
                    relative_ehr_id=EHR_B,
                    proband_entries=frozenset({ref}),
                    relationship_terminology=MOTHER[0],
                    relationship_code=MOTHER[1],
                    disclosure_allowed=True,
                )
            )
        return LinkBuilder(
            LinkConfig(episode_parent="episodes", max_group_size=BOUND),
            relative_links=links,
            directory=self.directories,
        )


def _object_id(uid: str) -> UUID:
    return UUID(uid.split("::")[0])


def new_store() -> RecordingStore:
    return RecordingStore(EMBEDDER.dim, EMBEDDER.model_id)


async def run(world: World, store: RecordingStore, builder: LinkBuilder) -> LinkedCycleReport:
    return await run_linked_cycle(
        world.cdr,
        store,
        builder=builder,
        rules=RULES,
        embedder=EMBEDDER,
        as_of=AS_OF,
        overrides=OverrideSet(tuple(world.overrides)),
        overlap=OVERLAP,
    )


def assert_rows_within_their_tiers(store: RecordingStore) -> None:
    """Every edge row joins two stored records, each in the tier the row names for it."""
    tiers = {
        record_id: stored.tiers
        for ehr_id in EHRS
        for record_id, stored in store.records_of(ehr_id).items()
    }
    for row in store.edge_rows():
        assert row.src_tier in tiers.get(row.edge.src_record_id, set()), row
        assert row.dst_tier in tiers.get(row.edge.dst_record_id, set()), row
        assert row.edge.evidence, row
        assert all(str(v).strip() for v in row.edge.evidence.values()), row


async def scenario(steps: list[tuple[Any, ...]]) -> None:
    world = World()
    # A proband entry about the mother, named by the one relative link, and
    # an entry of the mother's own EHR.
    mother = [EntryPlan(1, False, False), EntryPlan(1, True, False)]
    specs = world.specs(EHR_A, None, mother)
    first_uid = world.cdr.commit(EHR_A, build(unit_base(), specs), world.tick())
    world.ehr_of[_object_id(first_uid)] = EHR_A
    first = (first_uid, [s.name for s in specs])
    world.live.append(first)
    # The mother's own entry, placed in Tier 2 by an override: the relative
    # link gives a patient_to_relative edge to it, which commits to B and
    # updates of it move.
    world.apply(("commit", EHR_B, [EntryPlan(1, False, False, tier2=True)], False, 0))
    builder = world.builder(first)

    store = new_store()
    for step in steps:
        if step[0] != "cycle":
            world.apply(step)
            continue
        crash = step[1]
        if crash is not None:
            kind, position = crash
            if kind == "upsert":
                store.fail_upsert_after = position
            else:
                store.fail_edges_after = position
        try:
            await run(world, store, builder)
        except RuntimeError as error:
            assert crash is not None and "simulated crash" in str(error)
        store.fail_upsert_after = None
        store.fail_edges_after = None
        assert_rows_within_their_tiers(store)

    await run(world, store, builder)
    assert_rows_within_their_tiers(store)
    fresh = new_store()
    clean = await run(world, fresh, builder)
    assert await store.fingerprint() == await fresh.fingerprint()
    # What the examples exercised, for --hypothesis-show-statistics.
    if any(r.edge.edge_type == "patient_to_relative" for r in store.edge_rows()):
        event("patient_to_relative edges")
    if clean.links.limited:
        event("a group over the bound")
    report = await builder.rebuild(store)
    assert report.replaced == frozenset()


@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(steps=operations)
def test_any_sequence_of_cycles_ends_with_the_edges_of_a_rebuild(
    steps: list[tuple[Any, ...]],
) -> None:
    anyio.run(scenario, steps)
