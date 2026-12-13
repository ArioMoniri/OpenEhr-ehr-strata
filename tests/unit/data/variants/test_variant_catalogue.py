"""Acceptance tests for the committed variant catalogue (issue 11).

Criterion 1: release, date and checksum of both sources are recorded.
Criterion 2: every row has a ClinVar accession and is tied to its source line.
Criterion 3: only variant-level columns, nothing about individuals.
Criterion 4: at least one pharmacogenomic variant with its drug text.

These tests read only committed files, so they need no network. The check of
every row against the downloaded source files is in
``test_variant_sources_integration.py``.
"""

from __future__ import annotations

import csv
import hashlib
import importlib
import json
import re
import tomllib
from collections import Counter
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

# The complete list of columns the catalogue may have. Each one describes a
# variant record or says where the row came from. A new column needs a
# deliberate change here.
ALLOWED_COLUMNS = (
    "variation_id",
    "allele_id",
    "rcv_accessions",
    "gene_symbol",
    "hgnc_id",
    "name",
    "variant_type",
    "clinical_significance",
    "review_status",
    "last_evaluated",
    "phenotype_list",
    "phenotype_ids",
    "assembly",
    "chromosome_accession",
    "chromosome",
    "start",
    "stop",
    "position_vcf",
    "reference_allele_vcf",
    "alternate_allele_vcf",
    "selection_rule",
    "mode_of_inheritance",
    "inheritance_source",
)

# The per-condition table: one row per catalogue variant and GenCC submission.
# "submitter_title" is the organisation that sent the gene-disease curation to
# GenCC (a laboratory or a curation group), never a person.
ALLOWED_CONDITION_COLUMNS = (
    "variation_id",
    "allele_id",
    "hgnc_id",
    "disease_curie",
    "disease_title",
    "moi_curie",
    "moi_title",
    "classification_curie",
    "classification_title",
    "submitter_curie",
    "submitter_title",
    "sgc_id",
    "version_number",
)

# Words that would point at a person, a sample or a submission about one.
INDIVIDUAL_LEVEL_WORDS = (
    "patient",
    "individual",
    "subject",
    "sample",
    "proband",
    "family",
    "genotype",
    "zygosity",
    "sex",
    "age",
    "ethnic",
    "origin",
    "submitter",
    "scv",
)

SHA256 = re.compile(r"^[0-9a-f]{64}$")
RCV_LIST = re.compile(r"^RCV\d+(\|RCV\d+)*$")


@pytest.fixture(scope="module")
def catalogue_module() -> Any:
    return importlib.import_module("ehr_strata.data.variants.catalogue")


@pytest.fixture(scope="module")
def csv_path(repo_root: Path) -> Path:
    return repo_root / "data" / "variant_catalogue.csv"


