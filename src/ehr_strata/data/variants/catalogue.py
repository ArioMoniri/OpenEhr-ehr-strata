"""Typed loaders for the variant catalogue and its per-condition table.

The catalogue is a small list of variant *definitions* for the synthetic
family generator: what a variant is called, how ClinVar classifies it and for
which condition. It describes no person. It holds no genotype, no sample and
no observation of any individual.

Nothing in these files is written by hand. ``scripts/build_variant_catalogue.py``
copies each value from one line of the ClinVar ``variant_summary`` file or
from one GenCC submission record. The companion file
``data/variant_catalogue.provenance.json`` names the source files by checksum
and holds the SHA-256 of the source line or record behind every row.

Two files, each kept twice with identical bytes (under ``data/`` for readers
of the repository, and next to this module so that they are available when the
package is installed; the loaders read the copies next to this module):

* ``variant_catalogue.csv``, read by :func:`load_catalogue`: one row per
  variant.
* ``variant_conditions.csv``, read by :func:`load_conditions`: one row per
  variant and GenCC submission, giving the mode of inheritance of one
  condition. Use this table, not the summary columns of the catalogue,
  whenever the mode of inheritance matters.

Catalogue columns
-----------------
The first twenty columns are copied unchanged from the ClinVar column named in
:data:`CLINVAR_SOURCE_COLUMNS`. Missing values keep ClinVar's own markers
(``-`` or ``na``).

``variation_id``
    ClinVar ``VariationID``.
``allele_id``
    ClinVar ``AlleleID``. ``variant_summary`` has one line per allele and
    assembly.
``rcv_accessions``
    ``RCVaccession``: the RCV accessions that report the variant, separated
    by ``|``. The file has no VCV column, so none is recorded.
``gene_symbol``, ``hgnc_id``
    ``GeneSymbol`` and ``HGNC_ID``.
``name``
    ``Name``: ClinVar's preferred name for the allele, usually an HGVS
    expression with the gene and the protein change in brackets.
``variant_type``
    ``Type``, for example ``single nucleotide variant``. The value is
    ClinVar's label and is not a statement about mechanism: the two rows
    typed ``Microsatellite`` in the release of 2026-12-09 are deletions of
    two and three bases (see their VCF alleles), not repeat expansions.
``clinical_significance``, ``review_status``, ``last_evaluated``
    ``ClinicalSignificance``, ``ReviewStatus`` and ``LastEvaluated`` of the
    aggregate germline classification.
``phenotype_list``, ``phenotype_ids``
    ``PhenotypeList`` and ``PhenotypeIDS``: condition names and identifiers
    as submitted to ClinVar. ``|`` separates the RCV records, ``;`` the
    conditions of one record and ``,`` the identifiers of one condition.
    Do not pick a condition from ``phenotype_list`` by position. The list
    mixes real condition names with placeholders (``not provided``,
    ``not specified``, ``See cases``, counts such as ``9 conditions``) and
    with unrelated conditions a submitter happened to report. It also holds
    OMIM numbers and names in OMIM's style, which have their own terms (see
    ``data/SOURCES.md``). For a disease variant take the condition and its
    name from :func:`load_conditions` (MONDO identifier and GenCC title).
    For a drug-response row the drug is usually named in ``phenotype_list``
    (for example ``... response - Toxicity``), but not on every row: some
    name only a metaboliser phenotype.
``assembly``, ``chromosome_accession``, ``chromosome``, ``start``, ``stop``
    ``Assembly``, ``ChromosomeAccession``, ``Chromosome``, ``Start`` and
    ``Stop`` (right-shifted location).
``position_vcf``, ``reference_allele_vcf``, ``alternate_allele_vcf``
    ``PositionVCF``, ``ReferenceAlleleVCF`` and ``AlternateAlleleVCF``
    (left-shifted, as in VCF). The plain ``ReferenceAllele`` and
    ``AlternateAllele`` columns held only ``na`` or ``-`` for the selected
    genes in the release of 2026-12-09 and are not copied.
``selection_rule``
    The rule in ``config/variant_selection.toml`` that selected the row
    (``disease`` or ``pharmacogenomic``).
``mode_of_inheritance``
    A summary only: the distinct ``moi_title`` values of the variant's rows
    in the per-condition table, sorted and joined by ``|``. When it lists
    more than one mode they may belong to different conditions, so it cannot
    say how any one condition is inherited. Empty when GenCC has no matching
    submission, and for rules with ``join_inheritance = false``
    (pharmacogenomic rows: a drug response has no mode of inheritance in
    GenCC, and the mode of a disease of the same gene is not joined on).
``inheritance_source``
    The GenCC ``sgc_id`` of those rows, joined by ``|``.

Per-condition columns
---------------------
One row per catalogue variant and GenCC submission whose gene is the
variant's ``hgnc_id``, whose disease is one of the MONDO identifiers in the
variant's ``phenotype_ids`` and whose classification is one of those listed
under ``[inheritance]`` in the config (Definitive or Strong). Every value
except the first two is copied unchanged from the GenCC column named in
:data:`GENCC_SOURCE_COLUMNS`. GenCC data are CC0 1.0.

``variation_id``, ``allele_id``
    The catalogue row this belongs to.
``hgnc_id``
    GenCC ``gene_curie``.
``disease_curie``, ``disease_title``
    The condition: MONDO identifier and GenCC's title for it.
``moi_curie``, ``moi_title``
    The mode of inheritance of this gene and condition as this submitter
    states it (HPO term and label).
``classification_curie``, ``classification_title``
    Strength of the gene-disease relationship.
``submitter_curie``, ``submitter_title``
    The organisation that submitted the curation to GenCC (a laboratory or a
    curation group, never a person).
``sgc_id``, ``version_number``
    GenCC's identifier and version of the submission.

The values are the submitters' own words. Different submitters use different
terms for the same thing (``X-linked`` and ``X-linked recessive``,
``Autosomal dominant`` and ``Semidominant``), and several submitters may
disagree about one condition. Nothing is normalised or reconciled here.
Mapping these terms to the generator's inheritance models is the generator's
job and belongs in a data file, not in this loader.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel, ConfigDict

__all__ = [
    "CATALOGUE_FILE_NAME",
    "CLINVAR_SOURCE_COLUMNS",
    "COLUMNS",
    "CONDITIONS_FILE_NAME",
    "CONDITION_COLUMNS",
    "GENCC_SOURCE_COLUMNS",
    "Variant",
    "VariantCondition",
    "load_catalogue",
    "load_conditions",
    "row_sha256",
]

CATALOGUE_FILE_NAME: Final = "variant_catalogue.csv"
CONDITIONS_FILE_NAME: Final = "variant_conditions.csv"


class Variant(BaseModel):
    """One variant definition. See the module docstring for the columns."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=False)

    variation_id: int
    allele_id: int
    rcv_accessions: str
    gene_symbol: str
    hgnc_id: str
    name: str
    variant_type: str
    clinical_significance: str
    review_status: str
    last_evaluated: str
    phenotype_list: str
    phenotype_ids: str
    assembly: str
    chromosome_accession: str
    chromosome: str
    start: int
    stop: int
    position_vcf: int
    reference_allele_vcf: str
    alternate_allele_vcf: str
    selection_rule: str
    mode_of_inheritance: str
    inheritance_source: str


