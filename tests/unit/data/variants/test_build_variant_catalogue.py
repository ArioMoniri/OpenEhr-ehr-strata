"""Offline tests of the catalogue build (issue 11).

The selection and the inheritance join are exercised on small source files
written here. Everything in them is made up and says so: gene symbols are
``GENE1`` .. ``GENE9``, every name, condition and identifier carries a
``SYNTHETIC`` prefix or a 999 number range. Only the column headers are the
real ones, copied from the ClinVar and GenCC files of 2026-12-13, because the
build reads columns by name.
"""

from __future__ import annotations

import csv
import gzip
import importlib
import importlib.util
import io
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "build_variant_catalogue.py"

CLINVAR_HEADER = (
    "#AlleleID\tType\tName\tGeneID\tGeneSymbol\tHGNC_ID\tClinicalSignificance\tClinSigSimple\t"
    "LastEvaluated\tRS# (dbSNP)\tnsv/esv (dbVar)\tRCVaccession\tPhenotypeIDS\tPhenotypeList\t"
    "Origin\tOriginSimple\tAssembly\tChromosomeAccession\tChromosome\tStart\tStop\t"
    "ReferenceAllele\tAlternateAllele\tCytogenetic\tReviewStatus\tNumberSubmitters\tGuidelines\t"
    "TestedInGTR\tOtherIDs\tSubmitterCategories\tVariationID\tPositionVCF\tReferenceAlleleVCF\t"
    "AlternateAlleleVCF\tSomaticClinicalImpact\tSomaticClinicalImpactLastEvaluated\t"
    "ReviewStatusClinicalImpact\tOncogenicity\tOncogenicityLastEvaluated\t"
    "ReviewStatusOncogenicity\tSCVsForAggregateGermlineClassification\t"
    "SCVsForAggregateSomaticClinicalImpact\tSCVsForAggregateOncogenicityClassification"
)

GENCC_HEADER = [
    "sgc_id",
    "version_number",
    "gene_curie",
    "gene_symbol",
    "disease_curie",
    "disease_title",
    "disease_original_curie",
    "disease_original_title",
    "classification_curie",
    "classification_title",
    "moi_curie",
    "moi_title",
    "submitter_curie",
    "submitter_title",
    "submitted_as_hgnc_id",
    "submitted_as_hgnc_symbol",
    "submitted_as_disease_id",
    "submitted_as_disease_name",
    "submitted_as_moi_id",
    "submitted_as_moi_name",
    "submitted_as_submitter_id",
    "submitted_as_submitter_name",
    "submitted_as_classification_id",
    "submitted_as_classification_name",
    "submitted_as_date",
    "submitted_as_public_report_url",
    "submitted_as_notes",
    "submitted_as_pmids",
    "submitted_as_assertion_criteria_url",
    "submitted_as_submission_id",
    "submitted_run_date",
]

STRONG_REVIEW = "criteria provided, multiple submitters, no conflicts"
EXPERT_PANEL = "reviewed by expert panel"

CONFIG = f"""
[sources.clinvar]
url = "https://synthetic.invalid/variant_summary.txt.gz"

[sources.gencc]
url = "https://synthetic.invalid/gencc-submissions.tsv"

[clinvar]
assembly = "GRCh38"
origin_simple = ["germline"]

[rules.disease]
genes = ["GENE1", "GENE2", "GENE3"]
clinical_significance = ["Pathogenic", "Pathogenic/Likely pathogenic"]
review_status = ["{STRONG_REVIEW}", "{EXPERT_PANEL}"]
per_gene = 3
join_inheritance = true

[rules.pharmacogenomic]
genes = ["GENE9"]
clinical_significance = ["drug response"]
review_status = ["{EXPERT_PANEL}"]
per_gene = 2
join_inheritance = false

[inheritance]
classification_title = ["Definitive", "Strong"]
"""


def clinvar_line(variation_id: int, gene: str = "GENE1", **overrides: str) -> str:
    """Return one made-up ``variant_summary`` line."""
    number = gene.removeprefix("GENE")
    fields = {
        "#AlleleID": str(990000 + variation_id),
        "Type": "single nucleotide variant",
        "Name": f"SYNTHETIC_NM_999{number}.1({gene}):c.{variation_id}A>G",
        "GeneID": f"99990{number}",
        "GeneSymbol": gene,
        "HGNC_ID": f"HGNC:9990{number}",
        "ClinicalSignificance": "Pathogenic",
        "ClinSigSimple": "1",
        "LastEvaluated": "Jan 01, 2026",
        "RS# (dbSNP)": "-1",
        "nsv/esv (dbVar)": "-",
        "RCVaccession": f"RCV999{variation_id:06d}",
        "PhenotypeIDS": f"MONDO:MONDO:999000{number},MedGen:SYNTHETIC{number}",
        "PhenotypeList": f"SYNTHETIC condition {number}",
        "Origin": "germline",
        "OriginSimple": "germline",
        "Assembly": "GRCh38",
        "ChromosomeAccession": "SYNTHETIC_NC_999999.1",
        "Chromosome": "1",
        "Start": str(1000 + variation_id),
        "Stop": str(1000 + variation_id),
        "ReferenceAllele": "na",
        "AlternateAllele": "na",
        "Cytogenetic": "1p99",
        "ReviewStatus": STRONG_REVIEW,
        "NumberSubmitters": "2",
        "Guidelines": "-",
        "TestedInGTR": "N",
        "OtherIDs": "-",
        "SubmitterCategories": "2",
        "VariationID": str(variation_id),
        "PositionVCF": str(1000 + variation_id),
        "ReferenceAlleleVCF": "A",
        "AlternateAlleleVCF": "G",
    }
    unknown = set(overrides) - set(fields)
    assert not unknown, unknown
    fields.update(overrides)
    columns = CLINVAR_HEADER.split("\t")
    return "\t".join(fields.get(column, "-") for column in columns)


