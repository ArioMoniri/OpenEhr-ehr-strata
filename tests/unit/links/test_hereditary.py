"""Unit tests for the hereditary link sources (issue 30, ADR-0012, ADR-0020).

Criterion 1: a problem whose code matches a family history problem yields
``condition_to_family_history``.

Criterion 2: a problem whose condition is associated with a variant's gene in
the catalogue yields ``condition_to_variant``, with the catalogue row as
evidence.

Criterion 3: ``patient_to_relative`` edges are produced only when the
relative link's disclosure flag allows.

Criterion 4: no edge states or implies causation; evidence records only the
association source.

Every source also passes ``LinkSourceSuite``. All records are synthetic. The
condition identifiers (MONDO), gene identifiers (HGNC) and variant names are
read from the committed catalogue files, never written here; relationship
codes are placeholders in a ``local`` terminology.
"""

from __future__ import annotations

import ast
import inspect
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.canonical import flatten
from ehr_strata.contracts import (
    HEREDITARY_EDGE_TYPES,
    CanonicalRecord,
    Coded,
    Edge,
    EntryRef,
    LinkSource,
    RelativeLink,
    Tier,
)
from ehr_strata.data.variants import Variant, VariantCondition, load_catalogue, load_conditions
from ehr_strata.links import hereditary
from ehr_strata.links.hereditary import (
    ConditionVariantLinkSource,
    FamilyHistoryLinkSource,
    RelativeLinkSource,
)
from ehr_strata.tiers import assign, load_rules
from support.index_examples import (
    AS_OF,
    EHR_A,
    EHR_B,
    make_assignment,
    make_record,
    versioned_object_id,
)
from support.link_source_suite import LinkExample, LinkSourceSuite

EHR_C = UUID("33333333-3333-4333-8333-333333333333")

PROBLEM = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
FAMILY_HISTORY = "openEHR-EHR-EVALUATION.family_history.v2"
LAB_RESULT = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
VARIANT_CLUSTERS = (
    "openEHR-EHR-CLUSTER.genomic_variant_result.v1",
    "openEHR-EHR-CLUSTER.laboratory_test_analyte.v1",
)
# Element paths from docs/templates/TEMPLATE_SPEC.md.
PROBLEM_NAME_PATH = "/data[at0001]/items[at0002]"
FAMILY_PROBLEM_PATH = "/data[at0001]/items[at0028]/items[at0029]"
HGVS_PATH = "/data[at0001]/events[at0002]/data[at0003]/items[at0097]/items[at0014]/items[at0101]"
RELATIONSHIP_PATH = "/subject/relationship"

MOTHER = ("local", "SYNTHETIC-RELATIONSHIP-1")
FATHER = ("local", "SYNTHETIC-RELATIONSHIP-2")
SIBLING = ("local", "SYNTHETIC-RELATIONSHIP-3")


# --- catalogue values (read, never written by hand) -----------------------------

CATALOGUE: tuple[Variant, ...] = load_catalogue()
CONDITIONS: tuple[VariantCondition, ...] = load_conditions()


def _variant(gene: str) -> Variant:
    """Return the first catalogue row of ``gene`` that has a GenCC condition."""
    with_conditions = {c.variation_id for c in CONDITIONS}
    return next(v for v in CATALOGUE if v.gene_symbol == gene and v.variation_id in with_conditions)


def _conditions_of(variant: Variant) -> list[VariantCondition]:
    return [c for c in CONDITIONS if c.variation_id == variant.variation_id]


BRCA1 = _variant("BRCA1")
BRCA2 = _variant("BRCA2")
BRCA1_CONDITION = _conditions_of(BRCA1)[0].disease_curie
BRCA2_ONLY_CONDITION = next(
    c.disease_curie
    for c in _conditions_of(BRCA2)
    if c.disease_curie not in {d.disease_curie for d in _conditions_of(BRCA1)}
)
PHARMACOGENOMIC = next(v for v in CATALOGUE if v.selection_rule == "pharmacogenomic")


# --- synthetic records ------------------------------------------------------------


def code(terminology: str, value: str, path: str = PROBLEM_NAME_PATH) -> Coded:
    return Coded(terminology=terminology, code=value, display=None, path=path)


def mondo(curie: str, path: str = PROBLEM_NAME_PATH) -> Coded:
    return code("MONDO", curie, path)


VARIANT_ELEMENT = "Variant"
"""Name of ELEMENT at0101 of CLUSTER.genomic_variant_result.v1 (CKM mirror 1801d13)."""


def hgvs(variant: Variant) -> tuple[str, str]:
    """The text item the flattener gives for the variant's DV_PARSABLE (ADR-0021)."""
    return (VARIANT_ELEMENT, variant.name)


def record(
    n: int,
    *,
    archetype: str,
    ehr_id: UUID = EHR_A,
    codes: Sequence[Coded] = (),
    relationship: tuple[str, str] | None = None,
    contained: Sequence[str] = (),
    rm_type: str = "EVALUATION",
    version: int = 1,
    texts: Sequence[tuple[str, str]] = (),
) -> CanonicalRecord:
    base = make_record(
        n, ehr_id=ehr_id, archetype=archetype, entry_path=f"/content[{archetype}]", version=version
    )
    data: dict[str, Any] = base.model_dump()
    data.update(
        codes=[c.model_dump() for c in codes],
        text_items=[list(t) for t in texts],
        rm_type=rm_type,
        contained_archetypes=list(contained),
        subject_is_relative=relationship is not None,
        relationship=None
        if relationship is None
        else code(relationship[0], relationship[1], RELATIONSHIP_PATH).model_dump(),
    )
    return CanonicalRecord.model_validate(data)


def problem(n: int, *codes: Coded, ehr_id: UUID = EHR_A) -> CanonicalRecord:
    return record(n, archetype=PROBLEM, ehr_id=ehr_id, codes=codes)


def family_history(
    n: int,
    *codes: Coded,
    ehr_id: UUID = EHR_A,
    relationship: tuple[str, str] = MOTHER,
) -> CanonicalRecord:
    return record(
        n, archetype=FAMILY_HISTORY, ehr_id=ehr_id, codes=codes, relationship=relationship
    )


