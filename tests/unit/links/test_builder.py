"""The link builder (issue 31, ADR-0020 amendment), on the in-memory ``FakeCdr`` and store.

Criterion 1 on fakes: after ingestion the stored edges are exactly the
expected ones (the golden test on the real stack is ``tests/golden/test_edges.py``).
Criterion 2: edges with an end in Tier 2 are stored with Tier 2 and are not
seen without the Tier 2 scope. Criterion 3: after cycles of creates, updates
and deletes the fingerprint, which covers every edge row, equals that of a
rebuild (the property test is ``tests/property/test_link_rebuild_properties.py``).
Also: the configured values reach the sources, hereditary links are closed by
default and changes to them apply in the next cycle, a withdrawn or deleted
composition takes its edges along, an idle cycle writes no edge, a crash at
any write leaves no edge to a record in a tier its new version excludes and
the next cycle repairs it, blank evidence is refused and reported, and the
HTTP loggers are quieted.

Compositions are built by ``support.link_compositions``: synthetic markers,
the SNOMED CT code ``38341003`` of the client's integration tests and codes of
a test-only terminology, nothing from a patient.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.contracts import (
    CanonicalRecord,
    Edge,
    EntryRef,
    RelativeLink,
    Tier,
    TierAccessError,
    TierAssignment,
)
from ehr_strata.data.variants import load_catalogue, load_conditions
from ehr_strata.embed import HashingEmbedder
from ehr_strata.index.store import StoredEdge
from ehr_strata.links.builder import (
    DEFAULT_MAX_GROUP_SIZE,
    HTTP_LOGGERS,
    LinkBuilder,
    LinkConfig,
    LinkedCycleReport,
    LinkSourceError,
    quiet_http_logging,
    run_linked_cycle,
)
from ehr_strata.openehr import (
    Directory,
    ItemTag,
    ItemTagsDisabledError,
    NotFoundError,
    ServerError,
)
from ehr_strata.tiers import Override, OverrideSet, RuleSet, load_rules
from support.index_examples import coded, make_assignment, make_record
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

pytestmark = pytest.mark.anyio

EHR_A = UUID("aaaaaaaa-0000-4000-8000-000000000001")
EHR_B = UUID("bbbbbbbb-0000-4000-8000-000000000002")
EHR_C = UUID("cccccccc-0000-4000-8000-000000000003")
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
OVERLAP = timedelta(minutes=5)
CODE = (SNOMED, "38341003")
OTHER_CODE = (TEST_TERMINOLOGY, "T-2")
EPISODE = "episodes/e1"


def later(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


# --- fakes of the client ------------------------------------------------------------------


@dataclass
class FakeDirectories:
    """Directories by EHR, as ``OpenEhrClient.get_directory`` returns them."""

    bodies: dict[UUID, dict[str, Any]] = field(default_factory=dict)
    failing: set[UUID] = field(default_factory=set)
    reads: list[UUID] = field(default_factory=list)

    async def get_directory(self, ehr_id: UUID) -> Directory:
        self.reads.append(ehr_id)
        if ehr_id in self.failing:
            raise ServerError("GET /rest/openehr/v1/ehr/{ehr_id}/directory -> 500", status=500)
        if ehr_id not in self.bodies:
            raise NotFoundError("GET /rest/openehr/v1/ehr/{ehr_id}/directory -> 404", status=404)
        return Directory(ehr_id=ehr_id, uid="d::local.ehrbase.org::1", body=self.bodies[ehr_id])


@dataclass
class FakeTags:
    """ITEM_TAGs by versioned object ID, as ``OpenEhrClient.get_composition_tags`` returns them."""

    tags: dict[UUID, tuple[ItemTag, ...]] = field(default_factory=dict)
    item_tags_enabled: bool = True
    served: bool = True

    async def get_composition_tags(
        self, ehr_id: UUID, composition_uid: str | UUID
    ) -> tuple[ItemTag, ...]:
        if not self.served:
            raise ItemTagsDisabledError("tags are switched off on the server")
        return self.tags.get(UUID(str(composition_uid).split("::")[0]), ())


# --- the scenario -------------------------------------------------------------------------


def object_id(uid: str) -> UUID:
    return UUID(uid.split("::")[0])


def override(uid: str, name: str | None, tiers: set[Tier], label: str) -> Override:
    return Override(
        override_id=f"SYNTHETIC-{label}",
        versioned_object_id=object_id(uid),
        entry_path=entry_path(name),
        archetype_id=OBSERVATION,
        tiers=frozenset(tiers),
        band="current" if 0 in tiers else None,
        author="SYNTHETIC author",
        time=T0,
        reason="SYNTHETIC test placement",
    )


@dataclass
class Family:
    """Two EHRs: a proband A with an entry about the mother, and the mother B.

    A1 (filed in episodes/e1): A-acute (code, Tier 0), A-mother (code, about
    the mother, Tier 2). A2 (filed in episodes/e1): A-chronic (code, Tier 1 by
    override) with a LINK to A-acute. A3: A-note (Tier 0, no code, no folder).
    B1: B-own (Tier 2 by override) and B-other (Tier 0).
    """

    cdr: FakeCdr
    a1: str
    a2: str
    a3: str
    b1: str
    directories: FakeDirectories
    overrides: OverrideSet

    def link(self, *, disclosure_allowed: bool = True, link_id: str = "L-1") -> RelativeLink:
        return RelativeLink(
            link_id=link_id,
            proband_ehr_id=EHR_A,
            relative_ehr_id=EHR_B,
            proband_entries=frozenset(
                {
                    EntryRef(
                        versioned_object_id=object_id(self.a1), entry_path=entry_path("A-mother")
                    )
                }
            ),
            relationship_terminology=MOTHER[0],
            relationship_code=MOTHER[1],
            disclosure_allowed=disclosure_allowed,
        )

    def file(self) -> None:
        self.directories.bodies[EHR_A] = folder(
            "root",
            folders=[
                folder(
                    "episodes",
                    folders=[folder("e1", items=[object_id(self.a1), object_id(self.a2)])],
                )
            ],
        )


def a1_specs(*, mother: bool = True) -> list[Spec]:
    specs = [Spec("A-acute", code=CODE, text="SYNTHETIC acute")]
    if mother:
        specs.append(Spec("A-mother", code=CODE, relative=True, text="SYNTHETIC mother"))
    return specs


def family() -> Family:
    cdr = FakeCdr()
    a1 = cdr.commit(EHR_A, build(unit_base(), a1_specs()), T0)
    target = link_target(EHR_A, object_id(a1), "A-acute")
    a2 = cdr.commit(
        EHR_A,
        build(unit_base(), [Spec("A-chronic", code=CODE, links=(target,), text="SYNTHETIC c")]),
        later(1),
    )
    a3 = cdr.commit(EHR_A, build(unit_base(), [Spec("A-note", text="SYNTHETIC note")]), later(2))
    b1 = cdr.commit(
        EHR_B,
        build(
            unit_base(), [Spec("B-own", text="SYNTHETIC own"), Spec("B-other", text="SYNTHETIC")]
        ),
        later(3),
    )
    overrides = OverrideSet((override(a2, None, {1}, "chronic"), override(b1, "B-own", {2}, "own")))
    built = Family(cdr, a1, a2, a3, b1, FakeDirectories(), overrides)
    built.file()
    return built


@pytest.fixture
def rules() -> RuleSet:
    return load_rules()


@pytest.fixture
def embedder() -> HashingEmbedder:
    return HashingEmbedder(dim=16)


def new_store(embedder: HashingEmbedder) -> RecordingStore:
    return RecordingStore(embedder.dim, embedder.model_id)


def builder_for(
    fam: Family,
    *,
    links: Iterable[object] | None = None,
    config: LinkConfig | None = None,
    tags: FakeTags | None = None,
) -> LinkBuilder:
    return LinkBuilder(
        config or LinkConfig(episode_parent="episodes"),
        relative_links=[fam.link()] if links is None else links,
        directory=fam.directories,
        tags=tags,
    )


async def cycle(
    fam: Family,
    store: RecordingStore,
    builder: LinkBuilder,
    rules: RuleSet,
    embedder: HashingEmbedder,
    overrides: OverrideSet | None = None,
) -> LinkedCycleReport:
    return await run_linked_cycle(
        fam.cdr,
        store,
        builder=builder,
        rules=rules,
        embedder=embedder,
        as_of=AS_OF,
        overrides=fam.overrides if overrides is None else overrides,
        overlap=OVERLAP,
    )


# --- reading the stored edges by entry name ----------------------------------------------

Row = tuple[str, str, str, str, tuple[tuple[str, str], ...], int, int, str]
"""(table, src name, dst name, edge type, evidence, src tier, dst tier, carrier EHR)."""


def names_of(store: RecordingStore) -> dict[str, str]:
    found: dict[str, str] = {}
    for ehr_id in (EHR_A, EHR_B, EHR_C):
        for record_id, stored in store.records_of(ehr_id).items():
            found[record_id] = stored.record.name
    return found


def rows(store: RecordingStore, *, mask: Mapping[str, str] | None = None) -> set[Row]:
    """Every stored edge row by entry names; evidence values in ``mask`` are replaced."""
    names = names_of(store)
    carriers = {EHR_A: "A", EHR_B: "B", EHR_C: "C"}
    found: set[Row] = set()
    for row in store.edge_rows():
        evidence = tuple(sorted((k, (mask or {}).get(v, v)) for k, v in row.edge.evidence.items()))
        table = "tier2" if 2 in (row.src_tier, row.dst_tier) else "public"
        found.add(
            (
                table,
                names[row.edge.src_record_id],
                names[row.edge.dst_record_id],
                row.edge.edge_type,
                evidence,
                row.src_tier,
                row.dst_tier,
                carriers[row.ehr_id],
            )
        )
    return found


def both(table: str, a: tuple[str, int], b: tuple[str, int], kind: str, ev: Any) -> set[Row]:
    """A symmetric edge in both directions."""
    evidence = tuple(sorted(ev.items()))
    return {
        (table, a[0], b[0], kind, evidence, a[1], b[1], "A"),
        (table, b[0], a[0], kind, evidence, b[1], a[1], "A"),
    }


def expected_family_rows(fam: Family) -> set[Row]:
    code = {"terminology": CODE[0], "code": CODE[1]}
    acute, chronic, mother = ("A-acute", 0), ("A-chronic", 1), ("A-mother", 2)
    target = link_target(EHR_A, object_id(fam.a1), "A-acute")
    expected = (
        both("public", acute, chronic, "shared_code", code)
        | both("tier2", acute, mother, "shared_code", code)
        | both("tier2", chronic, mother, "shared_code", code)
        | both("tier2", acute, mother, "same_composition", {"composition_uid": fam.a1})
        | both("public", acute, chronic, "same_folder", {"folder": EPISODE})
        | both("tier2", mother, chronic, "same_folder", {"folder": EPISODE})
    )
    expected.add(
        (
            "public",
            "A-chronic",
            "A-acute",
            "rm_link",
            tuple(
                sorted(
                    {"meaning": "SYNTHETIC follow-up of", "type": "issue", "target": target}.items()
                )
            ),
            1,
            0,
            "A",
        )
    )
    expected.add(
        (
            "tier2",
            "A-mother",
            "B-own",
            "patient_to_relative",
            (("disclosure", "allowed"), ("relationship", "openehr:10"), ("relative_link", "L-1")),
            2,
            2,
            "A",
        )
    )
    same_b = (("composition_uid", fam.b1),)
    expected |= {
        ("tier2", "B-own", "B-other", "same_composition", same_b, 2, 0, "B"),
        ("tier2", "B-other", "B-own", "same_composition", same_b, 0, 2, "B"),
    }
    return expected


async def rebuilt(
    fam: Family, builder: LinkBuilder, rules: RuleSet, embedder: HashingEmbedder
) -> RecordingStore:
    fresh = new_store(embedder)
    await cycle(fam, fresh, builder, rules, embedder)
    return fresh


# --- Criterion 1: the stored edges are the expected ones ----------------------------------


async def test_after_ingestion_the_stored_edges_are_exactly_the_expected_ones(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)

    report = await cycle(fam, store, builder, rules, embedder)

    assert rows(store) == expected_family_rows(fam)
    assert report.links.replaced == {EHR_A, EHR_B}
    assert report.links.refused == {}
    assert report.links.edges_by_source == {
        "hereditary_relative": 1,
        "rm_link": 1,
        "same_composition": 4,
        "same_folder": 4,
        "shared_code": 6,
    }
    assert report.cycle.linked_ehrs == {EHR_A, EHR_B}


async def test_every_source_runs_under_its_own_name(embedder: HashingEmbedder) -> None:
    builder = LinkBuilder(LinkConfig(episode_parent="episodes"))
    assert builder.names == (
        "hereditary_condition_variant",
        "hereditary_family_history",
        "hereditary_relative",
        "item_tag",
        "rm_link",
        "same_composition",
        "same_folder",
        "shared_code",
    )
    # Without an episode parent there are no episode folders.
    assert "same_folder" not in LinkBuilder().names


async def test_no_stored_edge_has_blank_evidence(rules: RuleSet, embedder: HashingEmbedder) -> None:
    fam = family()
    store = new_store(embedder)
    await cycle(fam, store, builder_for(fam), rules, embedder)
    assert store.edge_rows()
    for row in store.edge_rows():
        assert row.edge.evidence
        for key, value in row.edge.evidence.items():
            assert key.strip() and value.strip(), (row.edge.source, key)


# --- Criterion 2: Tier 2 edges live with Tier 2 -------------------------------------------


async def test_edges_with_an_end_in_tier2_are_invisible_without_the_scope(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    await cycle(fam, store, builder_for(fam), rules, embedder)
    reader = store.without_tier2()
    names = names_of(store)
    lower = [rid for ehr in (EHR_A, EHR_B) for rid in store.without_tier2_records(ehr)]
    hidden = {rid for rid, name in names.items() if name in {"A-mother", "B-own"}}

    seen: list[Edge] = []
    for tier in (0, 1):
        seen += [hit.edge for hit in await reader.neighbours(lower, tier, None)]
    assert {(names[e.src_record_id], names[e.dst_record_id], e.edge_type) for e in seen} == {
        ("A-acute", "A-chronic", "shared_code"),
        ("A-chronic", "A-acute", "shared_code"),
        ("A-acute", "A-chronic", "same_folder"),
        ("A-chronic", "A-acute", "same_folder"),
        ("A-chronic", "A-acute", "rm_link"),
    }
    for edge in seen:
        assert not {edge.src_record_id, edge.dst_record_id} & hidden
        assert not set(edge.evidence.values()) & hidden
    with pytest.raises(TierAccessError):
        await reader.neighbours(lower, 2, None)
    # Every row with an end in Tier 2 is a Tier 2 row.
    for row in store.edge_rows():
        if {row.edge.src_record_id, row.edge.dst_record_id} & hidden:
            assert 2 in (row.src_tier, row.dst_tier)


async def test_the_public_edges_do_not_depend_on_the_tier2_records(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    public = {r for r in rows(store) if r[0] == "public"}

    # The same EHR without its Tier 2 entry: A1 loses A-mother, B goes. A1
    # keeps a second entry, because the flattener names an entry in its path
    # only beside a sibling, and A2's LINK points at the named path.
    spare = Spec("A-spare", text="SYNTHETIC spare")
    fam.cdr.update(fam.a1, build(unit_base(), [*a1_specs(mother=False), spare]), later(10))
    fam.cdr.delete(fam.b1, later(11))
    await cycle(fam, store, builder, rules, embedder)

    after = {r for r in rows(store) if r[0] == "public" and "A-spare" not in r[1:3]}
    assert after == public
    assert {r for r in rows(store) if r[0] == "tier2"} == set()


# --- hereditary links: closed by default, changes apply in the next cycle -----------------


async def test_without_relative_links_there_is_no_relative_edge(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    await cycle(fam, store, builder_for(fam, links=()), rules, embedder)
    assert not [r for r in rows(store) if r[3] == "patient_to_relative"]


async def test_a_link_without_disclosure_gives_no_relative_edge(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    links = [fam.link(disclosure_allowed=False)]
    await cycle(fam, store, builder_for(fam, links=links), rules, embedder)
    assert not [r for r in rows(store) if r[3] == "patient_to_relative"]


@pytest.mark.parametrize("change", ["withdrawn", "removed", "malformed"])
async def test_a_closed_link_loses_its_edges_in_the_next_cycle_without_a_cdr_change(
    rules: RuleSet, embedder: HashingEmbedder, change: str
) -> None:
    fam = family()
    store = new_store(embedder)
    await cycle(fam, store, builder_for(fam), rules, embedder)
    assert [r for r in rows(store) if r[3] == "patient_to_relative"]
    links: list[object] = {
        "withdrawn": [fam.link(disclosure_allowed=False)],
        "removed": [],
        "malformed": [{"link_id": "L-1", "proband_ehr_id": str(EHR_A)}],
    }[change]
    window_closed = later(60)  # every composition is outside the change window
    store.set_watermark(window_closed)

    report = await cycle(fam, store, builder_for(fam, links=links), rules, embedder)

    assert report.cycle.changes_read == 0
    assert not [r for r in rows(store) if r[3] == "patient_to_relative"]
    assert report.links.replaced == {EHR_A}
    assert rows(store) == expected_family_rows(fam) - {
        r for r in expected_family_rows(fam) if r[3] == "patient_to_relative"
    }


async def test_a_new_record_of_the_relative_reaches_the_probands_edges(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    b2 = fam.cdr.commit(
        EHR_B, build(unit_base(), [Spec("B-variant", text="SYNTHETIC v")]), later(5)
    )
    overrides = OverrideSet((*fam.overrides.overrides, override(b2, None, {2}, "variant")))

    report = await cycle(fam, store, builder, rules, embedder, overrides=overrides)

    # Only B changed in EHRbase; the proband's edges follow.
    assert report.cycle.touched_ehrs == {EHR_B}
    assert EHR_A in report.links.replaced
    relatives = {(r[1], r[2]) for r in rows(store) if r[3] == "patient_to_relative"}
    assert relatives == {("A-mother", "B-own"), ("A-mother", "B-variant")}
    fresh = new_store(embedder)
    await cycle(fam, fresh, builder, rules, embedder, overrides=overrides)
    assert await store.fingerprint() == await fresh.fingerprint()


# --- the configured values reach the sources ----------------------------------------------


async def test_common_codes_and_ignored_terminologies_reach_the_shared_code_source(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    for config in (
        LinkConfig(episode_parent="episodes", common_codes=(CODE,)),
        LinkConfig.model_validate({"episode_parent": "episodes", "common_codes": [list(CODE)]}),
        LinkConfig(episode_parent="episodes", ignored_terminologies=("local", SNOMED)),
    ):
        store = new_store(embedder)
        await cycle(fam, store, builder_for(fam, config=config), rules, embedder)
        assert not [r for r in rows(store) if r[3] == "shared_code"]
        assert [r for r in rows(store) if r[3] == "same_folder"]


@pytest.mark.parametrize("episode_parent", [None, "other", "episodes/e1"])
async def test_the_episode_parent_decides_the_same_folder_edges(
    rules: RuleSet, embedder: HashingEmbedder, episode_parent: str | None
) -> None:
    fam = family()
    store = new_store(embedder)
    config = LinkConfig(episode_parent=episode_parent)
    await cycle(fam, store, builder_for(fam, config=config), rules, embedder)
    assert not [r for r in rows(store) if r[3] == "same_folder"]
    # The folder paths reached the records whatever the configuration.
    (acute,) = [s for s in store.records_of(EHR_A).values() if s.record.name == "A-acute"]
    assert acute.record.folder_paths == (EPISODE,)


def test_the_configuration_is_data_and_refuses_what_it_does_not_know() -> None:
    config = LinkConfig.model_validate(
        {
            "episode_parent": "episodes",
            "common_codes": [["SNOMED-CT", "38341003"]],
            "ignored_terminologies": ["local", "openehr"],
            "condition_map": [
                {"terminology": "SNOMED-CT", "code": "1", "condition": "MONDO:0011450"}
            ],
            "edge_warning": 50,
        }
    )
    assert config.common_codes == (("SNOMED-CT", "38341003"),)
    with pytest.raises(ValueError, match="extra"):
        LinkConfig.model_validate({"episode_parents": "episodes"})
    with pytest.raises(ValueError):
        LinkConfig.model_validate({"common_codes": "SNOMED-CT"})
    with pytest.raises(ValueError, match="episode_parent"):
        LinkBuilder(LinkConfig(episode_parent="/episodes"))
    with pytest.raises(ValueError, match="MONDO"):
        LinkBuilder(
            LinkConfig(
                condition_map=({"terminology": "SNOMED-CT", "code": "1", "condition": "x"},)  # type: ignore[arg-type]
            )
        )


async def test_the_condition_map_reaches_the_variant_source(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    variant = next(v for v in load_catalogue() if v.variation_id == 17660)
    (row, *_) = [c for c in load_conditions() if c.variation_id == variant.variation_id]
    problem = _record(1, "openEHR-EHR-EVALUATION.problem_diagnosis.v1", code=CODE)
    result = _record(
        2,
        "openEHR-EHR-OBSERVATION.laboratory_test_result.v1",
        contained=("openEHR-EHR-CLUSTER.genomic_variant_result.v1",),
        text_items=(("Variant", variant.name),),
    )
    store = new_store(embedder)
    for record, tiers in ((problem, {0}), (result, {2})):
        await store.upsert(record, _asg(record, tiers), "SYNTHETIC", [1.0] * embedder.dim)
    mapped = LinkConfig(
        condition_map=({"terminology": CODE[0], "code": CODE[1], "condition": row.disease_curie},)  # type: ignore[arg-type]
    )

    report = await LinkBuilder(mapped).update(store, {EHR_A})
    assert report.edges_by_source.get("hereditary_condition_variant", 0) >= 1
    assert {r.edge.edge_type for r in store.edge_rows()} >= {"condition_to_variant"}
    for edge_row in store.edge_rows():
        if edge_row.edge.edge_type == "condition_to_variant":
            assert (edge_row.src_tier, edge_row.dst_tier) == (0, 2)
            assert edge_row.edge.evidence["match"] == "condition_map"

    without = new_store(embedder)
    for record, tiers in ((problem, {0}), (result, {2})):
        await without.upsert(record, _asg(record, tiers), "SYNTHETIC", [1.0] * embedder.dim)
    await LinkBuilder().update(without, {EHR_A})
    assert not [r for r in without.edge_rows() if r.edge.edge_type == "condition_to_variant"]


def _record(
    n: int,
    archetype: str,
    *,
    code: tuple[str, str] | None = None,
    contained: tuple[str, ...] = (),
    text_items: tuple[tuple[str, str], ...] = (),
) -> CanonicalRecord:
    codes = () if code is None else (coded(code[1], code[0]),)
    record = make_record(n, ehr_id=EHR_A, archetype=archetype, codes=codes)
    return record.model_copy(update={"contained_archetypes": contained, "text_items": text_items})


def _asg(record: CanonicalRecord, tiers: set[Tier]) -> TierAssignment:
    return make_assignment(record, tiers)


async def test_folder_paths_come_from_the_directory_once_per_ehr(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    await cycle(fam, store, builder_for(fam), rules, embedder)
    assert sorted(fam.directories.reads, key=str) == [EHR_A, EHR_B]
    paths = {s.record.name: s.record.folder_paths for s in store.records_of(EHR_A).values()}
    assert paths == {
        "A-acute": (EPISODE,),
        "A-mother": (EPISODE,),
        "A-chronic": (EPISODE,),
        "A-note": (),
    }
    # B has no directory: no folder paths, no error.
    assert all(not s.record.folder_paths for s in store.records_of(EHR_B).values())


async def test_a_directory_that_cannot_be_read_fails_the_composition_closed(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    fam.directories.failing.add(EHR_A)
    store = new_store(embedder)
    report = await cycle(fam, store, builder_for(fam), rules, embedder)
    assert {p.reason for p in report.cycle.failed} == {"ServerError"}
    assert store.records_of(EHR_A) == {}
    assert {r[7] for r in rows(store)} == {"B"}
    assert report.cycle.watermark_after is not None
    assert report.cycle.watermark_after <= T0


async def test_item_tags_give_item_tag_edges_only_when_tags_are_served(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    tag = ItemTag(key="SYNTHETIC-review", value="batch-1")
    tags = FakeTags({object_id(fam.a2): (tag,), object_id(fam.a3): (tag,)})
    store = new_store(embedder)
    await cycle(fam, store, builder_for(fam, tags=tags), rules, embedder)
    evidence = (("tag_key", "SYNTHETIC-review"), ("tag_value", "batch-1"))
    assert {r for r in rows(store) if r[3] == "item_tag"} == {
        ("public", "A-chronic", "A-note", "item_tag", evidence, 1, 0, "A"),
        ("public", "A-note", "A-chronic", "item_tag", evidence, 0, 1, "A"),
    }
    for off in (FakeTags(tags.tags, item_tags_enabled=False), FakeTags(tags.tags, served=False)):
        store = new_store(embedder)
        await cycle(fam, store, builder_for(fam, tags=off), rules, embedder)
        assert not [r for r in rows(store) if r[3] == "item_tag"]


# --- checks on what the sources propose ---------------------------------------------------


async def test_blank_evidence_is_refused_reported_and_never_stored(
    rules: RuleSet, embedder: HashingEmbedder, caplog: pytest.LogCaptureFixture
) -> None:
    # The flattener keeps a code that is only white space, and SharedCodeSource
    # copies it into the evidence: the builder must refuse such an edge.
    fam = family()
    blank = (SNOMED, " ")
    fam.cdr.update(
        fam.a1,
        build(
            unit_base(), [Spec("A-acute", code=blank), Spec("A-mother", code=blank, relative=True)]
        ),
        later(10),
    )
    store = new_store(embedder)
    with caplog.at_level(logging.WARNING, logger="ehr_strata.links"):
        report = await cycle(fam, store, builder_for(fam), rules, embedder)

    assert report.links.refused == {("shared_code", "blank_evidence"): 2}
    assert "shared_code: 2 edges refused (blank_evidence)" in caplog.text
    for row in store.edge_rows():
        assert all(k.strip() and v.strip() for k, v in row.edge.evidence.items())


class _Misbehaving:
    """A test-only source that proposes the edges it is told to, by entry name.

    ``claimed`` is the name it puts in each edge (its own by default). An
    end in no tier cannot be given: every stored record is in a tier, so the
    builder's check that an end is given is also the check that it is
    assigned.
    """

    def __init__(self, name: str, edges: Sequence[tuple[str, str, str, dict[str, str]]]) -> None:
        self.name = name
        self.claimed = name
        self._edges = edges

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> list[Edge]:
        by_name = {r.name: r.record_id for r in records}
        return [
            Edge(
                src_record_id=by_name.get(src, src),
                dst_record_id=by_name.get(dst, dst),
                edge_type=kind,  # type: ignore[arg-type]
                source=self.claimed,
                evidence=evidence,
                weight=1.0,
            )
            for src, dst, kind, evidence in self._edges
        ]


# A source that breaks the contract of ADR-0020 ("What every edge satisfies")
# is a bug: the builder raises, the cycle stops before its watermark, and the
# next cycle tries again. Blank evidence is the exception, refused and
# counted, because shared_code proposes it for a white-space code the
# flattener keeps (a known gap of the data, not a broken source).
BROKEN = [
    ("wrong_source", ("A-acute", "A-note", "rm_link", {"k": "v"}), "SYNTHETIC-other"),
    ("self_edge", ("A-acute", "A-acute", "shared_code", {"k": "v"}), None),
    ("end_not_given", ("A-acute", "nowhere", "shared_code", {"k": "v"}), None),
    # Only the relative source is given records of several EHRs (every Tier 2
    # record); elsewhere another EHR's record is an end not given.
    ("crosses_ehrs", ("A-mother", "B-own", "shared_code", {"k": "v"}), "relative"),
    (
        "hereditary_outside_tier2",
        ("A-acute", "A-note", "condition_to_family_history", {"k": "v"}),
        None,
    ),
    ("duplicate", ("A-acute", "A-note", "rm_link", {"k": "v"}), "twice"),
]


@pytest.mark.parametrize(("reason", "edge", "twist"), BROKEN, ids=[b[0] for b in BROKEN])
async def test_a_source_that_breaks_the_contract_fails_the_cycle_before_its_watermark(
    rules: RuleSet,
    embedder: HashingEmbedder,
    reason: str,
    edge: tuple[str, str, str, dict[str, str]],
    twist: str | None,
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    before = rows(store)
    watermark = (await store.meta()).ingestion_watermark
    fam.cdr.update(fam.a3, build(unit_base(), [Spec("A-note", code=OTHER_CODE)]), later(10))

    bad = _Misbehaving("SYNTHETIC-bad", [edge, edge] if twist == "twice" else [edge])
    if twist == "SYNTHETIC-other":
        bad.claimed = twist
    if twist == "relative":
        builder._relative = bad  # type: ignore[assignment]  # a test-only source
    else:
        builder._sources = (*builder._sources, bad)  # a test-only source
    with pytest.raises(LinkSourceError, match=reason) as raised:
        await cycle(fam, store, builder, rules, embedder)

    assert "SYNTHETIC-bad" in str(raised.value)
    assert (await store.meta()).ingestion_watermark == watermark
    assert rows(store) <= before  # nothing new written; A-note's old rows may go


async def test_a_hereditary_edge_whose_tier2_end_is_also_in_another_tier_is_refused(
    embedder: HashingEmbedder,
) -> None:
    # The tier engine keeps a Tier 2 record in Tier 2 only (ADR-0020); a
    # record stored in Tier 2 and another tier must still never give a
    # hereditary row outside tier2.edges. Hand-built: the worker cannot write it.
    store = new_store(embedder)
    both = _record(1, OBSERVATION, code=("local", "c1"))
    plain = _record(2, OBSERVATION, code=("local", "c1"))
    await store.upsert(both, make_assignment(both, {1, 2}), "SYNTHETIC one", [1.0] * embedder.dim)
    await store.upsert(plain, make_assignment(plain, {0}), "SYNTHETIC two", [1.0] * embedder.dim)
    builder = LinkBuilder(LinkConfig())
    bad = _Misbehaving(
        "SYNTHETIC-hereditary",
        [(both.name, plain.name, "condition_to_family_history", {"k": "v"})],
    )
    builder._sources = (bad,)  # a test-only source
    report = await builder.update(store, {EHR_A})
    assert report.refused == {("SYNTHETIC-hereditary", "tier2_end_in_other_tier"): 1}
    assert store.edge_rows() == []


# --- the bound on group size (#86, review of PR #107) ------------------------------------


def grow_c(fam: Family, count: int, *, start: int = 0) -> tuple[list[str], list[Override]]:
    """Commit ``count`` one-entry compositions of EHR C that share a code and a folder.

    Every second one is put in Tier 1, so the shared code and the folder link
    across tiers. Returns their version UIDs and the overrides.
    """
    uids: list[str] = []
    placed: list[Override] = []
    for i in range(start, start + count):
        uid = fam.cdr.commit(EHR_C, build(unit_base(), [Spec(f"C-{i}", code=CODE)]), later(20 + i))
        uids.append(uid)
        if i % 2:
            placed.append(override(uid, None, {1}, f"C-{i}"))
    return uids, placed


def file_c(fam: Family, uids: Sequence[str]) -> None:
    fam.directories.bodies[EHR_C] = folder(
        "root",
        folders=[folder("episodes", folders=[folder("e1", items=[object_id(u) for u in uids])])],
    )


def bounded(fam: Family, bound: int) -> LinkBuilder:
    return builder_for(fam, config=LinkConfig(episode_parent="episodes", max_group_size=bound))


def c_sources(store: RecordingStore) -> Counter[str]:
    return Counter(r[3] for r in rows(store) if r[7] == "C")


async def test_a_group_over_the_bound_gives_no_edge_and_is_reported_by_count_only(
    rules: RuleSet, embedder: HashingEmbedder, caplog: pytest.LogCaptureFixture
) -> None:
    fam = family()
    uids, placed = grow_c(fam, 4)
    file_c(fam, uids)
    overrides = OverrideSet((*fam.overrides.overrides, *placed))
    store = new_store(embedder)
    with caplog.at_level(logging.WARNING, logger="ehr_strata.links"):
        report = await cycle(fam, store, bounded(fam, 3), rules, embedder, overrides)

    assert c_sources(store) == Counter()
    assert report.links.limited == {"same_folder": 1, "shared_code": 1}
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "ehr_strata.links")
    assert "shared_code: groups over the bound of 3 members held back: 1" in text
    for secret in (str(EHR_C), "38341003", EPISODE, "e1", *names_of(store)):
        assert secret not in text
    # A's and B's groups are within the bound: their edges are the same.
    assert {r for r in rows(store) if r[7] != "C"} == expected_family_rows(fam)


async def test_a_group_at_the_bound_is_linked(rules: RuleSet, embedder: HashingEmbedder) -> None:
    fam = family()
    uids, placed = grow_c(fam, 3)
    file_c(fam, uids)
    overrides = OverrideSet((*fam.overrides.overrides, *placed))
    store = new_store(embedder)
    report = await cycle(fam, store, bounded(fam, 3), rules, embedder, overrides)
    # One Tier 1 member and two Tier 0 members: 4 shared_code edges across
    # tiers, 6 same_folder edges between the three compositions.
    assert c_sources(store) == Counter({"same_folder": 6, "shared_code": 4})
    assert report.links.limited == {}


async def test_a_group_that_grows_past_the_bound_and_back_equals_a_rebuild_each_time(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    uids, placed = grow_c(fam, 3)
    file_c(fam, uids)
    builder = bounded(fam, 3)
    store = new_store(embedder)

    async def step(overrides: OverrideSet) -> Counter[str]:
        await cycle(fam, store, builder, rules, embedder, overrides)
        fresh = new_store(embedder)
        await cycle(fam, fresh, builder, rules, embedder, overrides)
        assert await store.fingerprint() == await fresh.fingerprint()
        return c_sources(store)

    overrides = OverrideSet((*fam.overrides.overrides, *placed))
    assert await step(overrides) == Counter({"same_folder": 6, "shared_code": 4})
    more, extra = grow_c(fam, 1, start=3)
    file_c(fam, [*uids, *more])
    overrides = OverrideSet((*overrides.overrides, *extra))
    # The fourth member comes with its own composition: the group is over.
    assert await step(overrides) == Counter()
    fam.cdr.delete(uids[0], later(40))
    assert await step(overrides) == Counter({"same_folder": 6, "shared_code": 4})


async def test_a_crash_after_a_deletion_that_brings_a_group_under_the_bound_is_repaired(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    # A deletion can give edges: the group shrinks under the bound. A deleted
    # composition is in no later change window. The worker removes it after
    # the hook even when the hook raises (a deletion never waits for the
    # edges), and the builder recomputes the EHRs of its failed update in the
    # next one, so the edges are repaired (EdgeHook, LinkBuilder.update).
    fam = family()
    uids, placed = grow_c(fam, 4)
    file_c(fam, uids)
    overrides = OverrideSet((*fam.overrides.overrides, *placed))
    builder = bounded(fam, 3)
    store = new_store(embedder)
    await cycle(fam, store, builder, rules, embedder, overrides)
    assert c_sources(store) == Counter()

    fam.cdr.delete(uids[0], later(40))
    store.fail_edges_after = 1
    with pytest.raises(RuntimeError, match="simulated crash"):
        await cycle(fam, store, builder, rules, embedder, overrides)
    assert "C-0" not in {s.record.name for s in store.records_of(EHR_C).values()}

    report = await cycle(fam, store, builder, rules, embedder, overrides)
    assert EHR_C in report.links.replaced
    assert "C-0" not in {s.record.name for s in store.records_of(EHR_C).values()}
    assert c_sources(store) == Counter({"same_folder": 6, "shared_code": 4})
    fresh = new_store(embedder)
    await cycle(fam, fresh, builder, rules, embedder, overrides)
    assert await store.fingerprint() == await fresh.fingerprint()


async def test_the_bound_reaches_the_item_tag_source(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    uids, placed = grow_c(fam, 4)
    tag = ItemTag(key="SYNTHETIC-review", value="batch-1")
    tags = FakeTags({object_id(u): (tag,) for u in uids})
    overrides = OverrideSet((*fam.overrides.overrides, *placed))
    config = LinkConfig(episode_parent="episodes", max_group_size=3)
    store = new_store(embedder)
    report = await cycle(
        fam, store, builder_for(fam, config=config, tags=tags), rules, embedder, overrides
    )
    assert c_sources(store) == Counter()
    assert report.links.limited == {"item_tag": 1, "shared_code": 1}

    within = LinkConfig(episode_parent="episodes", max_group_size=4)
    store = new_store(embedder)
    await cycle(fam, store, builder_for(fam, config=within, tags=tags), rules, embedder, overrides)
    assert c_sources(store)["item_tag"] == 12


async def test_a_deletion_alone_hands_its_ehr_to_the_builder(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    # The deleted composition is in no change window, and no other
    # composition of its EHR is in this one: only the deletion hands EHR C
    # over, and the group it shrinks under the bound gets its edges.
    fam = family()
    uids, placed = grow_c(fam, 4)
    file_c(fam, uids)
    overrides = OverrideSet((*fam.overrides.overrides, *placed))
    builder = bounded(fam, 3)
    store = new_store(embedder)
    await cycle(fam, store, builder, rules, embedder, overrides)
    fam.cdr.commit(EHR_A, build(unit_base(), [Spec("A-later", code=OTHER_CODE)]), later(120))
    await cycle(fam, store, builder, rules, embedder, overrides)
    assert c_sources(store) == Counter()

    fam.cdr.delete(uids[0], later(240))
    report = await cycle(fam, store, builder, rules, embedder, overrides)
    assert report.cycle.window_start is not None
    assert report.cycle.window_start > later(23)
    assert EHR_C in report.links.replaced
    assert c_sources(store) == Counter({"same_folder": 6, "shared_code": 4})


async def test_a_failed_edge_write_after_a_deletion_alone_is_repaired_by_the_next_cycle(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    # As above, but the edge write fails. The worker still removes the
    # deleted composition, so no later window hands EHR C over; the builder
    # keeps the EHRs of its failed update and recomputes them next time.
    fam = family()
    uids, placed = grow_c(fam, 4)
    file_c(fam, uids)
    overrides = OverrideSet((*fam.overrides.overrides, *placed))
    builder = bounded(fam, 3)
    store = new_store(embedder)
    await cycle(fam, store, builder, rules, embedder, overrides)
    fam.cdr.commit(EHR_A, build(unit_base(), [Spec("A-later", code=OTHER_CODE)]), later(120))
    await cycle(fam, store, builder, rules, embedder, overrides)
    watermark = (await store.meta()).ingestion_watermark

    fam.cdr.delete(uids[0], later(240))
    store.fail_edges_after = 1
    with pytest.raises(RuntimeError, match="simulated crash"):
        await cycle(fam, store, builder, rules, embedder, overrides)
    assert "C-0" not in {s.record.name for s in store.records_of(EHR_C).values()}
    assert (await store.meta()).ingestion_watermark == watermark
    assert c_sources(store) == Counter()

    report = await cycle(fam, store, builder, rules, embedder, overrides)
    assert EHR_C in report.links.replaced
    assert c_sources(store) == Counter({"same_folder": 6, "shared_code": 4})
    fresh = new_store(embedder)
    await cycle(fam, fresh, builder_for(fam, config=builder.config), rules, embedder, overrides)
    assert await store.fingerprint() == await fresh.fingerprint()


def test_the_bound_is_configured_as_a_positive_int_and_defaults_to_64() -> None:
    assert LinkConfig().max_group_size == DEFAULT_MAX_GROUP_SIZE == 64
    assert LinkConfig.model_validate({"max_group_size": 3}).max_group_size == 3
    for bad in (0, -1, True, 1.5, "64", None):
        with pytest.raises(ValueError, match="max_group_size"):
            LinkConfig.model_validate({"max_group_size": bad})


async def test_an_ehr_with_more_rows_than_the_warning_threshold_is_logged(
    rules: RuleSet, embedder: HashingEmbedder, caplog: pytest.LogCaptureFixture
) -> None:
    fam = family()
    store = new_store(embedder)
    config = LinkConfig(episode_parent="episodes", edge_warning=13)
    with caplog.at_level(logging.WARNING, logger="ehr_strata.links"):
        await cycle(fam, store, builder_for(fam, config=config), rules, embedder)
    warned = [r.getMessage() for r in caplog.records if "warning threshold" in r.getMessage()]
    # A has 14 rows, B has 2: only A is over 13.
    assert warned == ["an EHR has 14 edge rows, more than the warning threshold of 13 (issue #86)"]
    caplog.clear()
    quiet = LinkConfig(episode_parent="episodes", edge_warning=14)
    with caplog.at_level(logging.WARNING, logger="ehr_strata.links"):
        await cycle(fam, new_store(embedder), builder_for(fam, config=quiet), rules, embedder)
    assert not [r for r in caplog.records if "warning threshold" in r.getMessage()]


# --- what a cycle writes ------------------------------------------------------------------


async def test_an_idle_cycle_checks_the_window_and_writes_no_edge(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    store.writes = 0
    store.edge_calls.clear()
    fingerprint = await store.fingerprint()

    report = await cycle(fam, store, builder, rules, embedder)

    assert report.links.checked == {EHR_A, EHR_B}  # the overlap is read again
    assert report.links.replaced == frozenset()
    assert store.edge_calls == []
    assert store.writes == 0
    assert await store.fingerprint() == fingerprint


async def test_an_update_of_one_composition_recomputes_the_edges_to_the_others(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    # A-note now carries the code: it is linked to A-chronic (Tier 1) and
    # A-mother (Tier 2), not to A-acute (same tiers).
    fam.cdr.update(fam.a3, build(unit_base(), [Spec("A-note", code=CODE)]), later(10))
    await cycle(fam, store, builder, rules, embedder)
    shared = {(r[1], r[2]) for r in rows(store) if r[3] == "shared_code"}
    assert {("A-note", "A-chronic"), ("A-chronic", "A-note")} <= shared
    assert {("A-note", "A-mother"), ("A-mother", "A-note")} <= shared
    assert ("A-note", "A-acute") not in shared
    assert (
        await store.fingerprint()
        == await (await rebuilt(fam, builder, rules, embedder)).fingerprint()
    )


async def test_a_deleted_composition_takes_its_edges_along(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    fam.cdr.delete(fam.a2, later(10))
    await cycle(fam, store, builder, rules, embedder)
    assert not [r for r in rows(store) if "A-chronic" in (r[1], r[2])]
    assert (
        await store.fingerprint()
        == await (await rebuilt(fam, builder, rules, embedder)).fingerprint()
    )


async def test_a_withdrawn_composition_has_no_edge_while_the_watermark_is_held(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    # A new version of A1 cannot be fetched: A1 is withdrawn, the watermark held.
    a1_v2 = fam.cdr.update(fam.a1, build(unit_base(), a1_specs()), later(10))
    fam.cdr.failing.add(a1_v2)
    fam.cdr.commit(EHR_C, build(unit_base(), [Spec("C-later", code=CODE)]), later(11))

    for _ in range(2):
        report = await cycle(fam, store, builder, rules, embedder)
        assert [p.composition_uid for p in report.cycle.failed] == [a1_v2]
        assert report.cycle.watermark_after == later(10)
        present = set(names_of(store).values())
        assert not {"A-acute", "A-mother"} & present
        for row in rows(store):
            assert not {"A-acute", "A-mother"} & {row[1], row[2]}

    fam.cdr.failing.clear()
    await cycle(fam, store, builder, rules, embedder)
    assert (
        await store.fingerprint()
        == await (await rebuilt(fam, builder, rules, embedder)).fingerprint()
    )


async def test_a_rebuild_gives_the_fingerprint_of_incremental_ingestion_with_edges(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    fam.cdr.update(fam.a3, build(unit_base(), [Spec("A-note", code=CODE)]), later(10))
    await cycle(fam, store, builder, rules, embedder)
    c1 = fam.cdr.commit(EHR_C, build(unit_base(), [Spec("C-1", code=CODE)]), later(11))
    fam.cdr.update(fam.a1, build(unit_base(), a1_specs(mother=False)), later(12))
    await cycle(fam, store, builder, rules, embedder)
    fam.cdr.delete(c1, later(13))
    fam.cdr.update(fam.a1, build(unit_base(), a1_specs()), later(14))
    await cycle(fam, store, builder, rules, embedder)

    fresh = await rebuilt(fam, builder, rules, embedder)
    assert store.edge_rows()
    assert await store.fingerprint() == await fresh.fingerprint()
    assert rows(store) == rows(fresh)


async def test_rebuild_recomputes_every_ehr_and_writes_only_what_differs(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    await cycle(fam, store, builder_for(fam), rules, embedder)
    store.edge_calls.clear()

    report = await builder_for(fam).rebuild(store)
    assert report.checked == {EHR_A, EHR_B}
    assert store.edge_calls == []
    # A configuration change reaches every EHR through rebuild.
    stop = LinkConfig(episode_parent="episodes", common_codes=(CODE,))
    report = await builder_for(fam, config=stop).rebuild(store)
    assert report.replaced == {EHR_A}
    assert not [r for r in rows(store) if r[3] == "shared_code"]


# --- crashes ------------------------------------------------------------------------------


def moved_update(fam: Family) -> dict[str, Any]:
    """A new version of A1 that moves A-acute into Tier 2 and changes A-mother's code."""
    return build(
        unit_base(),
        [
            Spec("A-acute", code=CODE, relative=True, text="SYNTHETIC acute"),
            Spec("A-mother", code=OTHER_CODE, relative=True, text="SYNTHETIC mother"),
        ],
    )


