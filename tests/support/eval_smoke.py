"""Checks on the outputs of the evaluation smoke run (issue 50).

The smoke run proves that the harness runs end to end over ci50. It checks
structure only: every combination of arm and ablation has a row in
``results.csv`` that passes the schema, and a run file with every question.
It reads no metric value and compares none, so it cannot be used to tune.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from ehr_strata.contracts.eval import ResultRow, RunFile, read_results_csv
from ehr_strata.eval import harness

DURATION_FILE: Final = "duration_seconds.txt"
"""Where the measured duration of the smoke run is written, in the output folder."""


class SmokeCheckError(AssertionError):
    """The harness outputs are incomplete or fail their schema."""


def check_smoke_outputs(
    out_dir: Path, *, arms: Collection[str], question_count: int, run_kind: str = "pilot"
) -> list[ResultRow]:
    """Check ``results.csv`` and the run files in ``out_dir``; return the rows.

    Raises:
        SmokeCheckError: if ``results.csv`` is missing or fails its schema, a
            combination of arm and ablation has no row or no valid run file,
            or a run file does not hold every question.
    """
    expected = harness.combinations(arms)
    path = out_dir / "results.csv"
    if not path.is_file():
        raise SmokeCheckError(f"{path} was not written")
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            rows = read_results_csv(handle)
    except (ValueError, ValidationError) as error:
        raise SmokeCheckError(f"results.csv fails its schema: {error}") from error
    found = [(r.mode, r.ablation) for r in rows]
    if found != expected:
        raise SmokeCheckError(f"expected one row per combination {expected}, found {found}")
    for arm, ablation in expected:
        name = f"{arm}__{ablation}"
        run_path = out_dir / "runs" / run_kind / f"{name}.json"
        if not run_path.is_file():
            raise SmokeCheckError(f"the run file {name} was not written")
        try:
            run = RunFile.model_validate_json(run_path.read_text(encoding="utf-8"))
        except ValidationError as error:
            raise SmokeCheckError(f"the run file {name} fails its schema: {error}") from error
        if len(run.questions) != question_count:
            raise SmokeCheckError(
                f"the run file {name} holds {len(run.questions)} questions, not {question_count}"
            )
    return rows


def record_duration(out_dir: Path, seconds: float) -> Path:
    """Write the measured duration, in seconds to one decimal, to ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / DURATION_FILE
    path.write_text(f"{seconds:.1f}\n", encoding="utf-8")
    return path