def variant_result(
    n: int,
    *variants: Variant,
    ehr_id: UUID = EHR_A,
    relationship: tuple[str, str] | None = None,
) -> CanonicalRecord:
    return record(
        n,
        archetype=LAB_RESULT,
        ehr_id=ehr_id,
        texts=[hgvs(v) for v in variants],
        contained=VARIANT_CLUSTERS,
        rm_type="OBSERVATION",
        relationship=relationship,
    )


def example(*pairs: tuple[CanonicalRecord, Iterable[Tier]]) -> LinkExample:
    return LinkExample(
        records=tuple(r for r, _ in pairs),
        assignments={r.record_id: make_assignment(r, tiers) for r, tiers in pairs},
    )


def run(source: LinkSource, ex: LinkExample) -> list[Edge]:
    return list(source.propose(list(ex.records), dict(ex.assignments)))


def pairs_of(edges: Iterable[Edge]) -> set[tuple[str, str, str]]:
    return {(e.src_record_id, e.dst_record_id, e.edge_type) for e in edges}


def condition_source(**kwargs: Any) -> ConditionVariantLinkSource:
    return ConditionVariantLinkSource(catalogue=CATALOGUE, conditions=CONDITIONS, **kwargs)


def ref(n: int, archetype: str = FAMILY_HISTORY) -> dict[str, str]:
    """The (versioned object ID, entry path) of the entry ``record(n, archetype=...)``."""
    return {"versioned_object_id": versioned_object_id(n), "entry_path": f"/content[{archetype}]"}


def link_entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "link_id": "synthetic-link-1",
        "proband_ehr_id": str(EHR_A),
        "relative_ehr_id": str(EHR_B),
        "proband_entries": [ref(1)],
        "relationship_terminology": MOTHER[0],
        "relationship_code": MOTHER[1],
        "disclosure_allowed": True,
    }
    entry.update(overrides)
    return entry


# --- examples for the conformance suite -------------------------------------------


def family_example() -> LinkExample:
    """A problem in Tier 1 and one in Tier 0, family history in Tier 2."""
    shared = mondo(BRCA1_CONDITION)
    return example(
        (problem(1, shared), {1}),
        (problem(2, shared, code("local", "x9")), {0}),
        (family_history(3, mondo(BRCA1_CONDITION, FAMILY_PROBLEM_PATH)), {2}),
        (family_history(4, code("local", "x9", FAMILY_PROBLEM_PATH)), {2}),
        (problem(5, code("local", "unrelated")), {1}),
    )


def variant_example() -> LinkExample:
    return example(
        (problem(1, mondo(BRCA1_CONDITION)), {1}),
        (problem(2, mondo(BRCA2_ONLY_CONDITION)), {0, 1}),
        (variant_result(3, BRCA1), {2}),
        (variant_result(4, BRCA2), {2}),
        # Decoys: a variant result outside Tier 2 (the tier engine never does
        # this) and one about a relative; neither is ever a destination.
        (variant_result(5, BRCA1), {1}),
        (variant_result(6, BRCA1, relationship=MOTHER), {2}),
    )


def relative_example() -> LinkExample:
    return example(
        (family_history(1, ehr_id=EHR_A, relationship=MOTHER), {2}),
        (family_history(2, ehr_id=EHR_A, relationship=FATHER), {2}),
        (variant_result(3, BRCA1, ehr_id=EHR_B), {2}),
        (problem(4, mondo(BRCA1_CONDITION), ehr_id=EHR_B), {1}),
        (variant_result(5, BRCA2, ehr_id=EHR_C), {2}),
        # The relative's own family history, about a third person: never reached.
        (family_history(6, ehr_id=EHR_B, relationship=FATHER), {2}),
    )


def relative_links() -> list[object]:
    return [
        link_entry(),
        link_entry(
            link_id="synthetic-link-2",
            relative_ehr_id=str(EHR_C),
            proband_entries=[ref(2)],
            relationship_code=FATHER[1],
        ),
    ]