# The update writes A1's two records (one narrowing upsert, A-acute into
# Tier 2) and then the edges of A (one replace_edges call; B is unchanged).
RECORD_WRITES = 2
EDGE_WRITES = 1


def _allowed_public(store: RecordingStore, moved: set[str]) -> None:
    """No row of public.edges has an end that the new version puts in Tier 2."""
    names = names_of(store)
    for row in store.edge_rows():
        if 2 not in (row.src_tier, row.dst_tier):
            ends = {names[row.edge.src_record_id], names[row.edge.dst_record_id]}
            assert not ends & moved, ends


@pytest.mark.parametrize(
    "where", [("upsert", n) for n in range(1, RECORD_WRITES + 1)] + [("edges", 1)]
)
async def test_a_crash_at_any_write_exposes_no_edge_beyond_its_tiers_and_is_repaired(
    rules: RuleSet, embedder: HashingEmbedder, where: tuple[str, int]
) -> None:
    fam = family()
    store, probe = new_store(embedder), new_store(embedder)
    builder = builder_for(fam)
    await cycle(fam, store, builder, rules, embedder)
    await cycle(fam, probe, builder, rules, embedder)
    fam.cdr.update(fam.a1, moved_update(fam), later(10))
    await cycle(fam, probe, builder, rules, embedder)
    (acute,) = [s for s in probe.records_of(EHR_A).values() if s.record.name == "A-acute"]
    assert acute.tiers == {2}

    before = rows(store)
    kind, position = where
    if kind == "upsert":
        store.fail_upsert_after = position
    else:
        store.fail_edges_after = position
    with pytest.raises(RuntimeError, match="simulated crash"):
        await cycle(fam, store, builder, rules, embedder)
    # The watermark is written after the edges: the window is read again.
    assert (await store.meta()).ingestion_watermark == later(3)
    if rows(store) != before or kind == "edges":
        _allowed_public(store, {"A-acute"})

    report = await cycle(fam, store, builder, rules, embedder)
    assert EHR_A in report.links.replaced
    assert await store.fingerprint() == await probe.fingerprint()
    assert (
        await store.fingerprint()
        == await (await rebuilt(fam, builder, rules, embedder)).fingerprint()
    )