COLUMNS: Final[tuple[str, ...]] = tuple(Variant.model_fields)
"""Catalogue columns, in file order."""

CLINVAR_SOURCE_COLUMNS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "variation_id": "VariationID",
        "allele_id": "AlleleID",
        "rcv_accessions": "RCVaccession",
        "gene_symbol": "GeneSymbol",
        "hgnc_id": "HGNC_ID",
        "name": "Name",
        "variant_type": "Type",
        "clinical_significance": "ClinicalSignificance",
        "review_status": "ReviewStatus",
        "last_evaluated": "LastEvaluated",
        "phenotype_list": "PhenotypeList",
        "phenotype_ids": "PhenotypeIDS",
        "assembly": "Assembly",
        "chromosome_accession": "ChromosomeAccession",
        "chromosome": "Chromosome",
        "start": "Start",
        "stop": "Stop",
        "position_vcf": "PositionVCF",
        "reference_allele_vcf": "ReferenceAlleleVCF",
        "alternate_allele_vcf": "AlternateAlleleVCF",
    }
)
"""Catalogue column to the ``variant_summary`` column it is copied from."""


class VariantCondition(BaseModel):
    """One condition of a variant with its mode of inheritance, from GenCC."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=False)

    variation_id: int
    allele_id: int
    hgnc_id: str
    disease_curie: str
    disease_title: str
    moi_curie: str
    moi_title: str
    classification_curie: str
    classification_title: str
    submitter_curie: str
    submitter_title: str
    sgc_id: str
    version_number: str


CONDITION_COLUMNS: Final[tuple[str, ...]] = tuple(VariantCondition.model_fields)
"""Columns of the per-condition table, in file order."""

GENCC_SOURCE_COLUMNS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "hgnc_id": "gene_curie",
        "disease_curie": "disease_curie",
        "disease_title": "disease_title",
        "moi_curie": "moi_curie",
        "moi_title": "moi_title",
        "classification_curie": "classification_curie",
        "classification_title": "classification_title",
        "submitter_curie": "submitter_curie",
        "submitter_title": "submitter_title",
        "sgc_id": "sgc_id",
        "version_number": "version_number",
    }
)
"""Per-condition column to the GenCC column it is copied from."""


def row_sha256(variant: Variant) -> str:
    """Return the SHA-256 of a catalogue row.

    The digest covers every column in file order, joined by tabs. The build
    stores it in the provenance record, so a later edit of the CSV by hand is
    detected without the source files.
    """
    text = "\t".join(str(getattr(variant, column)) for column in COLUMNS)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_rows(path: Path | None, file_name: str, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """Read a CSV whose header must be exactly ``columns``."""
    # Bytes are decoded as they are and only the csv module splits lines, so a
    # value keeps any character ClinVar or GenCC put in it.
    if path is None:
        data = resources.files("ehr_strata.data.variants").joinpath(file_name).read_bytes()
    else:
        data = path.read_bytes()
    reader = csv.reader(io.StringIO(data.decode("utf-8"), newline=""))
    header = tuple(next(reader, ()))
    if header != columns:
        unknown = sorted(set(header) - set(columns))
        missing = sorted(set(columns) - set(header))
        raise ValueError(
            f"{file_name} header does not match the column list: "
            f"unknown {unknown}, missing {missing}, or wrong order"
        )
    return [dict(zip(columns, row, strict=True)) for row in reader]


def load_catalogue(path: Path | None = None) -> tuple[Variant, ...]:
    """Load the variant catalogue.

    Args:
        path: A catalogue CSV to read instead of the copy shipped in the
            package.

    Returns:
        The rows in file order.

    Raises:
        ValueError: If the header is not exactly :data:`COLUMNS`. A catalogue
            with an extra column is refused so that nothing outside the
            reviewed, variant-level column list can slip in.
    """
    rows = _read_rows(path, CATALOGUE_FILE_NAME, COLUMNS)
    return tuple(Variant.model_validate(row) for row in rows)


def load_conditions(path: Path | None = None) -> tuple[VariantCondition, ...]:
    """Load the per-condition table: mode of inheritance by variant and condition.

    Args:
        path: A per-condition CSV to read instead of the copy shipped in the
            package.

    Returns:
        The rows in file order: catalogue order, then ``sgc_id``. A variant
        without a GenCC match has no rows.

    Raises:
        ValueError: If the header is not exactly :data:`CONDITION_COLUMNS`.
    """
    rows = _read_rows(path, CONDITIONS_FILE_NAME, CONDITION_COLUMNS)
    return tuple(VariantCondition.model_validate(row) for row in rows)