class TestFamilyHistorySourceSuite(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return FamilyHistoryLinkSource()

    @pytest.fixture
    def example(self) -> LinkExample:
        return family_example()


class TestConditionVariantSourceSuite(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return condition_source()

    @pytest.fixture
    def example(self) -> LinkExample:
        return variant_example()


class TestRelativeSourceSuite(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return RelativeLinkSource(relative_links())

    @pytest.fixture
    def example(self) -> LinkExample:
        return relative_example()


def all_sources() -> list[tuple[LinkSource, LinkExample]]:
    return [
        (FamilyHistoryLinkSource(), family_example()),
        (condition_source(), variant_example()),
        (RelativeLinkSource(relative_links()), relative_example()),
    ]


# --- criterion 1: condition_to_family_history -------------------------------------


def test_a_problem_sharing_a_code_with_family_history_yields_an_edge() -> None:
    shared = mondo(BRCA1_CONDITION)
    p = problem(1, shared)
    fh = family_history(2, mondo(BRCA1_CONDITION, FAMILY_PROBLEM_PATH))
    edges = run(FamilyHistoryLinkSource(), example((p, {1}), (fh, {2})))
    assert len(edges) == 1
    edge = edges[0]
    assert (edge.src_record_id, edge.dst_record_id) == (p.record_id, fh.record_id)
    assert edge.edge_type == "condition_to_family_history"
    assert edge.evidence == {"match": "same_code", "code": f"MONDO:{BRCA1_CONDITION}"}
    assert edge.weight == 1.0


def test_family_history_match_needs_the_same_terminology_and_code() -> None:
    p = problem(1, code("local", BRCA1_CONDITION))
    fh = family_history(2, mondo(BRCA1_CONDITION, FAMILY_PROBLEM_PATH))
    other = family_history(3, code("local", "x2", FAMILY_PROBLEM_PATH))
    assert run(FamilyHistoryLinkSource(), example((p, {1}), (fh, {2}), (other, {2}))) == []


def test_family_history_is_linked_one_way_only() -> None:
    edges = run(FamilyHistoryLinkSource(), family_example())
    tier2 = family_example().in_tier2()
    assert edges
    assert all(e.dst_record_id in tier2 and e.src_record_id not in tier2 for e in edges)


def test_every_problem_sharing_a_code_is_linked_once_per_code() -> None:
    ex = family_example()
    p1, p2, fh3, fh4, _ = ex.records
    assert pairs_of(run(FamilyHistoryLinkSource(), ex)) == {
        (p1.record_id, fh3.record_id, "condition_to_family_history"),
        (p2.record_id, fh3.record_id, "condition_to_family_history"),
        (p2.record_id, fh4.record_id, "condition_to_family_history"),
    }


def test_a_relative_subject_problem_in_tier2_counts_as_family_history() -> None:
    p = problem(1, code("local", "x1"))
    relative_problem = record(
        2, archetype=PROBLEM, codes=[code("local", "x1")], relationship=MOTHER
    )
    edges = run(FamilyHistoryLinkSource(), example((p, {1}), (relative_problem, {2})))
    assert pairs_of(edges) == {
        (p.record_id, relative_problem.record_id, "condition_to_family_history")
    }


def test_family_history_outside_tier2_is_not_linked() -> None:
    # The tier engine never does this; the source still refuses a
    # hereditary edge with no end in Tier 2.
    p = problem(1, code("local", "x1"))
    fh = family_history(2, code("local", "x1", FAMILY_PROBLEM_PATH))
    assert run(FamilyHistoryLinkSource(), example((p, {1}), (fh, {1}))) == []


def test_family_history_of_another_ehr_is_not_linked() -> None:
    p = problem(1, code("local", "x1"), ehr_id=EHR_B)
    fh = family_history(2, code("local", "x1", FAMILY_PROBLEM_PATH), ehr_id=EHR_A)
    assert run(FamilyHistoryLinkSource(), example((p, {1}), (fh, {2}))) == []


def test_a_problem_about_a_relative_is_not_a_source_end() -> None:
    relative_problem = record(
        1, archetype=PROBLEM, codes=[code("local", "x1")], relationship=MOTHER
    )
    fh = family_history(2, code("local", "x1", FAMILY_PROBLEM_PATH))
    edges = run(FamilyHistoryLinkSource(), example((relative_problem, {2}), (fh, {2})))
    assert edges == []


def test_a_non_problem_entry_is_not_a_source_end() -> None:
    other = record(
        1, archetype="openEHR-EHR-EVALUATION.adverse_reaction_risk.v2", codes=[code("local", "x1")]
    )
    fh = family_history(2, code("local", "x1", FAMILY_PROBLEM_PATH))
    assert run(FamilyHistoryLinkSource(), example((other, {1}), (fh, {2}))) == []


def test_specialisations_and_other_versions_of_the_archetypes_are_recognised() -> None:
    p = record(
        1,
        archetype="openEHR-EHR-EVALUATION.problem_diagnosis-example.v2",
        codes=[code("local", "x1")],
    )
    fh = record(
        2,
        archetype="openEHR-EHR-EVALUATION.family_history-example.v1",
        codes=[code("local", "x1", FAMILY_PROBLEM_PATH)],
        relationship=MOTHER,
    )
    assert len(run(FamilyHistoryLinkSource(), example((p, {1}), (fh, {2})))) == 1


# --- criterion 2: condition_to_variant ---------------------------------------------


def test_a_problem_with_a_condition_of_the_variants_gene_yields_an_edge() -> None:
    p = problem(1, mondo(BRCA1_CONDITION))
    v = variant_result(2, BRCA1)
    edges = run(condition_source(), example((p, {1}), (v, {2})))
    rows = [c for c in _conditions_of(BRCA1) if c.disease_curie == BRCA1_CONDITION]
    assert rows
    assert {(e.src_record_id, e.dst_record_id, e.edge_type) for e in edges} == {
        (p.record_id, v.record_id, "condition_to_variant")
    }
    assert len(edges) == len(rows), "one edge per GenCC submission row"
    assert {e.evidence["gencc_submission"] for e in edges} == {r.sgc_id for r in rows}


def test_condition_to_variant_evidence_is_the_catalogue_row() -> None:
    p = problem(1, mondo(BRCA1_CONDITION))
    v = variant_result(2, BRCA1)
    edges = run(condition_source(), example((p, {1}), (v, {2})))
    rows = {c.sgc_id: c for c in _conditions_of(BRCA1) if c.disease_curie == BRCA1_CONDITION}
    for edge in edges:
        row = rows[edge.evidence["gencc_submission"]]
        assert dict(edge.evidence) == {
            "match": "same_identifier",
            "problem_code": f"MONDO:{BRCA1_CONDITION}",
            "condition": row.disease_curie,
            "gene": row.hgnc_id,
            "clinvar_variation_id": str(BRCA1.variation_id),
            "variant_source": "ClinVar",
            "association_source": "GenCC",
            "gencc_submission": row.sgc_id,
            "gencc_submission_version": row.version_number,
            "gencc_classification": row.classification_curie,
            "gencc_submitter": row.submitter_curie,
        }
        assert row.hgnc_id == BRCA1.hgnc_id
        assert edge.weight == 1.0


def test_a_mondo_code_without_its_prefix_matches_the_same_condition() -> None:
    local_part = BRCA1_CONDITION.removeprefix("MONDO:")
    p = problem(1, mondo(local_part))
    v = variant_result(2, BRCA1)
    edges = run(condition_source(), example((p, {1}), (v, {2})))
    assert edges
    assert {e.evidence["condition"] for e in edges} == {BRCA1_CONDITION}


@pytest.mark.parametrize("terminology", ["local", "OMIM", "SNOMED-CT", "mondo"])
@pytest.mark.parametrize("form", ["curie", "local-part"])
def test_a_mondo_identifier_under_another_terminology_gives_no_edge(
    terminology: str, form: str
) -> None:
    value = BRCA1_CONDITION if form == "curie" else BRCA1_CONDITION.removeprefix("MONDO:")
    p = problem(1, code(terminology, value))
    v = variant_result(2, BRCA1)
    assert run(condition_source(), example((p, {1}), (v, {2}))) == []


def test_a_variant_result_about_a_relative_is_not_linked() -> None:
    # The edge is about the patient's own variant result; an entry in the
    # patient's EHR whose subject is a relative is not one.
    p = problem(1, mondo(BRCA1_CONDITION))
    v = variant_result(2, BRCA1, relationship=MOTHER)
    assert run(condition_source(), example((p, {1}), (v, {2}))) == []


def test_conditions_are_matched_per_variant_not_per_gene() -> None:
    # Another BRCA1 variant may list a condition this one does not; the
    # condition rows of this variant decide.
    own = {c.disease_curie for c in _conditions_of(BRCA1)}
    other = next(
        (
            c
            for v in CATALOGUE
            if v.hgnc_id == BRCA1.hgnc_id and v != BRCA1
            for c in _conditions_of(v)
            if c.disease_curie not in own
        ),
        None,
    )
    assert other is not None, "the catalogue has no such condition; pick another gene"
    p = problem(1, mondo(other.disease_curie))
    v = variant_result(2, BRCA1)
    assert run(condition_source(), example((p, {1}), (v, {2}))) == []


def test_a_condition_of_another_gene_gives_no_edge() -> None:
    p = problem(1, mondo(BRCA2_ONLY_CONDITION))
    v = variant_result(2, BRCA1)
    assert run(condition_source(), example((p, {1}), (v, {2}))) == []


def test_a_code_of_another_terminology_needs_the_condition_map() -> None:
    # A placeholder code in a local terminology: no terminology map is in the
    # repository, so the mapping is data given at construction.
    local = code("local", "SYNTHETIC-CONDITION-1")
    p = problem(1, local)
    v = variant_result(2, BRCA1)
    ex = example((p, {1}), (v, {2}))
    assert run(condition_source(), ex) == []
    mapped = condition_source(condition_map={("local", "SYNTHETIC-CONDITION-1"): BRCA1_CONDITION})
    edges = run(mapped, ex)
    assert edges
    for edge in edges:
        assert edge.evidence["match"] == "condition_map"
        assert edge.evidence["problem_code"] == "local:SYNTHETIC-CONDITION-1"
        assert edge.evidence["condition"] == BRCA1_CONDITION


def test_a_variant_not_in_the_catalogue_gives_no_edge() -> None:
    p = problem(1, mondo(BRCA1_CONDITION))
    v = record(
        2,
        archetype=LAB_RESULT,
        texts=[(VARIANT_ELEMENT, BRCA1.name + "x")],
        contained=VARIANT_CLUSTERS,
        rm_type="OBSERVATION",
    )
    assert run(condition_source(), example((p, {1}), (v, {2}))) == []


@pytest.mark.parametrize(
    ("texts", "codes"),
    [
        pytest.param([("Genotype", BRCA1.name)], [], id="other-element"),
        pytest.param([(VARIANT_ELEMENT, BRCA1.name.lower())], [], id="not-exact"),
        pytest.param([(VARIANT_ELEMENT, f" {BRCA1.name}")], [], id="padded"),
        pytest.param([], [code("HGVS", BRCA1.name, HGVS_PATH)], id="as-a-code"),
    ],
)
def test_the_variant_is_named_only_by_the_exact_variant_text_item(
    texts: list[tuple[str, str]], codes: list[Coded]
) -> None:
    p = problem(1, mondo(BRCA1_CONDITION))
    v = record(
        2,
        archetype=LAB_RESULT,
        texts=texts,
        codes=codes,
        contained=VARIANT_CLUSTERS,
        rm_type="OBSERVATION",
    )
    assert run(condition_source(), example((p, {1}), (v, {2}))) == []


def test_a_record_without_a_genomic_variant_cluster_is_not_a_variant_end() -> None:
    p = problem(1, mondo(BRCA1_CONDITION))
    v = record(2, archetype=LAB_RESULT, texts=[hgvs(BRCA1)], rm_type="OBSERVATION")
    assert run(condition_source(), example((p, {1}), (v, {2}))) == []


def test_a_variant_result_outside_tier2_is_not_linked() -> None:
    p = problem(1, mondo(BRCA1_CONDITION))
    v = variant_result(2, BRCA1)
    assert run(condition_source(), example((p, {1}), (v, {0}))) == []


def test_a_relatives_variant_result_is_never_linked_to_the_patients_problem() -> None:
    # Parents' results are in their own EHRs (ADR-0012); only a disclosed
    # relative link may reach them, and that is patient_to_relative.
    p = problem(1, mondo(BRCA1_CONDITION), ehr_id=EHR_A)
    v = variant_result(2, BRCA1, ehr_id=EHR_B)
    assert run(condition_source(), example((p, {1}), (v, {2}))) == []


def test_a_pharmacogenomic_row_has_no_condition_to_link() -> None:
    # The pharmacogenomic rows carry no GenCC condition (join_inheritance is
    # false for them), so a problem never reaches them through this source.
    assert not [c for c in CONDITIONS if c.variation_id == PHARMACOGENOMIC.variation_id]
    problems = [
        (problem(n + 1, mondo(curie)), {1})
        for n, curie in enumerate(sorted({c.disease_curie for c in CONDITIONS}))
    ]
    v = variant_result(1000, PHARMACOGENOMIC)
    assert run(condition_source(), example(*problems, (v, {2}))) == []


def test_the_catalogue_is_checked_at_construction() -> None:
    row = _conditions_of(BRCA1)[0]
    wrong_gene = row.model_copy(update={"hgnc_id": BRCA2.hgnc_id})
    with pytest.raises(ValueError, match="gene"):
        ConditionVariantLinkSource(catalogue=CATALOGUE, conditions=[wrong_gene])
    orphan = row.model_copy(update={"variation_id": -1})
    with pytest.raises(ValueError, match="catalogue"):
        ConditionVariantLinkSource(catalogue=CATALOGUE, conditions=[orphan])
    with pytest.raises(ValueError, match="name"):
        ConditionVariantLinkSource(catalogue=[BRCA1, BRCA1], conditions=[])
    renamed = BRCA1.model_copy(update={"name": BRCA1.name + " copy"})
    with pytest.raises(ValueError, match="VariationID"):
        ConditionVariantLinkSource(catalogue=[BRCA1, renamed], conditions=[])


@pytest.mark.parametrize(
    "mapping",
    [
        {("local", "c1"): "OMIM:604370"},
        {("local", "c1"): "MONDO:12"},
        {("", "c1"): BRCA1_CONDITION},
        {("local", " "): BRCA1_CONDITION},
    ],
)
def test_a_malformed_condition_map_is_refused(mapping: dict[tuple[str, str], str]) -> None:
    with pytest.raises(ValueError):
        condition_source(condition_map=mapping)


def test_the_committed_catalogue_loads_through_the_factory() -> None:
    p = problem(1, mondo(BRCA1_CONDITION))
    v = variant_result(2, BRCA1)
    ex = example((p, {1}), (v, {2}))
    assert run(ConditionVariantLinkSource.from_committed_catalogue(), ex) == run(
        condition_source(), ex
    )


# --- criterion 3: patient_to_relative ---------------------------------------------


def test_a_disclosed_relative_link_yields_an_edge_to_the_relatives_tier2_records() -> None:
    ex = relative_example()
    fh_mother, fh_father, mother_variant, _mother_problem, father_variant, _own = ex.records
    edges = run(RelativeLinkSource(relative_links()), ex)
    assert pairs_of(edges) == {
        (fh_mother.record_id, mother_variant.record_id, "patient_to_relative"),
        (fh_father.record_id, father_variant.record_id, "patient_to_relative"),
    }
    mother_edge = next(e for e in edges if e.src_record_id == fh_mother.record_id)
    assert mother_edge.evidence == {
        "relative_link": "synthetic-link-1",
        "relationship": "local:SYNTHETIC-RELATIONSHIP-1",
        "disclosure": "allowed",
    }
    assert mother_edge.weight == 1.0


def test_a_relative_link_that_does_not_allow_disclosure_yields_nothing() -> None:
    source = RelativeLinkSource([link_entry(disclosure_allowed=False)])
    assert run(source, relative_example()) == []


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(
            {k: v for k, v in link_entry().items() if k != "disclosure_allowed"}, id="no-flag"
        ),
        pytest.param(link_entry(disclosure_allowed=None), id="null-flag"),
        pytest.param(link_entry(disclosure_allowed="yes"), id="string-flag"),
        pytest.param(link_entry(disclosure_allowed="true"), id="string-true"),
        pytest.param(link_entry(disclosure_allowed=1), id="integer-flag"),
        pytest.param(link_entry(disclosure_allowed="allowed"), id="unknown-flag"),
        pytest.param(link_entry(proband_ehr_id="not-a-uuid"), id="bad-ehr-id"),
        pytest.param(link_entry(relative_ehr_id=str(EHR_A)), id="self-link"),
        pytest.param(link_entry(link_id=" "), id="blank-id"),
        pytest.param(link_entry(relationship_code=""), id="blank-relationship"),
        pytest.param(link_entry(extra="x"), id="unknown-field"),
        pytest.param(link_entry(proband_entries=[]), id="no-entries"),
        pytest.param(
            {k: v for k, v in link_entry().items() if k != "proband_entries"}, id="entries-missing"
        ),
        pytest.param(
            link_entry(proband_entries=[{**ref(1), "entry_path": " "}]), id="blank-entry-path"
        ),
        pytest.param(
            link_entry(proband_entries=[{**ref(1), "versioned_object_id": "x"}]), id="bad-object-id"
        ),
        pytest.param(
            link_entry(proband_entries=[{**ref(1), "extra": "x"}]), id="unknown-entry-field"
        ),
        pytest.param("disclosure_allowed=True", id="not-a-mapping"),
        pytest.param(None, id="none"),
    ],
)
def test_no_flag_an_unknown_flag_or_a_malformed_entry_yields_nothing(entry: object) -> None:
    assert run(RelativeLinkSource([entry]), relative_example()) == []


def test_a_link_id_given_twice_with_different_content_is_closed() -> None:
    source = RelativeLinkSource([link_entry(), link_entry(disclosure_allowed=False)])
    assert run(source, relative_example()) == []
    repeated = RelativeLinkSource([link_entry(), link_entry()])
    assert len(run(repeated, relative_example())) == 1


def test_a_relative_link_model_is_accepted_as_well_as_a_mapping() -> None:
    model = RelativeLink.model_validate(link_entry())
    assert run(RelativeLinkSource([model]), relative_example()) == run(
        RelativeLinkSource([link_entry()]), relative_example()
    )


def test_the_relationship_code_is_a_guard_on_the_named_entry() -> None:
    # The link names the mother entry but says father: the two disagree, so
    # no edge, and the father entry, which the link does not name, gets none.
    source = RelativeLinkSource([link_entry(relationship_code=FATHER[1])])
    assert run(source, relative_example()) == []


def test_only_the_entries_the_link_names_are_source_ends() -> None:
    # Two entries about two siblings, with the same relationship code. Only
    # the link to B is disclosed; the entry about C reaches nothing in B.
    fh_b = family_history(1, ehr_id=EHR_A, relationship=SIBLING)
    fh_c = family_history(2, ehr_id=EHR_A, relationship=SIBLING)
    b_variant = variant_result(3, BRCA1, ehr_id=EHR_B)
    c_variant = variant_result(4, BRCA2, ehr_id=EHR_C)
    ex = example((fh_b, {2}), (fh_c, {2}), (b_variant, {2}), (c_variant, {2}))
    to_b = link_entry(relationship_code=SIBLING[1], proband_entries=[ref(1)])
    to_c = link_entry(
        link_id="synthetic-link-c",
        relative_ehr_id=str(EHR_C),
        relationship_code=SIBLING[1],
        proband_entries=[ref(2)],
    )
    for links in ([to_b], [to_b, {**to_c, "disclosure_allowed": False}]):
        assert pairs_of(run(RelativeLinkSource(links), ex)) == {
            (fh_b.record_id, b_variant.record_id, "patient_to_relative")
        }
    assert pairs_of(run(RelativeLinkSource([to_b, to_c]), ex)) == {
        (fh_b.record_id, b_variant.record_id, "patient_to_relative"),
        (fh_c.record_id, c_variant.record_id, "patient_to_relative"),
    }


def test_an_entry_the_link_names_but_that_is_not_given_gives_nothing() -> None:
    source = RelativeLinkSource([link_entry(proband_entries=[ref(99)])])
    assert run(source, relative_example()) == []


def test_a_link_may_name_several_entries() -> None:
    fh1 = family_history(1, ehr_id=EHR_A, relationship=MOTHER)
    fh2 = family_history(2, ehr_id=EHR_A, relationship=MOTHER)
    target = variant_result(3, BRCA1, ehr_id=EHR_B)
    ex = example((fh1, {2}), (fh2, {2}), (target, {2}))
    source = RelativeLinkSource([link_entry(proband_entries=[ref(1), ref(2)])])
    assert pairs_of(run(source, ex)) == {
        (fh1.record_id, target.record_id, "patient_to_relative"),
        (fh2.record_id, target.record_id, "patient_to_relative"),
    }


def test_the_entry_reference_holds_for_every_version_of_the_composition() -> None:
    fh = record(1, archetype=FAMILY_HISTORY, relationship=MOTHER, version=3)
    target = variant_result(3, BRCA1, ehr_id=EHR_B)
    edges = run(RelativeLinkSource([link_entry()]), example((fh, {2}), (target, {2})))
    assert pairs_of(edges) == {(fh.record_id, target.record_id, "patient_to_relative")}
    assert EntryRef.of_record(fh) == EntryRef.model_validate(ref(1))


@pytest.mark.parametrize(
    ("named", "tiers"),
    [
        pytest.param(family_history(1, ehr_id=EHR_C, relationship=MOTHER), {2}, id="other-ehr"),
        pytest.param(family_history(1, ehr_id=EHR_A, relationship=MOTHER), {1}, id="not-tier2"),
        pytest.param(record(1, archetype=FAMILY_HISTORY), {2}, id="not-about-a-relative"),
    ],
)
def test_a_named_entry_must_be_the_probands_tier2_entry_about_a_relative(
    named: CanonicalRecord, tiers: set[Tier]
) -> None:
    target = variant_result(3, BRCA1, ehr_id=EHR_B)
    edges = run(RelativeLinkSource([link_entry()]), example((named, tiers), (target, {2})))
    assert edges == []


def test_a_named_entry_about_a_relative_without_a_relationship_code_gives_nothing() -> None:
    data = family_history(1, ehr_id=EHR_A).model_dump()
    data.update(subject_is_relative=True, relationship=None)
    named = CanonicalRecord.model_validate(data)
    target = variant_result(3, BRCA1, ehr_id=EHR_B)
    edges = run(RelativeLinkSource([link_entry()]), example((named, {2}), (target, {2})))
    assert edges == []


def test_the_relatives_own_entries_about_other_people_are_never_reached() -> None:
    fh = family_history(1, ehr_id=EHR_A, relationship=MOTHER)
    own_history = family_history(2, ehr_id=EHR_B, relationship=FATHER)
    about_relative = variant_result(3, BRCA1, ehr_id=EHR_B, relationship=SIBLING)
    own_variant = variant_result(4, BRCA1, ehr_id=EHR_B)
    ex = example((fh, {2}), (own_history, {2}), (about_relative, {2}), (own_variant, {2}))
    assert pairs_of(run(RelativeLinkSource([link_entry()]), ex)) == {
        (fh.record_id, own_variant.record_id, "patient_to_relative")
    }


def test_a_second_link_for_the_same_pair_that_withholds_disclosure_closes_the_pair() -> None:
    revoked = link_entry(link_id="synthetic-link-revoked", disclosure_allowed=False)
    malformed = link_entry(link_id="synthetic-link-broken", disclosure_allowed=None)
    for withheld in (revoked, malformed):
        for links in ([link_entry(), withheld], [withheld, link_entry()]):
            assert run(RelativeLinkSource(links), relative_example()) == []
    # The other pair is not affected.
    ex = relative_example()
    edges = run(RelativeLinkSource([*relative_links(), revoked]), ex)
    assert pairs_of(edges) == {
        (ex.records[1].record_id, ex.records[4].record_id, "patient_to_relative")
    }


def test_an_entry_named_by_links_to_two_relatives_closes_both_links() -> None:
    # One proband entry cannot be about two relatives: links to B and to C
    # that both name it are closed, whatever their flags.
    fh = family_history(1, ehr_id=EHR_A, relationship=MOTHER)
    b_variant = variant_result(3, BRCA1, ehr_id=EHR_B)
    c_variant = variant_result(4, BRCA2, ehr_id=EHR_C)
    ex = example((fh, {2}), (b_variant, {2}), (c_variant, {2}))
    to_c = link_entry(link_id="L-C", relative_ehr_id=str(EHR_C))
    for links in ([link_entry(), to_c], [to_c, link_entry()]):
        assert run(RelativeLinkSource(links), ex) == []
    # A link of another proband naming the same reference does not interfere.
    other_proband = link_entry(
        link_id="L-other", proband_ehr_id=str(EHR_C), relative_ehr_id=str(EHR_B)
    )
    assert pairs_of(run(RelativeLinkSource([link_entry(), other_proband]), ex)) == {
        (fh.record_id, b_variant.record_id, "patient_to_relative")
    }


@pytest.mark.parametrize(
    "second",
    [
        pytest.param(link_entry(relative_ehr_id=str(EHR_C)), id="other-relative"),
        pytest.param(
            link_entry(proband_entries=[ref(2)], relationship_code=FATHER[1]),
            id="other-entries-and-code",
        ),
        pytest.param(
            {"link_id": "synthetic-link-1", "disclosure_allowed": None}, id="malformed-no-ehrs"
        ),
    ],
)
@pytest.mark.parametrize("second_first", [False, True], ids=["valid-first", "second-first"])
def test_a_link_id_given_twice_is_closed_even_when_both_allow(
    second: dict[str, object], second_first: bool
) -> None:
    links: list[object] = [link_entry(), second]
    if second_first:
        links.reverse()
    assert run(RelativeLinkSource(links), relative_example()) == []


@pytest.mark.parametrize("flag", [None, "false", 0, "no"])
@pytest.mark.parametrize("malformed_first", [False, True], ids=["ok-first", "malformed-first"])
def test_a_malformed_entry_with_the_same_link_id_closes_the_link(
    flag: object, malformed_first: bool
) -> None:
    links = [link_entry(), link_entry(disclosure_allowed=flag)]
    if malformed_first:
        links.reverse()
    assert run(RelativeLinkSource(links), relative_example()) == []


def test_a_constructed_link_is_validated_again() -> None:
    self_link = RelativeLink.model_construct(
        **{**RelativeLink.model_validate(link_entry()).__dict__, "relative_ehr_id": EHR_A}
    )
    truthy = RelativeLink.model_construct(
        **{**RelativeLink.model_validate(link_entry()).__dict__, "disclosure_allowed": 1}
    )
    fh = family_history(1, ehr_id=EHR_A, relationship=MOTHER)
    own = variant_result(2, BRCA1, ehr_id=EHR_A)
    ex = example((fh, {2}), (own, {2}))
    for link in (self_link, truthy):
        assert run(RelativeLinkSource([link]), ex) == []
        assert run(RelativeLinkSource([link]), relative_example()) == []


def test_the_relatives_records_outside_tier2_are_not_reached() -> None:
    ex = relative_example()
    edges = run(RelativeLinkSource(relative_links()), ex)
    assert ex.records[3].record_id not in {e.dst_record_id for e in edges}


def test_a_link_in_the_other_direction_does_not_open_the_proband() -> None:
    # The link names the proband; the relative's EHR gains no edge into it.
    reverse = RelativeLinkSource(
        [link_entry(proband_ehr_id=str(EHR_B), relative_ehr_id=str(EHR_A))]
    )
    assert run(reverse, relative_example()) == []


# --- criterion 4: no causation, evidence names only the association source -------

FORBIDDEN = re.compile(
    r"caus|risk|explain|predispos|susceptib|pathogen|penetran|likely|responsib|"
    r"due[ _]to|because|increas|raise|driver|etiolog|aetiolog|attribut|"
    r"benign|deleterious|damag|affect|carrier|diagnos(?!is\b)|probab|odds|"
    r"hazard|relative[ _]?risk|lead[s]?[ _]to|result[s]?[ _]in|trigger|"
    r"contribut|confer|underl|implicat|predict",
    re.IGNORECASE,
)
"""Words that would state or imply a cause, a risk or an interpretation."""


def every_condition_variant_edge() -> list[Edge]:
    """Edges for every catalogue variant against a problem with every condition."""
    curies = sorted({c.disease_curie for c in CONDITIONS})
    pairs: list[tuple[CanonicalRecord, Iterable[Tier]]] = [
        (problem(n + 1, mondo(curie)), {1}) for n, curie in enumerate(curies)
    ]
    pairs += [(variant_result(1000 + n, v), {2}) for n, v in enumerate(CATALOGUE)]
    return run(condition_source(), example(*pairs))


def test_every_evidence_key_and_value_is_free_of_causal_and_risk_words() -> None:
    edges = every_condition_variant_edge()
    assert len(edges) == len(CONDITIONS), "one edge per catalogue condition row"
    for source, ex in all_sources():
        edges += run(source, ex)
    for edge in edges:
        assert edge.edge_type in HEREDITARY_EDGE_TYPES
        for key, value in edge.evidence.items():
            for text in (key, value):
                assert not FORBIDDEN.search(text), f"{text!r} in {edge.edge_type} evidence"


def test_evidence_holds_no_free_text_of_the_catalogue() -> None:
    # Names, titles and ClinVar's classification wording stay out: only
    # identifiers and source names are evidence.
    free_text = set()
    for variant in CATALOGUE:
        free_text |= {
            variant.name,
            variant.clinical_significance,
            variant.phenotype_list,
            variant.review_status,
        }
    for condition in CONDITIONS:
        free_text |= {
            condition.disease_title,
            condition.moi_title,
            condition.classification_title,
            condition.submitter_title,
        }
    for edge in every_condition_variant_edge():
        assert not free_text & set(edge.evidence.values())


def test_no_string_constant_of_the_module_uses_causal_or_risk_words() -> None:
    tree = ast.parse(inspect.getsource(hereditary))
    documentation = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    constants = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in documentation
    ]
    assert constants, "the scan found no string constant at all"
    for text in constants:
        assert not FORBIDDEN.search(text), f"string constant {text!r}"