def gencc_record(sgc_id: str, gene: str, disease: str, moi: str, **overrides: str) -> list[str]:
    """Return one made-up GenCC submission."""
    number = gene.removeprefix("GENE")
    fields = dict.fromkeys(GENCC_HEADER, "")
    fields.update(
        sgc_id=sgc_id,
        version_number="1",
        gene_curie=f"HGNC:9990{number}",
        gene_symbol=gene,
        disease_curie=disease,
        disease_title=f"SYNTHETIC disease {disease.removeprefix('MONDO:')}",
        classification_title="Definitive",
        moi_title=moi,
        submitter_title=f"SYNTHETIC submitter {sgc_id[-1]}",
    )
    fields.update(overrides)
    return [fields[column] for column in GENCC_HEADER]


CLINVAR_LINES = [
    # GENE1: five rows qualify; the three lowest VariationIDs (numeric order) win.
    clinvar_line(2000),
    clinvar_line(100),
    clinvar_line(9),
    clinvar_line(10, ClinicalSignificance="Pathogenic/Likely pathogenic"),
    clinvar_line(3000),
    # GENE1: rows that must be left out, each for one reason, all with low IDs.
    clinvar_line(1, Assembly="GRCh37"),
    clinvar_line(2, OriginSimple="somatic"),
    clinvar_line(3, ClinicalSignificance="Likely pathogenic"),
    clinvar_line(4, ClinicalSignificance="Pathogenic; drug response"),
    clinvar_line(5, ReviewStatus="criteria provided, single submitter"),
    clinvar_line(6, GeneSymbol="GENE1;GENE2"),
    clinvar_line(7, ClinicalSignificance="drug response", ReviewStatus=EXPERT_PANEL),
    clinvar_line(8, VariationID="clinvar:8"),
    # GENE2: two conditions with different modes in GenCC.
    clinvar_line(
        21,
        "GENE2",
        PhenotypeIDS="MONDO:MONDO:9990002,MedGen:SYNTHETIC2|MedGen:SYNTHETIC0;MONDO:MONDO:9990022",
        PhenotypeList="SYNTHETIC condition 2|SYNTHETIC other;SYNTHETIC condition 22",
        ReviewStatus=EXPERT_PANEL,
    ),
    # GENE3: no GenCC record for its condition.
    clinvar_line(31, "GENE3"),
    # GENE4: not in any gene list.
    clinvar_line(41, "GENE4"),
    # GENE9: pharmacogenomic. GenCC has a disease record for it, which the
    # rule must not join.
    clinvar_line(
        92,
        "GENE9",
        ClinicalSignificance="drug response",
        ReviewStatus=EXPERT_PANEL,
        PhenotypeList="SYNTHETIC drug response - Toxicity|SYNTHETIC condition 9",
        PhenotypeIDS="MedGen:SYNTHETIC9|MONDO:MONDO:9990009",
    ),
    clinvar_line(
        91,
        "GENE9",
        ClinicalSignificance="drug response",
        ReviewStatus="no assertion criteria provided",
    ),
    clinvar_line(93, "GENE9", ClinicalSignificance="Pathogenic", ReviewStatus=EXPERT_PANEL),
]

GENCC_RECORDS = [
    gencc_record("SGC-999001", "GENE1", "MONDO:9990001", "Autosomal dominant"),
    # Same gene and disease, second submitter, same mode: listed once.
    gencc_record(
        "SGC-999002",
        "GENE1",
        "MONDO:9990001",
        "Autosomal dominant",
        classification_title="Strong",
        submitted_as_notes='SYNTHETIC note with "quotes"\nand a second line\tand a tab',
    ),
    # Too weak a classification: ignored.
    gencc_record(
        "SGC-999003",
        "GENE1",
        "MONDO:9990001",
        "Autosomal recessive",
        classification_title="Limited",
    ),
    gencc_record("SGC-999004", "GENE2", "MONDO:9990022", "Autosomal recessive"),
    gencc_record("SGC-999005", "GENE2", "MONDO:9990002", "Autosomal dominant"),
    # Right disease, wrong gene: ignored.
    gencc_record("SGC-999006", "GENE5", "MONDO:9990003", "X-linked"),
    # Right gene, another disease: ignored.
    gencc_record("SGC-999007", "GENE3", "MONDO:9990099", "X-linked"),
    # Gene and disease of the pharmacogenomic row.
    gencc_record("SGC-999008", "GENE9", "MONDO:9990009", "Autosomal recessive"),
    # Gene of variant 21 with a disease ClinVar does not list for it, and a
    # disease of variant 21 with another gene: neither is joined.
    gencc_record("SGC-999009", "GENE2", "MONDO:9990077", "X-linked"),
    gencc_record("SGC-999010", "GENE5", "MONDO:9990022", "X-linked"),
]


