"""Readers for the CKM files the template tests check (issue 5).

``third_party/ckm/mirror_manifest.json`` is written by
``scripts/build_ckm_manifest.py``. ``third_party/ckm/ATTRIBUTION.md`` and
``docs/templates/TEMPLATE_SPEC.md`` are Markdown written by hand; the tests read
their tables with the small parsers here, so the documents must keep the table
layout these parsers expect (each is described where it is parsed).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MIRROR_COMMIT = "1801d1317c2bdedfae19e039417d82dba1f86d2d"
ARCHETYPE_ID = re.compile(r"openEHR-EHR-[A-Z_]+\.[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*\.v[0-9]+")
AT_CODE = re.compile(r"\bat[0-9]{4}(?:\.[0-9]+)*\b")


def load_manifest(repo_root: Path) -> dict[str, Any]:
    """Return the parsed mirror manifest."""
    path = repo_root / "third_party" / "ckm" / "mirror_manifest.json"
    result: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return result


def table_rows(markdown: str) -> list[list[str]]:
    """Return the cells of every Markdown table row, separator rows left out."""
    rows = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in stripped[1:-1].split("|")]
        if all(re.fullmatch(r":?-+:?", cell) or cell == "" for cell in cells):
            continue
        rows.append(cells)
    return rows


def unquote(cell: str) -> str:
    """Return a table cell without the backticks around it."""
    return cell.strip().strip("`")


def sections(markdown: str, level: int) -> dict[str, str]:
    """Return the text below each heading of ``level``, keyed by the heading text."""
    marker = "#" * level
    pattern = re.compile(rf"^{marker} (.+)$", re.MULTILINE)
    found = list(pattern.finditer(markdown))
    result = {}
    for match in found:
        later = re.search(rf"^#{{1,{level}}} ", markdown[match.end() :], re.MULTILINE)
        end = match.end() + later.start() if later else len(markdown)
        result[match.group(1).strip()] = markdown[match.end() : end]
    return result


@dataclass
class TemplateAttribution:
    """What ``ATTRIBUTION.md`` records for one OPT file.

    Layout: a ``### <file name>`` heading, then a two-column table of fields
    (``| Template ID | `IPS Problem List` |``), then a table whose rows start
    with a backticked archetype ID: archetype ID, revision, lifecycle state,
    path in the mirror, mirror commit.
    """

    fields: dict[str, str] = field(default_factory=dict)
    archetypes: dict[str, dict[str, str]] = field(default_factory=dict)


def load_attribution(repo_root: Path) -> dict[str, TemplateAttribution]:
    """Return the attribution of every OPT file, keyed by file name."""
    text = (repo_root / "third_party" / "ckm" / "ATTRIBUTION.md").read_text(encoding="utf-8")
    result = {}
    for heading, body in sections(text, 3).items():
        name = unquote(heading)
        if not name.endswith(".opt"):
            continue
        entry = TemplateAttribution()
        for cells in table_rows(body):
            first = unquote(cells[0])
            if ARCHETYPE_ID.fullmatch(first) and len(cells) >= 5:
                entry.archetypes[first] = {
                    "revision": unquote(cells[1]),
                    "lifecycle_state": unquote(cells[2]),
                    "path": unquote(cells[3]),
                    "commit": unquote(cells[4]),
                }
            elif len(cells) == 2 and first:
                entry.fields[first] = unquote(cells[1])
        result[name] = entry
    return result


SUPERSEDED_HEADING = "Not in the mirror at `1801d13`"


def _template_section(repo_root: Path, name: str) -> str:
    text = (repo_root / "third_party" / "ckm" / "ATTRIBUTION.md").read_text(encoding="utf-8")
    return sections(text, 3)[name]


def superseded_rows(repo_root: Path, name: str) -> dict[str, dict[str, str]]:
    """Return the archetypes ``ATTRIBUTION.md`` records as not in the pinned mirror.

    Layout: below the template's ``### <file name>`` heading, a
    ``#### Not in the mirror at `1801d13``` heading, then a table whose rows
    start with a backticked archetype ID: archetype ID, revision, lifecycle
    state, path, last mirror commit that held it, the commit that removed it
    (with its date, or "never in the mirror"), its successor at the pinned
    commit ("none" if there is none), copyright, licence stated, at-codes.
    """
    body = sections(_template_section(repo_root, name), 4).get(SUPERSEDED_HEADING, "")
    result = {}
    for cells in table_rows(body):
        first = unquote(cells[0])
        if ARCHETYPE_ID.fullmatch(first) and len(cells) >= 10:
            result[first] = {
                "revision": unquote(cells[1]),
                "commit": unquote(cells[4]),
                "removed_in": cells[5].strip(),
                "successor": unquote(cells[6]),
                "licence": cells[8].strip(),
            }
    return result


def undefined_at_codes(repo_root: Path, name: str) -> dict[str, set[str]]:
    """Return, per archetype row of a template, the at-codes of its last column.

    Every archetype table of the template's section has, as its last column,
    the at-codes the OPT uses that the archetype (at the commit of the row) does
    not define, or ``none``.
    """
    result = {}
    for cells in table_rows(_template_section(repo_root, name)):
        first = unquote(cells[0])
        if ARCHETYPE_ID.fullmatch(first) and len(cells) >= 9:
            result[first] = set(AT_CODE.findall(cells[-1]))
    return result