def test_the_vocabulary_scan_catches_causal_words() -> None:
    for text in (
        "causes",
        "Pathogenic",
        "increased risk",
        "explains",
        "predisposes",
        "susceptibility",
        "due to",
        "Likely pathogenic",
        "contributes",
        "confers",
        "underlying",
        "implicated",
        "predicts",
    ):
        assert FORBIDDEN.search(text), text
    for text in (
        "GenCC",
        "ClinVar",
        "SGC-100827",
        "GENCC:100001",
        "same_code",
        "problem_diagnosis",
        "condition_map",
        "allowed",
    ):
        assert not FORBIDDEN.search(text), text


# --- weights and the Tier 2 configuration ------------------------------------------


def test_weights_do_not_depend_on_other_tier2_records() -> None:
    # The weight of an edge comes from its two ends and the catalogue row
    # only: adding other Tier 2 records changes no weight of an edge already
    # there.
    for source, ex in all_sources():
        before = {
            (e.src_record_id, e.dst_record_id, tuple(sorted(e.evidence.items()))): e.weight
            for e in run(source, ex)
        }
        extra = example(
            *[(r, ex.assignments[r.record_id].tiers) for r in ex.records],
            (variant_result(900, BRCA1), {2}),
            (variant_result(901, BRCA2, ehr_id=EHR_B), {2}),
            (family_history(902, mondo(BRCA1_CONDITION, FAMILY_PROBLEM_PATH)), {2}),
        )
        after = {
            (e.src_record_id, e.dst_record_id, tuple(sorted(e.evidence.items()))): e.weight
            for e in run(source, extra)
        }
        for key, weight in before.items():
            assert after[key] == weight


