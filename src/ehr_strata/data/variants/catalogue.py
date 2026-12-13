"""Typed loader for the variant catalogue.

The catalogue is a small list of variant *definitions* for the synthetic
family generator: what a variant is called, how ClinVar classifies it and for
which condition. It describes no person. It holds no genotype, no sample, no
submitter record and no observation of any individual.

Nothing in the catalogue is written by hand. ``scripts/build_variant_catalogue.py``
copies each value from one line of the ClinVar ``variant_summary`` file, or,
for the two inheritance columns, from GenCC submission records. The companion
file ``data/variant_catalogue.provenance.json`` names the source files by
checksum and holds the SHA-256 of the source line behind every row.

The catalogue is kept twice with identical bytes: ``data/variant_catalogue.csv``
for readers of the repository, and a copy next to this module so that it is
available when the package is installed. :func:`load_catalogue` reads the copy
next to this module.

Columns
-------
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
    ``Type``, for example ``single nucleotide variant``.
``clinical_significance``, ``review_status``, ``last_evaluated``
    ``ClinicalSignificance``, ``ReviewStatus`` and ``LastEvaluated`` of the
    aggregate germline classification.
``phenotype_list``, ``phenotype_ids``
    ``PhenotypeList`` and ``PhenotypeIDS``: condition names and identifiers.
    ``|`` separates the RCV records, ``;`` the conditions of one record and
    ``,`` the identifiers of one condition. For a drug-response row the drug
    is named here.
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
    GenCC ``moi_title`` of the submissions for the same gene (``hgnc_id``)
    and one of the row's MONDO conditions; distinct values sorted and joined
    by ``|``. Empty when GenCC has no such submission.
``inheritance_source``
    The GenCC ``sgc_id`` of those submissions, joined by ``|``.
"""

from __future__ import annotations

import csv
import hashlib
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
    "Variant",
    "load_catalogue",
    "row_sha256",
]

CATALOGUE_FILE_NAME: Final = "variant_catalogue.csv"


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


def row_sha256(variant: Variant) -> str:
    """Return the SHA-256 of a catalogue row.

    The digest covers every column in file order, joined by tabs. The build
    stores it in the provenance record, so a later edit of the CSV by hand is
    detected without the source files.
    """
    text = "\t".join(str(getattr(variant, column)) for column in COLUMNS)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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
    if path is None:
        text = (
            resources.files("ehr_strata.data.variants")
            .joinpath(CATALOGUE_FILE_NAME)
            .read_text(encoding="utf-8")
        )
    else:
        text = path.read_text(encoding="utf-8")
    reader = csv.reader(text.splitlines(keepends=True))
    header = tuple(next(reader, ()))
    if header != COLUMNS:
        unknown = sorted(set(header) - set(COLUMNS))
        missing = sorted(set(COLUMNS) - set(header))
        raise ValueError(
            f"variant catalogue header does not match the column list: "
            f"unknown {unknown}, missing {missing}, or wrong order"
        )
    return tuple(Variant.model_validate(dict(zip(COLUMNS, row, strict=True))) for row in reader)
