"""Re-verify the committed catalogue against the downloaded source files.

Covers the acceptance criterion "no HGVS string in the repository is absent
from the source files". It needs the ClinVar ``variant_summary.txt.gz`` (about
460 MB) and the GenCC submissions export, exactly the files named by checksum
in ``data/variant_catalogue.provenance.json``. Their paths are given by two
environment variables, which ``make verify-catalogue CLINVAR=... GENCC=...``
sets.

The test is marked ``source_data``. ``make test`` leaves it out, and it is not
an ``integration`` test because it needs files, not the compose stack. When it
is selected it always gives a verdict: a path that is not given, a file that
does not exist and a file of another release are all failures.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

CLINVAR_ENV = "EHR_STRATA_CLINVAR_VARIANT_SUMMARY"
GENCC_ENV = "EHR_STRATA_GENCC_SUBMISSIONS"

pytestmark = pytest.mark.source_data


def _load_script(repo_root: Path) -> ModuleType:
    path = repo_root / "scripts" / "build_variant_catalogue.py"
    spec = importlib.util.spec_from_file_location("build_variant_catalogue", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _source_path(variable: str) -> Path:
    value = os.environ.get(variable)
    assert value, (
        f"{variable} is not set; run make verify-catalogue CLINVAR=... GENCC=... with the "
        "files downloaded by scripts/build_variant_catalogue.py --download-dir"
    )
    path = Path(value)
    assert path.is_file(), f"{variable} points at {path}, which does not exist"
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def test_committed_rows_match_the_downloaded_sources(repo_root: Path) -> None:
    clinvar = _source_path(CLINVAR_ENV)
    gencc = _source_path(GENCC_ENV)
    provenance_path = repo_root / "data" / "variant_catalogue.provenance.json"
    provenance: dict[str, Any] = json.loads(provenance_path.read_text(encoding="utf-8"))

    # The files must be the releases the catalogue was built from.
    for name, path in (("clinvar", clinvar), ("gencc", gencc)):
        expected = provenance["sources"][name]["sha256"]
        assert _sha256(path) == expected, (
            f"{path} is not the {name} file the catalogue was built from: "
            f"its SHA-256 differs from the provenance record ({expected})"
        )

    script = _load_script(repo_root)
    problems = script.verify_against_sources(
        catalogue_path=repo_root / "data" / "variant_catalogue.csv",
        conditions_path=repo_root / "data" / "variant_conditions.csv",
        provenance_path=provenance_path,
        clinvar_path=clinvar,
        gencc_path=gencc,
    )
    assert problems == []