def test_every_edge_has_its_tier2_end_as_destination() -> None:
    for source, ex in all_sources():
        tier2 = ex.in_tier2()
        for edge in run(source, ex):
            assert edge.dst_record_id in tier2, edge


def test_names_are_distinct_between_the_sources() -> None:
    names = [source.name for source, _ in all_sources()]
    assert len(set(names)) == len(names)


def test_drug_to_variant_is_not_proposed() -> None:
    # The catalogue names a drug only in ClinVar's free-text phenotype list,
    # with no drug identifier a medication record could share; no source here
    # proposes drug_to_variant until such data exists (see the module).
    for source, ex in all_sources():
        assert all(e.edge_type != "drug_to_variant" for e in run(source, ex))


# --- the flattener and the variant source agree (ADR-0021, ADR-0012 amendment) -----


def _dv_text(value: str) -> dict[str, str]:
    return {"_type": "DV_TEXT", "value": value}


def _code_phrase(terminology: str, value: str) -> dict[str, Any]:
    return {
        "_type": "CODE_PHRASE",
        "terminology_id": {"_type": "TERMINOLOGY_ID", "value": terminology},
        "code_string": value,
    }


def _archetyped(rm_type: str, archetype: str, name: str, **body: Any) -> dict[str, Any]:
    return {
        "_type": rm_type,
        "archetype_node_id": archetype,
        "name": _dv_text(name),
        "archetype_details": {"archetype_id": {"value": archetype}, "rm_version": "1.0.4"},
        **body,
    }