async def test_a_crash_after_the_record_writes_leaves_rows_the_next_cycle_completes(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    # A record that newly joins a tier has no edge rows in it until the edges
    # are written: a crash there leaves edges that are stale, not wider. The
    # rows of the new tier come with the next cycle, which the comparison by
    # tier pair (not only by edge) finds.
    fam = family()
    store, probe = new_store(embedder), new_store(embedder)
    builder = builder_for(fam)
    widened = OverrideSet((*fam.overrides.overrides, override(fam.a3, None, {0, 1}, "note")))
    for target in (store, probe):
        await cycle(fam, target, builder, rules, embedder)
    fam.cdr.update(fam.a3, build(unit_base(), [Spec("A-note", code=CODE)]), later(10))
    await cycle(fam, probe, builder, rules, embedder, overrides=widened)

    store.fail_edges_after = 1
    with pytest.raises(RuntimeError, match="simulated crash"):
        await cycle(fam, store, builder, rules, embedder, overrides=widened)
    await cycle(fam, store, builder, rules, embedder, overrides=widened)

    assert await store.fingerprint() == await probe.fingerprint()
    note_rows = {(r[5], r[6]) for r in rows(store) if r[1] == "A-note"}
    assert {(0, 1), (1, 1)} <= note_rows or {(0, 2), (1, 2)} <= note_rows


async def test_the_edges_are_written_before_the_watermark(
    rules: RuleSet, embedder: HashingEmbedder
) -> None:
    fam = family()
    store = new_store(embedder)
    order: list[str] = []
    builder = builder_for(fam)
    original_update = builder.update

    async def watched(target: Any, ehrs: Any, *rest: Any) -> Any:
        order.append(f"edges:{(await store.meta()).ingestion_watermark}")
        return await original_update(target, ehrs, *rest)

    builder.update = watched  # type: ignore[method-assign]
    report = await cycle(fam, store, builder, rules, embedder)
    assert order == ["edges:None"]
    assert report.cycle.watermark_after == later(3)


# --- logging ------------------------------------------------------------------------------


def test_quiet_http_logging_raises_the_http_loggers_and_never_lowers_them() -> None:
    saved = {name: logging.getLogger(name).level for name in ("httpx2", "httpcore2")}
    try:
        logging.getLogger("httpx2").setLevel(logging.DEBUG)
        logging.getLogger("httpcore2").setLevel(logging.ERROR)
        quiet_http_logging()
        assert logging.getLogger("httpx2").getEffectiveLevel() == logging.WARNING
        assert logging.getLogger("httpcore2.http11").getEffectiveLevel() == logging.ERROR
        logging.getLogger("httpcore2").setLevel(logging.NOTSET)
        logging.getLogger().setLevel(logging.DEBUG)
        quiet_http_logging()
        assert logging.getLogger("httpcore2.connection").getEffectiveLevel() == logging.INFO
        assert HTTP_LOGGERS == {"httpx2": logging.WARNING, "httpcore2": logging.INFO}
    finally:
        for name, level in saved.items():
            logging.getLogger(name).setLevel(level)
        logging.getLogger().setLevel(logging.WARNING)


async def test_nothing_from_the_content_or_an_ehr_id_is_logged(
    rules: RuleSet, embedder: HashingEmbedder, caplog: pytest.LogCaptureFixture
) -> None:
    fam = family()
    store = new_store(embedder)
    with caplog.at_level(logging.DEBUG, logger="ehr_strata.links"):
        await cycle(fam, store, builder_for(fam), rules, embedder)
    text = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("ehr_strata.links")
    )
    assert "edges:" in text
    for secret in (str(EHR_A), str(EHR_B), "38341003", "SYNTHETIC", "L-1", *names_of(store)):
        assert secret not in text


def test_stored_edge_rows_name_their_tiers() -> None:
    edge = Edge(
        src_record_id="a",
        dst_record_id="b",
        edge_type="shared_code",
        source="shared_code",
        evidence={"code": "x"},
        weight=1.0,
    )
    row = StoredEdge(EHR_A, edge, 0, 1)
    assert (row.ehr_id, row.src_tier, row.dst_tier) == (EHR_A, 0, 1)
