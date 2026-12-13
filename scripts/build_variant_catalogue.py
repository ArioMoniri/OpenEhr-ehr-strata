#!/usr/bin/env python3
"""Build the variant catalogue from ClinVar and GenCC.

The catalogue is a short list of variant definitions (no individuals) for the
synthetic family generator. This script is the only way it is produced:

1. Read ``config/variant_selection.toml``.
2. Stream the ClinVar ``variant_summary`` file and keep the lines the rules
   select. Every catalogue value is copied from the selected line unchanged.
3. Join the mode of inheritance from the GenCC submissions export, by gene
   (HGNC ID) and condition (MONDO ID). This step is separate and has its own
   provenance; without a GenCC file the two inheritance columns stay empty.
4. Write the catalogue (to ``data/`` and, with the same bytes, into the
   package) and ``data/variant_catalogue.provenance.json`` with the source
   checksums and the SHA-256 of the exact source line behind every row.

Usage::

    # download both sources into DIR (not into the repository), then build
    uv run python scripts/build_variant_catalogue.py --download-dir DIR

    # build from files that are already there
    uv run python scripts/build_variant_catalogue.py --clinvar FILE --gencc FILE

    # check the committed catalogue against the source files
    uv run python scripts/build_variant_catalogue.py --verify --clinvar FILE --gencc FILE

The source files are large and are never committed. Standard library only,
plus the catalogue module of this package for the column list.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import re
import sys
import tomllib
import urllib.request
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ehr_strata.data.variants.catalogue import (
    CATALOGUE_FILE_NAME,
    CLINVAR_SOURCE_COLUMNS,
    COLUMNS,
    Variant,
    load_catalogue,
    row_sha256,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config" / "variant_selection.toml"
DEFAULT_CATALOGUES = (
    REPO_ROOT / "data" / CATALOGUE_FILE_NAME,
    REPO_ROOT / "src" / "ehr_strata" / "data" / "variants" / CATALOGUE_FILE_NAME,
)
DEFAULT_PROVENANCE = REPO_ROOT / "data" / "variant_catalogue.provenance.json"
METADATA_SUFFIX = ".meta.json"
USER_AGENT = "variant-catalogue-build/1 (python-urllib)"

# ClinVar columns the selection reads, beyond those copied into the catalogue.
CLINVAR_FILTER_COLUMNS = ("OriginSimple",)
GENCC_COLUMNS = (
    "sgc_id",
    "version_number",
    "gene_curie",
    "disease_curie",
    "classification_title",
    "moi_title",
)
# PhenotypeIDS writes MONDO identifiers as "MONDO:MONDO:0000000"; GenCC writes
# "MONDO:0000000". Only this prefix is rewritten, and only for the join key.
CLINVAR_MONDO_PREFIX = "MONDO:MONDO:"
PHENOTYPE_ID_SEPARATORS = re.compile(r"[|;,]")


@dataclass(frozen=True)
class Rule:
    """One selection rule from the config file."""

    name: str
    genes: tuple[str, ...]
    clinical_significance: frozenset[str]
    review_status: frozenset[str]
    per_gene: int


@dataclass(frozen=True)
class SelectionConfig:
    """The parsed selection config."""

    clinvar_url: str
    clinvar_md5_url: str | None
    gencc_url: str
    assembly: str
    origin_simple: frozenset[str]
    rules: tuple[Rule, ...]
    inheritance_classifications: frozenset[str]


@dataclass(frozen=True)
class SelectedRow:
    """A ClinVar line chosen by a rule."""

    rule: str
    values: Mapping[str, str]
    line_sha256: str


@dataclass(frozen=True)
class GenccRecord:
    """One GenCC submission and the hash of its exact text."""

    fields: Mapping[str, str]
    record_sha256: str


def load_selection_config(path: Path) -> SelectionConfig:
    """Read the selection config."""
    with path.open("rb") as handle:
        raw = tomllib.load(handle)
    rules = tuple(
        Rule(
            name=name,
            genes=tuple(table["genes"]),
            clinical_significance=frozenset(table["clinical_significance"]),
            review_status=frozenset(table["review_status"]),
            per_gene=int(table["per_gene"]),
        )
        for name, table in raw["rules"].items()
    )
    return SelectionConfig(
        clinvar_url=raw["sources"]["clinvar"]["url"],
        clinvar_md5_url=raw["sources"]["clinvar"].get("md5_url"),
        gencc_url=raw["sources"]["gencc"]["url"],
        assembly=raw["clinvar"]["assembly"],
        origin_simple=frozenset(raw["clinvar"]["origin_simple"]),
        rules=rules,
        inheritance_classifications=frozenset(raw["inheritance"]["classification_title"]),
    )


# --- Reading the sources ---------------------------------------------------


def _is_gzip(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(2) == b"\x1f\x8b"


def iter_lines(path: Path) -> Iterator[str]:
    """Yield the lines of a plain or gzipped text file without the newline."""
    opener = gzip.open if _is_gzip(path) else open
    with opener(path, "rb") as binary, io.TextIOWrapper(binary, "utf-8", newline="\n") as text:
        for line in text:
            yield line.removesuffix("\n")


def _line_sha256(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def _clinvar_index(header_line: str) -> dict[str, int]:
    """Map ClinVar column names to positions, checking the ones we need."""
    names = header_line.removeprefix("#").split("\t")
    index = {name: position for position, name in enumerate(names)}
    needed = [*CLINVAR_SOURCE_COLUMNS.values(), *CLINVAR_FILTER_COLUMNS]
    missing = [name for name in needed if name not in index]
    if missing:
        raise ValueError(f"ClinVar file has no column {missing}; header is {names}")
    return index


def select_rows(lines: Iterable[str], config: SelectionConfig) -> list[SelectedRow]:
    """Apply the selection rules to the lines of a ``variant_summary`` file.

    The result is ordered by rule (config order), gene (config order) and
    ascending VariationID, so it does not depend on the order of the file.
    """
    iterator = iter(lines)
    header_line = next(iterator)
    index = _clinvar_index(header_line)
    width = header_line.count("\t")
    at = {name: index[name] for name in CLINVAR_SOURCE_COLUMNS.values()}
    assembly_at, origin_at = at["Assembly"], index["OriginSimple"]
    gene_at, significance_at, review_at = (
        at["GeneSymbol"],
        at["ClinicalSignificance"],
        at["ReviewStatus"],
    )
    variation_at, allele_at = at["VariationID"], at["AlleleID"]

    candidates: dict[tuple[str, str], dict[tuple[int, int], str]] = {}
    for number, line in enumerate(iterator, start=2):
        if not line:
            continue
        if line.count("\t") != width:
            raise ValueError(
                f"ClinVar line {number} has {line.count(chr(9)) + 1} fields, expected {width + 1}"
            )
        fields = line.split("\t")
        if fields[assembly_at] != config.assembly or fields[origin_at] not in config.origin_simple:
            continue
        if not (fields[variation_at].isdecimal() and fields[allele_at].isdecimal()):
            continue
        for rule in config.rules:
            if (
                fields[gene_at] in rule.genes
                and fields[significance_at] in rule.clinical_significance
                and fields[review_at] in rule.review_status
            ):
                key = (int(fields[variation_at]), int(fields[allele_at]))
                bucket = candidates.setdefault((rule.name, fields[gene_at]), {})
                # The same allele twice on one assembly: keep one, by line text.
                if key not in bucket or line < bucket[key]:
                    bucket[key] = line
                break

    selected: list[SelectedRow] = []
    for rule in config.rules:
        for gene in rule.genes:
            bucket = candidates.get((rule.name, gene), {})
            for key in sorted(bucket)[: rule.per_gene]:
                fields = bucket[key].split("\t")
                values = {
                    column: fields[index[source]]
                    for column, source in CLINVAR_SOURCE_COLUMNS.items()
                }
                selected.append(SelectedRow(rule.name, values, _line_sha256(bucket[key])))
    return selected


class _RecordingLines:
    """Hand lines to ``csv.reader`` and remember those of the current record."""

    def __init__(self, handle: Iterable[str]) -> None:
        self._iterator = iter(handle)
        self.pending: list[str] = []

    def __iter__(self) -> _RecordingLines:
        return self

    def __next__(self) -> str:
        line = next(self._iterator)
        self.pending.append(line)
        return line


def read_gencc(path: Path) -> list[GenccRecord]:
    """Read the GenCC submissions export (tab-separated, quoted, multi-line)."""
    records: list[GenccRecord] = []
    with path.open(encoding="utf-8", newline="") as handle:
        recorder = _RecordingLines(handle)
        reader = csv.reader(recorder, delimiter="\t")
        header = next(reader)
        recorder.pending.clear()
        missing = [name for name in GENCC_COLUMNS if name not in header]
        if missing:
            raise ValueError(f"GenCC file has no column {missing}; header is {header}")
        for row in reader:
            raw = "".join(recorder.pending).removesuffix("\n").removesuffix("\r")
            recorder.pending.clear()
            if len(row) != len(header):
                raise ValueError(
                    f"GenCC record {row[:1]} has {len(row)} fields, expected {len(header)}"
                )
            records.append(GenccRecord(dict(zip(header, row, strict=True)), _line_sha256(raw)))
    return records


def mondo_ids(phenotype_ids: str) -> frozenset[str]:
    """Return the MONDO identifiers in a ``PhenotypeIDS`` value, as GenCC writes them."""
    return frozenset(
        "MONDO:" + token.removeprefix(CLINVAR_MONDO_PREFIX)
        for token in PHENOTYPE_ID_SEPARATORS.split(phenotype_ids)
        if token.startswith(CLINVAR_MONDO_PREFIX)
    )


def inheritance_records(
    hgnc_id: str,
    phenotype_ids: str,
    gencc: Sequence[GenccRecord],
    classifications: frozenset[str],
) -> list[GenccRecord]:
    """Return the GenCC submissions for this gene and one of these conditions."""
    conditions = mondo_ids(phenotype_ids)
    matches = [
        record
        for record in gencc
        if record.fields["gene_curie"] == hgnc_id
        and record.fields["disease_curie"] in conditions
        and record.fields["classification_title"] in classifications
    ]
    return sorted(matches, key=lambda record: record.fields["sgc_id"])


def _inheritance_values(records: Sequence[GenccRecord]) -> tuple[str, str]:
    modes = sorted({record.fields["moi_title"] for record in records})
    return "|".join(modes), "|".join(record.fields["sgc_id"] for record in records)


# --- Build -----------------------------------------------------------------


def _file_digests(path: Path) -> tuple[str, str, int]:
    sha256, md5, size = hashlib.sha256(), hashlib.md5(usedforsecurity=False), 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            sha256.update(block)
            md5.update(block)
            size += len(block)
    return sha256.hexdigest(), md5.hexdigest(), size


def _shown_path(path: Path) -> str:
    """Path relative to the repository, or the bare file name outside it."""
    resolved = path.resolve()
    if resolved.is_relative_to(REPO_ROOT):
        return resolved.relative_to(REPO_ROOT).as_posix()
    return path.name


def _source_entry(url: str, path: Path, metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    sha256, md5, size = _file_digests(path)
    entry: dict[str, Any] = {
        "url": url,
        "file_name": path.name,
        "bytes": size,
        "sha256": sha256,
        "md5": md5,
        "last_modified": None,
        "retrieved_at": None,
    }
    entry.update(metadata or {})
    return entry


def _read_metadata(path: Path) -> dict[str, Any] | None:
    sidecar = path.with_name(path.name + METADATA_SUFFIX)
    if not sidecar.is_file():
        return None
    loaded: dict[str, Any] = json.loads(sidecar.read_text(encoding="utf-8"))
    return loaded


def build_catalogue(
    *,
    clinvar_path: Path,
    gencc_path: Path | None,
    config_path: Path,
    catalogue_paths: Sequence[Path],
    provenance_path: Path,
    source_metadata: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the catalogue and its provenance record; return the record.

    Args:
        clinvar_path: ``variant_summary`` file, gzipped or plain.
        gencc_path: GenCC submissions export, or ``None`` to leave the
            inheritance columns empty.
        config_path: Selection config.
        catalogue_paths: Where to write the catalogue; all get the same bytes.
        provenance_path: Where to write the provenance record.
        source_metadata: Per source (``clinvar``, ``gencc``), facts about the
            download that the file itself cannot give: ``last_modified`` and
            ``retrieved_at``.
    """
    config = load_selection_config(config_path)
    metadata = source_metadata or {}
    lines = iter_lines(clinvar_path)
    header_line = next(lines)
    selected = select_rows(_chain(header_line, lines), config)
    gencc = read_gencc(gencc_path) if gencc_path is not None else []

    variants: list[Variant] = []
    row_records: list[dict[str, Any]] = []
    for row in selected:
        matches = inheritance_records(
            row.values["hgnc_id"],
            row.values["phenotype_ids"],
            gencc,
            config.inheritance_classifications,
        )
        mode, source = _inheritance_values(matches)
        values = {
            **row.values,
            "selection_rule": row.rule,
            "mode_of_inheritance": mode,
            "inheritance_source": source,
        }
        variant = Variant.model_validate(values)
        changed = [c for c in COLUMNS if str(getattr(variant, c)) != values[c]]
        if changed:
            raise ValueError(
                f"VariationID {values['variation_id']}: {changed} would not be written verbatim"
            )
        variants.append(variant)
        row_records.append(
            {
                "variation_id": variant.variation_id,
                "allele_id": variant.allele_id,
                "selection_rule": row.rule,
                "source_line_sha256": row.line_sha256,
                "catalogue_row_sha256": row_sha256(variant),
                "inheritance_records": [
                    {
                        "sgc_id": match.fields["sgc_id"],
                        "version_number": match.fields["version_number"],
                        "source_record_sha256": match.record_sha256,
                    }
                    for match in matches
                ],
            }
        )

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    for variant in variants:
        writer.writerow([str(getattr(variant, column)) for column in COLUMNS])
    catalogue_bytes = buffer.getvalue().encode("utf-8")
    for path in catalogue_paths:
        path.write_bytes(catalogue_bytes)

    clinvar_entry = _source_entry(config.clinvar_url, clinvar_path, metadata.get("clinvar"))
    clinvar_entry["header_sha256"] = _line_sha256(header_line)
    provenance: dict[str, Any] = {
        "schema_version": 1,
        "generated_by": "scripts/build_variant_catalogue.py",
        "note": (
            "Variant definitions only, no individual-level data. Every catalogue value is "
            "copied from the source line or record whose SHA-256 is given below."
        ),
        "sources": {
            "clinvar": clinvar_entry,
            "gencc": (
                _source_entry(config.gencc_url, gencc_path, metadata.get("gencc"))
                if gencc_path is not None
                else None
            ),
        },
        "selection_config": {
            "path": _shown_path(config_path),
            "sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
        },
        "catalogue": {
            "path": _shown_path(catalogue_paths[0]),
            "sha256": hashlib.sha256(catalogue_bytes).hexdigest(),
            "row_count": len(variants),
            "columns": list(COLUMNS),
        },
        "rows": row_records,
    }
    provenance_path.write_text(
        json.dumps(provenance, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return provenance


def _chain(first: str, rest: Iterable[str]) -> Iterator[str]:
    yield first
    yield from rest


# --- Verification ----------------------------------------------------------


def verify_against_sources(
    *,
    catalogue_path: Path,
    provenance_path: Path,
    clinvar_path: Path,
    gencc_path: Path | None,
) -> list[str]:
    """Check a catalogue against the source files it claims to come from.

    For every row the source line with the recorded SHA-256 must exist in the
    ClinVar file and every copied column must equal the field of that line.
    The inheritance columns must equal what the recorded GenCC records say,
    and those records must be for the row's gene and one of its conditions.

    Returns:
        A list of problems; empty when the catalogue is faithful.
    """
    problems: list[str] = []
    variants = load_catalogue(catalogue_path)
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    records = provenance["rows"]
    if len(records) != len(variants):
        return [f"{len(variants)} catalogue rows but {len(records)} provenance rows"]

    lines = iter_lines(clinvar_path)
    header_line = next(lines)
    index = _clinvar_index(header_line)
    if _line_sha256(header_line) != provenance["sources"]["clinvar"]["header_sha256"]:
        problems.append("the ClinVar header differs from the one the catalogue was built from")
    wanted = {record["source_line_sha256"] for record in records}
    alleles = {str(record["allele_id"]) for record in records}
    found: dict[str, list[str]] = {}
    for line in lines:
        if line.partition("\t")[0] in alleles:
            digest = _line_sha256(line)
            if digest in wanted:
                found[digest] = line.split("\t")

    gencc_by_hash: dict[str, GenccRecord] = {}
    if gencc_path is not None:
        gencc_by_hash = {record.record_sha256: record for record in read_gencc(gencc_path)}

    for variant, record in zip(variants, records, strict=True):
        label = f"VariationID {variant.variation_id}"
        if record["catalogue_row_sha256"] != row_sha256(variant):
            problems.append(f"{label}: the catalogue row differs from the row that was built")
        fields = found.get(record["source_line_sha256"])
        if fields is None:
            problems.append(f"{label}: its source line is not in the ClinVar file")
            continue
        for column, source in CLINVAR_SOURCE_COLUMNS.items():
            if str(getattr(variant, column)) != fields[index[source]]:
                problems.append(f"{label}: {column} is not the {source} value of its source line")

        matches: list[GenccRecord] = []
        for item in record["inheritance_records"]:
            match = gencc_by_hash.get(item["source_record_sha256"])
            if match is None:
                problems.append(f"{label}: GenCC record {item['sgc_id']} is not in the GenCC file")
            else:
                matches.append(match)
        if len(matches) != len(record["inheritance_records"]):
            continue
        conditions = mondo_ids(fields[index["PhenotypeIDS"]])
        for match in matches:
            if (
                match.fields["gene_curie"] != fields[index["HGNC_ID"]]
                or match.fields["disease_curie"] not in conditions
            ):
                problems.append(
                    f"{label}: GenCC record {match.fields['sgc_id']} is for another gene or disease"
                )
        if _inheritance_values(matches) != (
            variant.mode_of_inheritance,
            variant.inheritance_source,
        ):
            problems.append(f"{label}: the inheritance columns differ from the GenCC records")
    return problems


# --- Download and command line ---------------------------------------------


def download(url: str, destination: Path) -> dict[str, Any]:
    """Download ``url`` to ``destination`` and write a metadata file beside it."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        last_modified = response.headers.get("Last-Modified")
        etag = response.headers.get("ETag")
        with destination.open("wb") as handle:
            for block in iter(lambda: response.read(1 << 20), b""):
                handle.write(block)
    metadata: dict[str, Any] = {
        "last_modified": last_modified,
        "retrieved_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if etag:
        metadata["etag"] = etag.strip('"')
    sidecar = destination.with_name(destination.name + METADATA_SUFFIX)
    sidecar.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def download_sources(config: SelectionConfig, directory: Path) -> tuple[Path, Path]:
    """Download ClinVar and GenCC into ``directory``, each into its own folder."""
    clinvar = directory / "clinvar" / "variant_summary.txt.gz"
    gencc = directory / "gencc" / "gencc-submissions.tsv"
    print(f"downloading {config.clinvar_url}", file=sys.stderr)
    metadata = download(config.clinvar_url, clinvar)
    if config.clinvar_md5_url:
        request = urllib.request.Request(config.clinvar_md5_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=120) as response:
            published = response.read().decode("ascii").split()[0]
        actual = _file_digests(clinvar)[1]
        if published != actual:
            raise ValueError(f"ClinVar MD5 is {actual}, NCBI publishes {published}")
        metadata["md5_published"] = published
        sidecar = clinvar.with_name(clinvar.name + METADATA_SUFFIX)
        sidecar.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(f"downloading {config.gencc_url}", file=sys.stderr)
    download(config.gencc_url, gencc)
    return clinvar, gencc


def main(argv: Sequence[str] | None = None) -> int:
    """Run the build or the verification from the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--download-dir", type=Path, help="download both sources here first")
    parser.add_argument("--clinvar", type=Path, help="variant_summary file (gzipped or plain)")
    parser.add_argument("--gencc", type=Path, help="GenCC submissions export (TSV)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--provenance", type=Path, default=DEFAULT_PROVENANCE)
    parser.add_argument(
        "--verify", action="store_true", help="check the committed catalogue, write nothing"
    )
    arguments = parser.parse_args(argv)

    clinvar, gencc = arguments.clinvar, arguments.gencc
    if arguments.download_dir is not None:
        clinvar, gencc = download_sources(
            load_selection_config(arguments.config), arguments.download_dir
        )
    if clinvar is None:
        parser.error("give --download-dir or --clinvar")

    if arguments.verify:
        problems = verify_against_sources(
            catalogue_path=DEFAULT_CATALOGUES[0],
            provenance_path=arguments.provenance,
            clinvar_path=clinvar,
            gencc_path=gencc,
        )
        for problem in problems:
            print(problem, file=sys.stderr)
        print(f"{len(problems)} problem(s)")
        return 1 if problems else 0

    metadata = {"clinvar": _read_metadata(clinvar) or {}}
    if gencc is not None:
        metadata["gencc"] = _read_metadata(gencc) or {}
    provenance = build_catalogue(
        clinvar_path=clinvar,
        gencc_path=gencc,
        config_path=arguments.config,
        catalogue_paths=DEFAULT_CATALOGUES,
        provenance_path=arguments.provenance,
        source_metadata=metadata,
    )
    print(f"{provenance['catalogue']['row_count']} rows written to {DEFAULT_CATALOGUES[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