def _element(node_id: str, name: str, value: dict[str, Any]) -> dict[str, Any]:
    return {
        "_type": "ELEMENT",
        "archetype_node_id": node_id,
        "name": _dv_text(name),
        "value": value,
    }


def _entry_header() -> dict[str, Any]:
    return {
        "language": _code_phrase("ISO_639-1", "en"),
        "encoding": _code_phrase("IANA_character-sets", "UTF-8"),
        "subject": {"_type": "PARTY_SELF"},
    }


def synthetic_composition(variant: Variant, condition: str) -> dict[str, Any]:
    """A composition with a coded problem and a lab result carrying ``variant``.

    The variant is placed as TEMPLATE_SPEC.md places it: the analyte's slot
    ``/items[at0014]`` holds ``CLUSTER.genomic_variant_result.v1``, whose
    ELEMENT at0101 holds the catalogue name as a DV_PARSABLE.
    """
    problem_entry = _archetyped(
        "EVALUATION",
        PROBLEM,
        "Problem/Diagnosis",
        **_entry_header(),
        data={
            "_type": "ITEM_TREE",
            "archetype_node_id": "at0001",
            "name": _dv_text("structure"),
            "items": [
                _element(
                    "at0002",
                    "Problem/Diagnosis name",
                    {
                        "_type": "DV_CODED_TEXT",
                        "value": "SYNTHETIC condition",
                        "defining_code": _code_phrase("MONDO", condition),
                    },
                )
            ],
        },
    )
    variant_cluster = _archetyped(
        "CLUSTER",
        VARIANT_CLUSTERS[0],
        "Genomic variant result",
        items=[
            _element(
                "at0101",
                VARIANT_ELEMENT,
                {"_type": "DV_PARSABLE", "value": variant.name, "formalism": "HGVS"},
            )
        ],
    )
    analyte = _archetyped(
        "CLUSTER",
        VARIANT_CLUSTERS[1],
        "Laboratory analyte result",
        items=[
            _element("at0024", "Analyte name", _dv_text(variant.gene_symbol)),
            {**variant_cluster, "archetype_node_id": VARIANT_CLUSTERS[0]},
        ],
    )
    lab_entry = _archetyped(
        "OBSERVATION",
        LAB_RESULT,
        "Laboratory test result",
        **_entry_header(),
        data={
            "_type": "HISTORY",
            "archetype_node_id": "at0001",
            "name": _dv_text("Event Series"),
            "origin": {"_type": "DV_DATE_TIME", "value": "2026-11-30T08:00:00+00:00"},
            "events": [
                {
                    "_type": "POINT_EVENT",
                    "archetype_node_id": "at0002",
                    "name": _dv_text("Any event"),
                    "time": {"_type": "DV_DATE_TIME", "value": "2026-11-30T08:00:00+00:00"},
                    "data": {
                        "_type": "ITEM_TREE",
                        "archetype_node_id": "at0003",
                        "name": _dv_text("Tree"),
                        "items": [analyte],
                    },
                }
            ],
        },
    )
    return {
        "_type": "COMPOSITION",
        "archetype_node_id": "openEHR-EHR-COMPOSITION.report-result.v1",
        "name": _dv_text("SYNTHETIC genomic result"),
        "uid": {"_type": "OBJECT_VERSION_ID", "value": f"{versioned_object_id(77)}::local::1"},
        "archetype_details": {
            "archetype_id": {"value": "openEHR-EHR-COMPOSITION.report-result.v1"},
            "template_id": {"value": "synthetic.fixture.genomic.v0"},
            "rm_version": "1.0.4",
        },
        "language": _code_phrase("ISO_639-1", "en"),
        "territory": _code_phrase("ISO_3166-1", "DE"),
        "category": {
            "_type": "DV_CODED_TEXT",
            "value": "event",
            "defining_code": _code_phrase("openehr", "433"),
        },
        "composer": {"_type": "PARTY_IDENTIFIED", "name": "SYNTHETIC composer"},
        "context": {
            "_type": "EVENT_CONTEXT",
            "start_time": {"_type": "DV_DATE_TIME", "value": "2026-11-30T08:00:00+00:00"},
            "setting": {
                "_type": "DV_CODED_TEXT",
                "value": "other care",
                "defining_code": _code_phrase("openehr", "238"),
            },
        },
        "content": [problem_entry, lab_entry],
    }


def test_the_variant_source_reads_what_the_flattener_writes() -> None:
    result = flatten(
        synthetic_composition(BRCA1, BRCA1_CONDITION),
        ehr_id=EHR_A,
        time_committed=datetime(2026, 11, 30, 9, 0, tzinfo=UTC),
    )
    assert not result.diagnostics, result.diagnostics
    by_archetype = {r.provenance.archetype_node_id: r for r in result.records}
    problem_record, lab_record = by_archetype[PROBLEM], by_archetype[LAB_RESULT]
    rules = load_rules()
    assert assign(lab_record, rules, AS_OF).tiers == frozenset({2})
    assert hgvs(BRCA1) in lab_record.text_items
    edges = run(condition_source(), example((problem_record, {1}), (lab_record, {2})))
    rows = [c for c in _conditions_of(BRCA1) if c.disease_curie == BRCA1_CONDITION]
    assert len(edges) == len(rows) > 0
    assert pairs_of(edges) == {
        (problem_record.record_id, lab_record.record_id, "condition_to_variant")
    }