@pytest.fixture(scope="module")
def provenance(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "data" / "variant_catalogue.provenance.json"
    assert path.is_file(), "data/variant_catalogue.provenance.json is missing"
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


@pytest.fixture(scope="module")
def selection(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "config" / "variant_selection.toml"
    assert path.is_file(), "config/variant_selection.toml is missing"
    with path.open("rb") as handle:
        return tomllib.load(handle)


@pytest.fixture(scope="module")
def variants(catalogue_module: Any) -> tuple[Any, ...]:
    loaded: tuple[Any, ...] = catalogue_module.load_catalogue()
    return loaded


# --- Loader ----------------------------------------------------------------


def test_loader_returns_a_tuple_of_typed_rows(catalogue_module: Any, variants: Any) -> None:
    assert isinstance(variants, tuple)
    assert variants, "the catalogue is empty"
    for variant in variants:
        assert isinstance(variant, catalogue_module.Variant)
        assert isinstance(variant.variation_id, int)
        assert isinstance(variant.allele_id, int)
        assert isinstance(variant.start, int)
        assert isinstance(variant.stop, int)
        assert isinstance(variant.gene_symbol, str)
        assert isinstance(variant.name, str)


def test_rows_are_immutable(variants: Any) -> None:
    with pytest.raises(Exception, match="frozen"):
        variants[0].gene_symbol = "changed"


def test_loader_reads_the_copy_shipped_inside_the_package(csv_path: Path) -> None:
    packaged = resources.files("ehr_strata.data.variants").joinpath("variant_catalogue.csv")
    assert packaged.is_file(), "the catalogue is not shipped inside the package"
    assert packaged.read_bytes() == csv_path.read_bytes(), (
        "the packaged catalogue differs from data/variant_catalogue.csv; "
        "rebuild with scripts/build_variant_catalogue.py"
    )


def test_loader_accepts_an_explicit_path(
    catalogue_module: Any, csv_path: Path, variants: Any
) -> None:
    assert catalogue_module.load_catalogue(csv_path) == variants


def test_loader_rejects_an_unknown_column(catalogue_module: Any, tmp_path: Path) -> None:
    bad = tmp_path / "bad.csv"
    header = [*ALLOWED_COLUMNS, "patient_id"]
    with bad.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
    with pytest.raises(ValueError, match="patient_id"):
        catalogue_module.load_catalogue(bad)


# --- Criterion 2: accession on every row -----------------------------------


def test_every_row_has_an_accession_and_a_variation_id(variants: Any) -> None:
    for variant in variants:
        assert variant.variation_id > 0
        assert variant.allele_id > 0
        assert RCV_LIST.match(variant.rcv_accessions), variant.rcv_accessions
        assert variant.name.strip()
        assert variant.gene_symbol.strip()


def test_rows_are_unique(variants: Any) -> None:
    keys = [(v.variation_id, v.allele_id) for v in variants]
    assert len(keys) == len(set(keys))


def test_rows_follow_the_selection_config(variants: Any, selection: dict[str, Any]) -> None:
    assert {v.assembly for v in variants} == {selection["clinvar"]["assembly"]}
    per_rule_gene = Counter((v.selection_rule, v.gene_symbol) for v in variants)
    for variant in variants:
        rule = selection["rules"][variant.selection_rule]
        assert variant.gene_symbol in rule["genes"]
        assert variant.clinical_significance in rule["clinical_significance"]
        assert variant.review_status in rule["review_status"]
        assert per_rule_gene[(variant.selection_rule, variant.gene_symbol)] <= rule["per_gene"]


# --- Criterion 3: variant-level only ---------------------------------------


def test_catalogue_columns_are_exactly_the_allow_list(
    catalogue_module: Any, csv_path: Path
) -> None:
    with csv_path.open(encoding="utf-8", newline="") as handle:
        header = next(csv.reader(handle))
    assert tuple(header) == ALLOWED_COLUMNS
    assert tuple(catalogue_module.COLUMNS) == ALLOWED_COLUMNS
    assert tuple(catalogue_module.Variant.model_fields) == ALLOWED_COLUMNS


def test_no_column_name_points_at_an_individual() -> None:
    for column in ALLOWED_COLUMNS:
        parts = column.split("_")
        hits = [word for word in INDIVIDUAL_LEVEL_WORDS if word in parts]
        assert not hits, f"{column} looks like individual-level data ({hits})"


# --- Criterion 4: pharmacogenomics -----------------------------------------


def test_at_least_one_drug_response_row_with_its_drug_text(variants: Any) -> None:
    rows = [v for v in variants if v.selection_rule == "pharmacogenomic"]
    assert rows, "no pharmacogenomic row in the catalogue"
    assert all(v.clinical_significance == "drug response" for v in rows)
    with_text = [v for v in rows if "response" in v.phenotype_list.lower()]
    assert with_text, "no pharmacogenomic row names a drug response in phenotype_list"


def test_inheritance_modes_cover_dominant_recessive_and_x_linked(variants: Any) -> None:
    modes = {mode for v in variants for mode in v.mode_of_inheritance.split("|") if mode}
    assert "Autosomal dominant" in modes
    assert "Autosomal recessive" in modes
    assert any(mode.startswith("X-linked") for mode in modes)
    for variant in variants:
        assert bool(variant.mode_of_inheritance) == bool(variant.inheritance_source)


# --- Mode of inheritance per condition -------------------------------------


@pytest.fixture(scope="module")
def conditions(catalogue_module: Any) -> tuple[Any, ...]:
    loaded: tuple[Any, ...] = catalogue_module.load_conditions()
    return loaded


def test_condition_loader_returns_typed_immutable_rows(
    catalogue_module: Any, conditions: Any, repo_root: Path
) -> None:
    assert isinstance(conditions, tuple)
    assert conditions, "the per-condition table is empty"
    for condition in conditions:
        assert isinstance(condition, catalogue_module.VariantCondition)
        assert isinstance(condition.variation_id, int)
        assert condition.disease_curie.startswith("MONDO:")
        assert condition.disease_title.strip()
        assert condition.moi_title.strip()
        assert condition.submitter_title.strip()
        assert condition.sgc_id.startswith("SGC-")
    with pytest.raises(Exception, match="frozen"):
        conditions[0].moi_title = "changed"
    path = repo_root / "data" / "variant_conditions.csv"
    assert catalogue_module.load_conditions(path) == conditions


def test_condition_columns_are_exactly_the_allow_list(
    catalogue_module: Any, repo_root: Path
) -> None:
    with (repo_root / "data" / "variant_conditions.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        header = next(csv.reader(handle))
    assert tuple(header) == ALLOWED_CONDITION_COLUMNS
    assert tuple(catalogue_module.CONDITION_COLUMNS) == ALLOWED_CONDITION_COLUMNS
    assert tuple(catalogue_module.VariantCondition.model_fields) == ALLOWED_CONDITION_COLUMNS


def test_condition_loader_rejects_an_unknown_column(catalogue_module: Any, tmp_path: Path) -> None:
    bad = tmp_path / "bad.csv"
    bad.write_text(",".join([*ALLOWED_CONDITION_COLUMNS, "patient_id"]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="patient_id"):
        catalogue_module.load_conditions(bad)


def test_condition_table_is_shipped_inside_the_package(repo_root: Path) -> None:
    packaged = resources.files("ehr_strata.data.variants").joinpath("variant_conditions.csv")
    assert packaged.is_file(), "the per-condition table is not shipped inside the package"
    assert packaged.read_bytes() == (repo_root / "data" / "variant_conditions.csv").read_bytes()


def test_conditions_belong_to_catalogue_variants_and_keep_the_filter(
    variants: Any, conditions: Any, selection: dict[str, Any]
) -> None:
    by_key = {(v.variation_id, v.allele_id): v for v in variants}
    allowed = set(selection["inheritance"]["classification_title"])
    for condition in conditions:
        variant = by_key[(condition.variation_id, condition.allele_id)]
        assert condition.hgnc_id == variant.hgnc_id
        assert condition.classification_title in allowed
        # The condition is one of those ClinVar lists for the variant.
        assert condition.disease_curie.replace("MONDO:", "MONDO:MONDO:") in variant.phenotype_ids
    keys = [(c.variation_id, c.allele_id, c.sgc_id) for c in conditions]
    assert len(keys) == len(set(keys))


def test_summary_columns_agree_with_the_condition_table(variants: Any, conditions: Any) -> None:
    for variant in variants:
        own = [
            c
            for c in conditions
            if (c.variation_id, c.allele_id) == (variant.variation_id, variant.allele_id)
        ]
        assert "|".join(sorted({c.moi_title for c in own})) == variant.mode_of_inheritance
        assert "|".join(c.sgc_id for c in own) == variant.inheritance_source


def test_a_variant_with_several_modes_has_them_paired_with_conditions(
    variants: Any, conditions: Any
) -> None:
    mixed = [v for v in variants if "|" in v.mode_of_inheritance]
    assert mixed, "expected at least one variant with more than one mode"
    for variant in mixed:
        own = [c for c in conditions if c.variation_id == variant.variation_id]
        pairs = {(c.disease_curie, c.moi_title) for c in own}
        assert {mode for _, mode in pairs} == set(variant.mode_of_inheritance.split("|"))


def test_rules_that_do_not_join_inheritance_have_no_mode(
    variants: Any, conditions: Any, selection: dict[str, Any]
) -> None:
    assert selection["rules"]["pharmacogenomic"]["join_inheritance"] is False
    assert selection["rules"]["disease"]["join_inheritance"] is True
    joined = {v.variation_id for v in variants if v.mode_of_inheritance}
    for variant in variants:
        if not selection["rules"][variant.selection_rule]["join_inheritance"]:
            assert variant.mode_of_inheritance == ""
            assert variant.inheritance_source == ""
    assert {c.variation_id for c in conditions} == joined


def test_provenance_covers_the_condition_table(
    provenance: dict[str, Any], conditions: Any, repo_root: Path
) -> None:
    path = repo_root / "data" / "variant_conditions.csv"
    assert provenance["conditions"]["path"] == "data/variant_conditions.csv"
    assert provenance["conditions"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert provenance["conditions"]["row_count"] == len(conditions)
    assert tuple(provenance["conditions"]["columns"]) == ALLOWED_CONDITION_COLUMNS
    recorded = [
        (
            row["variation_id"],
            item["sgc_id"],
            item["version_number"],
            item["gene_curie"],
            item["disease_curie"],
            item["disease_title"],
            item["moi_title"],
            item["classification_title"],
            item["submitter_title"],
        )
        for row in provenance["rows"]
        for item in row["inheritance_records"]
    ]
    assert recorded == [
        (
            c.variation_id,
            c.sgc_id,
            c.version_number,
            c.hgnc_id,
            c.disease_curie,
            c.disease_title,
            c.moi_title,
            c.classification_title,
            c.submitter_title,
        )
        for c in conditions
    ]


# --- Criterion 1 and 2: provenance record ----------------------------------


def test_provenance_names_both_sources(provenance: dict[str, Any]) -> None:
    for name in ("clinvar", "gencc"):
        source = provenance["sources"][name]
        assert source["url"].startswith("https://")
        assert SHA256.match(source["sha256"])
        assert source["bytes"] > 0
        assert source["last_modified"], f"{name}: release date is missing"
        assert source["retrieved_at"], f"{name}: retrieval time is missing"


def test_provenance_matches_the_committed_files(
    provenance: dict[str, Any], csv_path: Path, repo_root: Path, variants: Any
) -> None:
    config = repo_root / provenance["selection_config"]["path"]
    assert (
        provenance["selection_config"]["sha256"] == hashlib.sha256(config.read_bytes()).hexdigest()
    ), "the selection config changed after the catalogue was built"
    assert provenance["catalogue"]["sha256"] == hashlib.sha256(csv_path.read_bytes()).hexdigest()
    assert provenance["catalogue"]["row_count"] == len(variants) == len(provenance["rows"])
    assert tuple(provenance["catalogue"]["columns"]) == ALLOWED_COLUMNS


def test_every_row_is_tied_to_its_source_line(
    catalogue_module: Any, provenance: dict[str, Any], variants: Any
) -> None:
    for variant, record in zip(variants, provenance["rows"], strict=True):
        assert record["variation_id"] == variant.variation_id
        assert record["allele_id"] == variant.allele_id
        assert SHA256.match(record["source_line_sha256"])
        # The committed row is still the row the build wrote from that line.
        assert record["catalogue_row_sha256"] == catalogue_module.row_sha256(variant)
        sources = [item["sgc_id"] for item in record["inheritance_records"]]
        assert "|".join(sources) == variant.inheritance_source
        for item in record["inheritance_records"]:
            assert SHA256.match(item["source_record_sha256"])
    hashes = [record["source_line_sha256"] for record in provenance["rows"]]
    assert len(hashes) == len(set(hashes))


def test_sources_register_records_release_and_checksum(
    provenance: dict[str, Any], repo_root: Path
) -> None:
    register = (repo_root / "data" / "SOURCES.md").read_text(encoding="utf-8")
    for name in ("clinvar", "gencc"):
        source = provenance["sources"][name]
        assert source["sha256"] in register, f"{name}: checksum is not in data/SOURCES.md"
        assert source["url"] in register, f"{name}: URL is not in data/SOURCES.md"
        assert source["last_modified"] in register, f"{name}: release date is not recorded"
        assert source["retrieved_at"][:10] in register, f"{name}: retrieval date is not recorded"
