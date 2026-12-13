"""The check of the catalogue against its source files must fail, never skip.

``make verify-catalogue CLINVAR=... GENCC=...`` runs the one test marked
``source_data``. That test needs the two downloaded files named by checksum in
the provenance record. When a file is not given, does not exist or is another
release, the target has to fail: a skip would read as "verified".
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE_TEST = Path(__file__).with_name("test_variant_sources.py")
CLINVAR_ENV = "EHR_STRATA_CLINVAR_VARIANT_SUMMARY"
GENCC_ENV = "EHR_STRATA_GENCC_SUBMISSIONS"


def run_source_test(
    repo_root: Path, marker: str, **variables: str
) -> subprocess.CompletedProcess[str]:
    environment = {k: v for k, v in os.environ.items() if k not in (CLINVAR_ENV, GENCC_ENV)}
    environment.update(variables)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(SOURCE_TEST),
            "-m",
            marker,
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=repo_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_source_check_is_not_an_integration_test(repo_root: Path) -> None:
    result = run_source_test(repo_root, "integration")
    assert "1 deselected" in result.stdout, result.stdout
    assert "failed" not in result.stdout and "skipped" not in result.stdout


def test_the_source_check_fails_when_no_file_is_given(repo_root: Path) -> None:
    result = run_source_test(repo_root, "source_data")
    assert result.returncode == 1, result.stdout
    assert "1 failed" in result.stdout
    assert "skipped" not in result.stdout
    assert CLINVAR_ENV in result.stdout


def test_the_source_check_fails_when_a_file_is_absent(repo_root: Path, tmp_path: Path) -> None:
    result = run_source_test(
        repo_root,
        "source_data",
        **{CLINVAR_ENV: str(tmp_path / "absent.txt.gz"), GENCC_ENV: str(tmp_path / "absent.tsv")},
    )
    assert result.returncode == 1, result.stdout
    assert "1 failed" in result.stdout
    assert "skipped" not in result.stdout
    assert "does not exist" in result.stdout


def test_the_source_check_fails_on_another_release(repo_root: Path, tmp_path: Path) -> None:
    clinvar = tmp_path / "variant_summary.txt"
    clinvar.write_text("#AlleleID\tSYNTHETIC\n", encoding="utf-8")
    gencc = tmp_path / "gencc-submissions.tsv"
    gencc.write_text("sgc_id\tSYNTHETIC\n", encoding="utf-8")
    result = run_source_test(
        repo_root, "source_data", **{CLINVAR_ENV: str(clinvar), GENCC_ENV: str(gencc)}
    )
    assert result.returncode == 1, result.stdout
    assert "1 failed" in result.stdout
    assert "skipped" not in result.stdout
    assert "SHA-256" in result.stdout


def test_make_verify_catalogue_runs_the_source_check_with_both_files(repo_root: Path) -> None:
    make = shutil.which("make")
    assert make is not None, "make is not installed"
    result = subprocess.run(
        [make, "--dry-run", "verify-catalogue", "CLINVAR=/x/clinvar.gz", "GENCC=/x/gencc.tsv"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "pytest" in result.stdout
    assert "-m source_data" in result.stdout
    assert f'{CLINVAR_ENV}="/x/clinvar.gz"' in result.stdout
    assert f'{GENCC_ENV}="/x/gencc.tsv"' in result.stdout


def test_the_source_check_has_no_skip() -> None:
    text = SOURCE_TEST.read_text(encoding="utf-8")
    assert "skip" not in text
    assert "pytest.mark.source_data" in text
