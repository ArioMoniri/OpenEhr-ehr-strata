"""The ``strata`` command line.

Two commands::

    strata templates upload [--directory DIR] [--ehrbase-url URL]
    strata cohort build RECIPE [--output FILE] [--directory DIR] [--ehrbase-url URL]

``cohort build`` uploads the templates in ``DIR``, loads the synthetic cohort
of the recipe (``ehr_strata.data.cohort``) and writes its manifest to
``FILE`` (default ``cohorts/out/<recipe>/manifest.json``, which git ignores).
It prints the manifest's counts, one ``name: value`` per line, and is
idempotent like the loader.

It uploads every ``.opt`` file in ``DIR`` (default ``third_party/ckm/templates``,
relative to the current directory, so run it from the repository root) to
EHRbase and prints one line per file::

    uploaded: International Patient Summary (international_patient_summary.opt)
    1 templates: 1 uploaded, 0 already present, 0 conflicts

It is idempotent: a second run reports every template as already present and
succeeds. A different template under an ID the server already has is reported
as a conflict; nothing is overwritten (EHRbase cannot replace a template) and
the exit status is 1. Errors (no templates, a file that is not an OPT, a
server that refuses or cannot be reached) are printed as one line on standard
error, also with exit status 1. The EHRbase URL comes from ``--ehrbase-url``,
then the environment variable ``STRATA_EHRBASE_URL``, then
``http://127.0.0.1:8080/ehrbase``; it includes the ``/ehrbase`` context path.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from ehr_strata.data.cohort import (
    CohortManifest,
    build_cohort,
    load_recipe,
    output_path,
    write_cohort_manifest,
)
from ehr_strata.data.loader import CompositionRejected
from ehr_strata.data.templates import (
    DEFAULT_TEMPLATE_DIRECTORY,
    InvalidTemplateError,
    UploadOutcome,
    UploadResult,
    find_templates,
    upload_templates,
)
from ehr_strata.openehr import OpenEhrClient, OpenEhrError

DEFAULT_EHRBASE_URL = "http://127.0.0.1:8080/ehrbase"
EHRBASE_URL_VARIABLE = "STRATA_EHRBASE_URL"


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser of ``strata``."""
    parser = argparse.ArgumentParser(
        prog="strata", description="ehr-strata: a tiered context index over openEHR."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    templates = commands.add_parser("templates", help="operational templates")
    template_commands = templates.add_subparsers(
        dest="template_command", required=True, metavar="COMMAND"
    )
    upload = template_commands.add_parser(
        "upload",
        help="upload every OPT in a directory to EHRbase (idempotent)",
        description=(
            "Upload every .opt file in DIR to EHRbase. A template that is already "
            "there unchanged is reported as already present; a different template "
            "under the same ID is a conflict (exit status 1, nothing overwritten)."
        ),
    )
    upload.add_argument(
        "--directory",
        type=Path,
        default=DEFAULT_TEMPLATE_DIRECTORY,
        metavar="DIR",
        help=f"directory of OPT 1.4 files (default: {DEFAULT_TEMPLATE_DIRECTORY})",
    )
    upload.add_argument(
        "--ehrbase-url",
        default=os.environ.get(EHRBASE_URL_VARIABLE, DEFAULT_EHRBASE_URL),
        metavar="URL",
        help=(
            "EHRbase base URL with its context path "
            f"(default: ${EHRBASE_URL_VARIABLE} or {DEFAULT_EHRBASE_URL})"
        ),
    )
    cohort = commands.add_parser("cohort", help="synthetic cohorts")
    cohort_commands = cohort.add_subparsers(dest="cohort_command", required=True, metavar="COMMAND")
    build = cohort_commands.add_parser(
        "build",
        help="load the synthetic cohort of a recipe into EHRbase (idempotent)",
        description="Load the cohort of RECIPE into EHRbase and write its manifest.",
    )
    build.add_argument("recipe", type=Path, metavar="RECIPE", help="a cohorts/*.yaml recipe")
    build.add_argument(
        "--output",
        type=Path,
        default=None,
        metavar="FILE",
        help="manifest file (default: cohorts/out/<recipe>/manifest.json)",
    )
    build.add_argument(
        "--directory",
        type=Path,
        default=DEFAULT_TEMPLATE_DIRECTORY,
        metavar="DIR",
        help=f"directory of OPT 1.4 files (default: {DEFAULT_TEMPLATE_DIRECTORY})",
    )
    build.add_argument(
        "--ehrbase-url",
        default=os.environ.get(EHRBASE_URL_VARIABLE, DEFAULT_EHRBASE_URL),
        metavar="URL",
        help=f"EHRbase base URL (default: ${EHRBASE_URL_VARIABLE} or {DEFAULT_EHRBASE_URL})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run ``strata`` with ``argv`` (default: the process arguments); return the exit status."""
    args = build_parser().parse_args(argv)
    # The HTTP library writes full URLs at INFO (docs/openehr-client.md).
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    if args.command == "templates" and args.template_command == "upload":
        return _templates_upload(args.directory, args.ehrbase_url)
    if args.command == "cohort" and args.cohort_command == "build":
        return _cohort_build(args.recipe, args.output, args.directory, args.ehrbase_url)
    raise AssertionError("unreachable: argparse requires a command")  # pragma: no cover


def _templates_upload(directory: Path, ehrbase_url: str) -> int:
    try:
        results = asyncio.run(_upload(find_templates(directory), ehrbase_url))
    except (FileNotFoundError, InvalidTemplateError, OpenEhrError) as exc:
        # str() of these names no URL, identifier or server message.
        print(f"strata: error: {exc}", file=sys.stderr)
        return 1
    for result in results:
        print(_line(result))
    counts = {outcome: sum(r.outcome is outcome for r in results) for outcome in UploadOutcome}
    print(
        f"{len(results)} templates: {counts[UploadOutcome.UPLOADED]} uploaded, "
        f"{counts[UploadOutcome.ALREADY_PRESENT]} already present, "
        f"{counts[UploadOutcome.CONFLICT]} conflicts"
    )
    return 1 if counts[UploadOutcome.CONFLICT] else 0


async def _upload(paths: list[Path], ehrbase_url: str) -> list[UploadResult]:
    async with OpenEhrClient(ehrbase_url) as client:
        return await upload_templates(client, paths)


def _cohort_build(recipe_path: Path, output: Path | None, directory: Path, url: str) -> int:
    try:
        recipe = load_recipe(recipe_path)
        manifest = asyncio.run(_build(recipe_path, directory, url))
    except (OSError, ValueError, InvalidTemplateError, OpenEhrError, CompositionRejected) as exc:
        print(f"strata: error: {exc}", file=sys.stderr)
        return 1
    path = output if output is not None else output_path(recipe)
    write_cohort_manifest(path, manifest)
    for name, value in manifest.summary().items():
        print(f"{name}: {value}")
    print(f"manifest: {path}")
    return 0


async def _build(recipe_path: Path, directory: Path, ehrbase_url: str) -> CohortManifest:
    async with OpenEhrClient(ehrbase_url) as client:
        return await build_cohort(client, load_recipe(recipe_path), template_directory=directory)


def _line(result: UploadResult) -> str:
    line = f"{result.outcome.value}: {result.template_id} ({result.path.name})"
    if result.outcome is UploadOutcome.CONFLICT:
        line += "\n  a different template with this ID is on the server; nothing was changed"
    return line


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