@pytest.fixture(scope="module")
def script() -> ModuleType:
    assert SCRIPT.is_file(), "scripts/build_variant_catalogue.py is missing"
    spec = importlib.util.spec_from_file_location("build_variant_catalogue", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_sources(
    directory: Path, clinvar_lines: list[str], gencc_records: list[list[str]]
) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    clinvar = directory / "variant_summary.txt.gz"
    with gzip.open(clinvar, "wb") as handle:
        handle.write(("\n".join([CLINVAR_HEADER, *clinvar_lines]) + "\n").encode("utf-8"))
    gencc = directory / "gencc-submissions.tsv"
    with gencc.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(GENCC_HEADER)
        writer.writerows(gencc_records)
    config = directory / "variant_selection.toml"
    config.write_text(CONFIG, encoding="utf-8")
    return {"clinvar": clinvar, "gencc": gencc, "config": config}


@pytest.fixture
def sources(tmp_path: Path) -> dict[str, Path]:
    return write_sources(tmp_path, CLINVAR_LINES, GENCC_RECORDS)


def build(script: ModuleType, sources: dict[str, Path], out: Path, **kwargs: Any) -> Any:
    out.mkdir(parents=True, exist_ok=True)
    arguments: dict[str, Any] = {
        "clinvar_path": sources["clinvar"],
        "gencc_path": sources["gencc"],
        "config_path": sources["config"],
        "catalogue_paths": [out / "variant_catalogue.csv"],
        "conditions_paths": [out / "variant_conditions.csv"],
        "provenance_path": out / "variant_catalogue.provenance.json",
    }
    arguments.update(kwargs)
    return script.build_catalogue(**arguments)


def load(out: Path) -> tuple[Any, ...]:
    catalogue = importlib.import_module("ehr_strata.data.variants.catalogue")
    loaded: tuple[Any, ...] = catalogue.load_catalogue(out / "variant_catalogue.csv")
    return loaded


def load_conditions(out: Path) -> tuple[Any, ...]:
    catalogue = importlib.import_module("ehr_strata.data.variants.catalogue")
    loaded: tuple[Any, ...] = catalogue.load_conditions(out / "variant_conditions.csv")
    return loaded


# --- Selection -------------------------------------------------------------


def test_selects_the_first_n_per_gene_by_numeric_variation_id(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    build(script, sources, tmp_path / "out")
    rows = load(tmp_path / "out")
    assert [(v.selection_rule, v.gene_symbol, v.variation_id) for v in rows] == [
        ("disease", "GENE1", 9),
        ("disease", "GENE1", 10),
        ("disease", "GENE1", 100),
        ("disease", "GENE2", 21),
        ("disease", "GENE3", 31),
        ("pharmacogenomic", "GENE9", 92),
    ]


def test_values_are_copied_verbatim_from_the_source_line(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    build(script, sources, tmp_path / "out")
    by_id = {v.variation_id: v for v in load(tmp_path / "out")}
    pgx = by_id[92]
    assert pgx.name == "SYNTHETIC_NM_9999.1(GENE9):c.92A>G"
    assert pgx.clinical_significance == "drug response"
    assert pgx.review_status == EXPERT_PANEL
    assert pgx.phenotype_list == "SYNTHETIC drug response - Toxicity|SYNTHETIC condition 9"
    assert pgx.phenotype_ids == "MedGen:SYNTHETIC9|MONDO:MONDO:9990009"
    assert pgx.rcv_accessions == "RCV999000092"
    assert pgx.allele_id == 990092
    assert pgx.hgnc_id == "HGNC:99909"
    assert pgx.variant_type == "single nucleotide variant"
    assert pgx.last_evaluated == "Jan 01, 2026"
    assert pgx.assembly == "GRCh38"
    assert pgx.chromosome_accession == "SYNTHETIC_NC_999999.1"
    assert (pgx.chromosome, pgx.start, pgx.stop, pgx.position_vcf) == ("1", 1092, 1092, 1092)
    assert (pgx.reference_allele_vcf, pgx.alternate_allele_vcf) == ("A", "G")
    assert by_id[10].clinical_significance == "Pathogenic/Likely pathogenic"


def test_a_missing_source_column_stops_the_build(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    broken = tmp_path / "broken.txt"
    header = CLINVAR_HEADER.replace("ReviewStatus\t", "ReviewState\t")
    broken.write_text("\n".join([header, *CLINVAR_LINES]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ReviewStatus"):
        build(script, {**sources, "clinvar": broken}, tmp_path / "out")


def test_a_line_with_the_wrong_number_of_fields_stops_the_build(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    broken = tmp_path / "broken.txt"
    lines = [CLINVAR_HEADER, *CLINVAR_LINES, clinvar_line(50) + "\textra"]
    broken.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="fields"):
        build(script, {**sources, "clinvar": broken}, tmp_path / "out")


def test_plain_and_gzipped_sources_give_the_same_catalogue(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    plain = tmp_path / "variant_summary.txt"
    plain.write_bytes(gzip.decompress(sources["clinvar"].read_bytes()))
    build(script, sources, tmp_path / "a")
    build(script, {**sources, "clinvar": plain}, tmp_path / "b")
    first = (tmp_path / "a" / "variant_catalogue.csv").read_bytes()
    assert first == (tmp_path / "b" / "variant_catalogue.csv").read_bytes()


# --- Inheritance join ------------------------------------------------------


def test_mode_of_inheritance_comes_from_gencc_by_gene_and_disease(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    build(script, sources, tmp_path / "out")
    by_id = {v.variation_id: v for v in load(tmp_path / "out")}
    assert by_id[9].mode_of_inheritance == "Autosomal dominant"
    assert by_id[9].inheritance_source == "SGC-999001|SGC-999002"
    assert by_id[21].mode_of_inheritance == "Autosomal dominant|Autosomal recessive"
    assert by_id[21].inheritance_source == "SGC-999004|SGC-999005"
    assert by_id[31].mode_of_inheritance == ""
    assert by_id[31].inheritance_source == ""


def test_a_rule_that_does_not_join_inheritance_leaves_the_columns_empty(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    provenance = build(script, sources, tmp_path / "out")
    by_id = {v.variation_id: v for v in load(tmp_path / "out")}
    # GenCC has SGC-999008 for this gene and condition; the rule opts out.
    assert by_id[92].mode_of_inheritance == ""
    assert by_id[92].inheritance_source == ""
    assert all(c.variation_id != 92 for c in load_conditions(tmp_path / "out"))
    record = next(r for r in provenance["rows"] if r["variation_id"] == 92)
    assert record["inheritance_records"] == []


def test_each_condition_keeps_its_own_mode_of_inheritance(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    build(script, sources, tmp_path / "out")
    rows = load_conditions(tmp_path / "out")
    assert [
        (c.variation_id, c.sgc_id, c.disease_curie, c.moi_title, c.classification_title)
        for c in rows
    ] == [
        (9, "SGC-999001", "MONDO:9990001", "Autosomal dominant", "Definitive"),
        (9, "SGC-999002", "MONDO:9990001", "Autosomal dominant", "Strong"),
        (10, "SGC-999001", "MONDO:9990001", "Autosomal dominant", "Definitive"),
        (10, "SGC-999002", "MONDO:9990001", "Autosomal dominant", "Strong"),
        (100, "SGC-999001", "MONDO:9990001", "Autosomal dominant", "Definitive"),
        (100, "SGC-999002", "MONDO:9990001", "Autosomal dominant", "Strong"),
        # One variant, two conditions, two modes: the pairing is kept.
        (21, "SGC-999004", "MONDO:9990022", "Autosomal recessive", "Definitive"),
        (21, "SGC-999005", "MONDO:9990002", "Autosomal dominant", "Definitive"),
    ]
    last = rows[-1]
    assert last.allele_id == 990021
    assert last.hgnc_id == "HGNC:99902"
    assert last.disease_title == "SYNTHETIC disease 9990002"
    assert last.submitter_title == "SYNTHETIC submitter 5"
    assert last.version_number == "1"


def test_provenance_names_the_condition_of_every_inheritance_record(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    import hashlib

    provenance = build(script, sources, tmp_path / "out")
    record = next(r for r in provenance["rows"] if r["variation_id"] == 21)
    assert [
        {k: v for k, v in item.items() if k != "source_record_sha256"}
        for item in record["inheritance_records"]
    ] == [
        {
            "sgc_id": "SGC-999004",
            "version_number": "1",
            "gene_curie": "HGNC:99902",
            "disease_curie": "MONDO:9990022",
            "disease_title": "SYNTHETIC disease 9990022",
            "moi_title": "Autosomal recessive",
            "classification_title": "Definitive",
            "submitter_title": "SYNTHETIC submitter 4",
        },
        {
            "sgc_id": "SGC-999005",
            "version_number": "1",
            "gene_curie": "HGNC:99902",
            "disease_curie": "MONDO:9990002",
            "disease_title": "SYNTHETIC disease 9990002",
            "moi_title": "Autosomal dominant",
            "classification_title": "Definitive",
            "submitter_title": "SYNTHETIC submitter 5",
        },
    ]
    conditions = (tmp_path / "out" / "variant_conditions.csv").read_bytes()
    assert provenance["conditions"]["sha256"] == hashlib.sha256(conditions).hexdigest()
    assert provenance["conditions"]["row_count"] == 8
    assert provenance["conditions"]["path"] == "variant_conditions.csv"


def test_without_gencc_the_inheritance_columns_stay_empty(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    provenance = build(script, sources, tmp_path / "out", gencc_path=None)
    rows = load(tmp_path / "out")
    assert len(rows) == 6
    assert all(v.mode_of_inheritance == "" and v.inheritance_source == "" for v in rows)
    assert load_conditions(tmp_path / "out") == ()
    assert provenance["sources"]["gencc"] is None


# --- Provenance ------------------------------------------------------------


def test_provenance_records_hashes_of_the_exact_source_lines(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    import hashlib

    returned = build(
        script,
        sources,
        tmp_path / "out",
        source_metadata={
            "clinvar": {"last_modified": "SYNTHETIC date", "retrieved_at": "2026-01-01T00:00:00Z"},
        },
    )
    written = json.loads(
        (tmp_path / "out" / "variant_catalogue.provenance.json").read_text(encoding="utf-8")
    )
    assert written == returned
    by_id = {record["variation_id"]: record for record in written["rows"]}
    expected = hashlib.sha256(clinvar_line(9).encode("utf-8")).hexdigest()
    assert by_id[9]["source_line_sha256"] == expected
    assert by_id[9]["selection_rule"] == "disease"
    assert [item["sgc_id"] for item in by_id[9]["inheritance_records"]] == [
        "SGC-999001",
        "SGC-999002",
    ]
    clinvar = written["sources"]["clinvar"]
    assert clinvar["sha256"] == hashlib.sha256(sources["clinvar"].read_bytes()).hexdigest()
    assert clinvar["bytes"] == sources["clinvar"].stat().st_size
    assert clinvar["url"] == "https://synthetic.invalid/variant_summary.txt.gz"
    assert clinvar["last_modified"] == "SYNTHETIC date"
    assert clinvar["retrieved_at"] == "2026-01-01T00:00:00Z"
    assert written["sources"]["gencc"]["sha256"] == (
        hashlib.sha256(sources["gencc"].read_bytes()).hexdigest()
    )
    assert written["selection_config"]["sha256"] == (
        hashlib.sha256(sources["config"].read_bytes()).hexdigest()
    )
    assert written["catalogue"]["row_count"] == 6


def test_the_build_is_deterministic(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    build(script, sources, tmp_path / "a")
    build(script, sources, tmp_path / "b")
    for name in (
        "variant_catalogue.csv",
        "variant_conditions.csv",
        "variant_catalogue.provenance.json",
    ):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


def test_every_catalogue_path_gets_the_same_bytes(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    paths = [out / "variant_catalogue.csv", out / "package" / "variant_catalogue.csv"]
    (out / "package").mkdir(parents=True)
    conditions = [out / "variant_conditions.csv", out / "package" / "variant_conditions.csv"]
    build(script, sources, out, catalogue_paths=paths, conditions_paths=conditions)
    assert paths[0].read_bytes() == paths[1].read_bytes()
    assert conditions[0].read_bytes() == conditions[1].read_bytes()
    assert conditions[0].stat().st_size > 0


# --- Verification against the sources --------------------------------------


def verify(script: ModuleType, sources: dict[str, Path], out: Path) -> list[str]:
    problems: list[str] = script.verify_against_sources(
        catalogue_path=out / "variant_catalogue.csv",
        conditions_path=out / "variant_conditions.csv",
        provenance_path=out / "variant_catalogue.provenance.json",
        clinvar_path=sources["clinvar"],
        gencc_path=sources["gencc"],
    )
    return problems


def test_verification_passes_on_an_untouched_build(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    build(script, sources, tmp_path / "out")
    assert verify(script, sources, tmp_path / "out") == []


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        ("SYNTHETIC_NM_9999.1(GENE9):c.92A>G", "SYNTHETIC_NM_9999.1(GENE9):c.92A>T"),
        ("RCV999000021", "RCV999000022"),
        ("Autosomal dominant|Autosomal recessive", "Autosomal dominant"),
    ],
)
def test_verification_reports_a_value_that_is_not_in_the_source(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path, original: str, replacement: str
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    path = out / "variant_catalogue.csv"
    text = path.read_text(encoding="utf-8")
    assert original in text
    path.write_text(text.replace(original, replacement), encoding="utf-8")
    assert verify(script, sources, out)


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        # Swap the modes of the two conditions of one variant: the summary
        # column of the catalogue would not notice.
        (
            "MONDO:9990022,SYNTHETIC disease 9990022,,Autosomal recessive",
            "MONDO:9990022,SYNTHETIC disease 9990022,,Autosomal dominant",
        ),
        ("SYNTHETIC disease 9990002", "SYNTHETIC disease 9990003"),
        ("SYNTHETIC submitter 5", "SYNTHETIC submitter 6"),
        ("21,990021,HGNC:99902,MONDO:9990002", "21,990021,HGNC:99902,MONDO:9990001"),
    ],
)
def test_verification_reports_a_condition_value_that_is_not_in_gencc(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path, original: str, replacement: str
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    path = out / "variant_conditions.csv"
    text = path.read_text(encoding="utf-8")
    assert original in text
    path.write_text(text.replace(original, replacement), encoding="utf-8")
    assert verify(script, sources, out)


def test_verification_reports_a_missing_condition_row(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    path = out / "variant_conditions.csv"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(lines[:-1]), encoding="utf-8")
    assert verify(script, sources, out)


def test_verification_reports_a_source_line_that_is_gone(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    other = tmp_path / "other.txt"
    kept = [line for line in CLINVAR_LINES if line != clinvar_line(9)]
    other.write_text("\n".join([CLINVAR_HEADER, *kept]) + "\n", encoding="utf-8")
    problems = verify(script, {**sources, "clinvar": other}, out)
    assert "VariationID 9: its source line is not in the ClinVar file" in problems
    assert not any(problem.startswith("VariationID 10:") for problem in problems)


def test_edge_whitespace_and_unusual_characters_are_kept(
    script: ModuleType, tmp_path: Path
) -> None:
    name = " SYNTHETIC name with edge spaces "
    phenotypes = "SYNTHETIC condition\u00a0with a no-break space and a line separator\u2028 "
    title = " SYNTHETIC disease with edge spaces "
    sources = write_sources(
        tmp_path / "sources",
        [clinvar_line(9, Name=name, PhenotypeList=phenotypes)],
        [
            gencc_record(
                "SGC-999001", "GENE1", "MONDO:9990001", "Autosomal dominant", disease_title=title
            )
        ],
    )
    out = tmp_path / "out"
    build(script, sources, out)
    (variant,) = load(out)
    assert variant.name == name
    assert variant.phenotype_list == phenotypes
    (condition,) = load_conditions(out)
    assert condition.disease_title == title
    assert verify(script, sources, out) == []


# --- Verification: each check on its own -----------------------------------


def rewrite_keeping_the_hashes_consistent(
    out: Path, file_name: str, variation_id: int, column: str, value: str
) -> None:
    """Change one value and update every recorded hash of the files themselves.

    Afterwards the catalogue, the table and the provenance record agree with
    each other, so only a comparison with the source files can find the change.
    """
    import hashlib

    catalogue = importlib.import_module("ehr_strata.data.variants.catalogue")
    path = out / file_name
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    position = rows[0].index(column)
    changed = 0
    for row in rows[1:]:
        if row[0] == str(variation_id):
            row[position] = value
            changed += 1
    assert changed == 1, "the helper changes exactly one row"
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)

    provenance_path = out / "variant_catalogue.provenance.json"
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    section = "catalogue" if file_name == "variant_catalogue.csv" else "conditions"
    provenance[section]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    variants = catalogue.load_catalogue(out / "variant_catalogue.csv")
    for variant, record in zip(variants, provenance["rows"], strict=True):
        record["catalogue_row_sha256"] = catalogue.row_sha256(variant)
    provenance_path.write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("variation_id", "column", "source", "value"),
    [
        (92, "name", "Name", "SYNTHETIC_NM_9999.1(GENE9):c.92A>T"),
        (92, "rcv_accessions", "RCVaccession", "RCV999000093"),
        (92, "allele_id", "AlleleID", "990092"[::-1]),
        (21, "clinical_significance", "ClinicalSignificance", "Pathogenic/Likely pathogenic"),
        (21, "review_status", "ReviewStatus", STRONG_REVIEW),
        (21, "phenotype_list", "PhenotypeList", "SYNTHETIC condition 2"),
        (31, "start", "Start", "1"),
        (31, "reference_allele_vcf", "ReferenceAlleleVCF", "C"),
        (31, "name", "Name", "SYNTHETIC_NM_9993.1(GENE3):c.31A>G "),
    ],
)
def test_a_copied_value_is_compared_with_its_source_field(
    script: ModuleType,
    sources: dict[str, Path],
    tmp_path: Path,
    variation_id: int,
    column: str,
    source: str,
    value: str,
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    rewrite_keeping_the_hashes_consistent(out, "variant_catalogue.csv", variation_id, column, value)
    problems = verify(script, sources, out)
    if column == "allele_id":
        # The line is still found by its hash; the value is what differs.
        assert f"VariationID 92: {column} is not the {source} value of its source line" in problems
    else:
        assert problems == [
            f"VariationID {variation_id}: {column} is not the {source} value of its source line"
        ]


@pytest.mark.parametrize(
    ("column", "source", "value"),
    [
        ("moi_title", "moi_title", "Autosomal dominant"),
        ("disease_title", "disease_title", "SYNTHETIC disease 9990022 "),
        ("submitter_title", "submitter_title", "SYNTHETIC submitter 9"),
        ("classification_title", "classification_title", "Strong"),
        ("version_number", "version_number", "2"),
    ],
)
def test_a_condition_value_is_compared_with_its_gencc_field(
    script: ModuleType,
    sources: dict[str, Path],
    tmp_path: Path,
    column: str,
    source: str,
    value: str,
) -> None:
    # Variant 31 has no condition rows, so use a build with one row for 21.
    kept = [record for record in GENCC_RECORDS if record[0] != "SGC-999005"]
    sources = write_sources(tmp_path / "one", CLINVAR_LINES, kept)
    out = tmp_path / "out"
    build(script, sources, out)
    rewrite_keeping_the_hashes_consistent(out, "variant_conditions.csv", 21, column, value)
    problems = verify(script, sources, out)
    expected = (
        f"VariationID 21, condition row SGC-999004: {column} is not the {source} "
        "value of its record"
    )
    assert expected in problems
    others = [p for p in problems if p != expected]
    # Changing the mode also changes what the summary column should say.
    assert all("inheritance columns" in p for p in others)
    assert bool(others) == (column == "moi_title")


def test_a_provenance_field_is_compared_with_its_gencc_record(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    path = out / "variant_catalogue.provenance.json"
    provenance = json.loads(path.read_text(encoding="utf-8"))
    record = next(r for r in provenance["rows"] if r["variation_id"] == 21)
    record["inheritance_records"][0]["disease_title"] = "SYNTHETIC disease 9990023"
    path.write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    assert verify(script, sources, out) == [
        "VariationID 21, condition row SGC-999004: provenance disease_title is not the "
        "value of its record"
    ]


@pytest.mark.parametrize(
    "sgc_id",
    [
        "SGC-999007",  # another gene and another disease
        "SGC-999009",  # the right gene, a disease the variant does not have
        "SGC-999010",  # a disease of the variant, another gene
    ],
)
def test_a_real_gencc_record_of_another_gene_or_disease_is_reported(
    script: ModuleType, tmp_path: Path, sgc_id: str
) -> None:
    import hashlib

    kept = [record for record in GENCC_RECORDS if record[0] != "SGC-999005"]
    sources = write_sources(tmp_path / "one", CLINVAR_LINES, kept)
    out = tmp_path / "out"
    build(script, sources, out)
    # Point the only condition row of variant 21 at a record that exists in
    # the file but does not belong to the variant, and make every file agree.
    other = next(r for r in script.read_gencc(sources["gencc"]) if r.fields["sgc_id"] == sgc_id)
    catalogue = importlib.import_module("ehr_strata.data.variants.catalogue")
    for column, source in catalogue.GENCC_SOURCE_COLUMNS.items():
        rewrite_keeping_the_hashes_consistent(
            out, "variant_conditions.csv", 21, column, other.fields[source]
        )
    rewrite_keeping_the_hashes_consistent(
        out, "variant_catalogue.csv", 21, "mode_of_inheritance", "X-linked"
    )
    rewrite_keeping_the_hashes_consistent(
        out, "variant_catalogue.csv", 21, "inheritance_source", sgc_id
    )
    path = out / "variant_catalogue.provenance.json"
    provenance = json.loads(path.read_text(encoding="utf-8"))
    record = next(r for r in provenance["rows"] if r["variation_id"] == 21)
    (item,) = record["inheritance_records"]
    for name in item:
        item[name] = other.record_sha256 if name == "source_record_sha256" else other.fields[name]
    provenance["conditions"]["sha256"] = hashlib.sha256(
        (out / "variant_conditions.csv").read_bytes()
    ).hexdigest()
    path.write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    assert verify(script, sources, out) == [
        f"VariationID 21, condition row {sgc_id}: the GenCC record is for another gene or disease"
    ]


def test_a_row_hash_that_does_not_match_the_row_is_reported(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    path = out / "variant_catalogue.provenance.json"
    provenance = json.loads(path.read_text(encoding="utf-8"))
    rows = provenance["rows"]
    rows[0]["catalogue_row_sha256"] = rows[1]["catalogue_row_sha256"]
    path.write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    assert verify(script, sources, out) == [
        "VariationID 9: the catalogue row differs from the row that was built"
    ]


def test_a_file_changed_after_the_build_is_reported_by_its_checksum(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    for name in ("variant_catalogue.csv", "variant_conditions.csv"):
        path = out / name
        original = path.read_bytes()
        # Same rows for every reader, different bytes.
        path.write_bytes(original.replace(b"\n", b"\r\n"))
        problems = verify(script, sources, out)
        assert len(problems) == 1 and name in problems[0] and "SHA-256" in problems[0]
        path.write_bytes(original)
    assert verify(script, sources, out) == []


def test_verification_reports_a_source_file_of_another_release(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    # The same lines in a file with other bytes: every row still matches.
    plain = tmp_path / "variant_summary.txt"
    plain.write_bytes(gzip.decompress(sources["clinvar"].read_bytes()))
    problems = verify(script, {**sources, "clinvar": plain}, out)
    assert len(problems) == 1
    assert "ClinVar" in problems[0] and "SHA-256" in problems[0]

    longer = tmp_path / "gencc-longer.tsv"
    extra = "\t".join(gencc_record("SGC-999099", "GENE8", "MONDO:9990088", "X-linked"))
    longer.write_text(sources["gencc"].read_text(encoding="utf-8") + extra + "\n", "utf-8")
    problems = verify(script, {**sources, "gencc": longer}, out)
    assert len(problems) == 1
    assert "GenCC" in problems[0] and "SHA-256" in problems[0]


def test_verification_reports_a_source_file_that_is_absent(
    script: ModuleType, sources: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    build(script, sources, out)
    for name in ("clinvar", "gencc"):
        problems = verify(script, {**sources, name: tmp_path / "absent"}, out)
        assert len(problems) == 1 and "does not exist" in problems[0]
    problems = script.verify_against_sources(
        catalogue_path=out / "variant_catalogue.csv",
        conditions_path=out / "variant_conditions.csv",
        provenance_path=out / "variant_catalogue.provenance.json",
        clinvar_path=sources["clinvar"],
        gencc_path=None,
    )
    assert len(problems) == 1 and "GenCC" in problems[0]


# --- Download --------------------------------------------------------------

DOWNLOAD_CONFIG = CONFIG.replace(
    'url = "https://synthetic.invalid/variant_summary.txt.gz"',
    'url = "https://synthetic.invalid/variant_summary.txt.gz"\n'
    'md5_url = "https://synthetic.invalid/variant_summary.txt.gz.md5"',
)
CLINVAR_BODY = b"SYNTHETIC clinvar bytes " * 100_000
GENCC_BODY = b"SYNTHETIC gencc bytes"


class FakeResponse(io.BytesIO):
    """Stands in for the object ``urlopen`` returns."""

    def __init__(self, body: bytes, headers: dict[str, str], fail_after: int | None) -> None:
        super().__init__(body)
        self.headers = headers
        self._fail_after = fail_after

    def read(self, size: int | None = -1) -> bytes:
        if self._fail_after is not None and self.tell() >= self._fail_after:
            raise OSError("SYNTHETIC connection reset")
        return super().read(size)


class FakeServer:
    """Answers the three download URLs without any network."""

    def __init__(self, md5: str, fail_after: int | None = None) -> None:
        self.md5 = md5
        self.fail_after = fail_after
        self.requested: list[str] = []

    def urlopen(self, request: Any, timeout: float | None = None) -> FakeResponse:
        url = request.full_url
        self.requested.append(url)
        if url.endswith(".md5"):
            body = f"{self.md5}  /synthetic/variant_summary.txt.gz\n".encode("ascii")
            return FakeResponse(body, {}, None)
        if url.endswith("variant_summary.txt.gz"):
            headers = {"Last-Modified": "SYNTHETIC clinvar date"}
            return FakeResponse(CLINVAR_BODY, headers, self.fail_after)
        headers = {"Last-Modified": "SYNTHETIC gencc date", "ETag": '"synthetic-etag"'}
        return FakeResponse(GENCC_BODY, headers, None)


@pytest.fixture
def download_config(script: ModuleType, tmp_path: Path) -> Any:
    path = tmp_path / "download.toml"
    path.write_text(DOWNLOAD_CONFIG, encoding="utf-8")
    return script.load_selection_config(path)


def files_under(directory: Path) -> list[str]:
    return sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file())


def test_download_checks_the_published_md5_and_records_the_dates(
    script: ModuleType, download_config: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    server = FakeServer(hashlib.md5(CLINVAR_BODY, usedforsecurity=False).hexdigest())
    monkeypatch.setattr(script.urllib.request, "urlopen", server.urlopen)
    clinvar, gencc = script.download_sources(download_config, tmp_path / "dl")
    assert clinvar.read_bytes() == CLINVAR_BODY
    assert gencc.read_bytes() == GENCC_BODY
    assert files_under(tmp_path / "dl") == [
        "clinvar/variant_summary.txt.gz",
        "clinvar/variant_summary.txt.gz.meta.json",
        "gencc/gencc-submissions.tsv",
        "gencc/gencc-submissions.tsv.meta.json",
    ]
    metadata = json.loads((clinvar.parent / (clinvar.name + ".meta.json")).read_text("utf-8"))
    assert metadata["last_modified"] == "SYNTHETIC clinvar date"
    assert metadata["md5_published"] == server.md5
    assert metadata["retrieved_at"].endswith("Z")
    metadata = json.loads((gencc.parent / (gencc.name + ".meta.json")).read_text("utf-8"))
    assert metadata == {
        "last_modified": "SYNTHETIC gencc date",
        "retrieved_at": metadata["retrieved_at"],
        "etag": "synthetic-etag",
    }


def test_download_with_a_wrong_md5_leaves_no_file_behind(
    script: ModuleType, download_config: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer("0" * 32)
    monkeypatch.setattr(script.urllib.request, "urlopen", server.urlopen)
    with pytest.raises(ValueError, match="MD5"):
        script.download_sources(download_config, tmp_path / "dl")
    assert files_under(tmp_path / "dl") == []
    # The build must not go on to fetch the second source.
    assert not any("gencc" in url for url in server.requested)


def test_an_interrupted_download_leaves_no_file_behind(
    script: ModuleType, download_config: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer("0" * 32, fail_after=1 << 20)
    monkeypatch.setattr(script.urllib.request, "urlopen", server.urlopen)
    with pytest.raises(OSError, match="SYNTHETIC connection reset"):
        script.download_sources(download_config, tmp_path / "dl")
    assert files_under(tmp_path / "dl") == []


def test_download_keeps_an_earlier_file_when_the_new_one_fails(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "dl" / "file.bin"
    destination.parent.mkdir()
    destination.write_bytes(b"earlier")
    server = FakeServer("0" * 32, fail_after=1 << 20)
    monkeypatch.setattr(script.urllib.request, "urlopen", server.urlopen)
    with pytest.raises(OSError, match="SYNTHETIC connection reset"):
        script.download("https://synthetic.invalid/variant_summary.txt.gz", destination)
    assert destination.read_bytes() == b"earlier"
    assert files_under(tmp_path / "dl") == ["file.bin"]


@pytest.mark.parametrize(
    "url",
    [
        "http://synthetic.invalid/variant_summary.txt.gz",
        "ftp://synthetic.invalid/variant_summary.txt.gz",
        "file:///etc/hostname",
    ],
)
def test_download_requires_https(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    server = FakeServer("0" * 32)
    monkeypatch.setattr(script.urllib.request, "urlopen", server.urlopen)
    with pytest.raises(ValueError, match="https"):
        script.download(url, tmp_path / "file.bin")
    assert server.requested == []
    assert files_under(tmp_path) == []


def test_download_into_the_repository_is_refused(
    script: ModuleType, download_config: Any, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer("0" * 32)
    monkeypatch.setattr(script.urllib.request, "urlopen", server.urlopen)
    for directory in (repo_root / "data" / "downloads-refused", repo_root):
        with pytest.raises(ValueError, match="repository"):
            script.download_sources(download_config, directory)
    assert server.requested == []
    assert not (repo_root / "data" / "downloads-refused").exists()
