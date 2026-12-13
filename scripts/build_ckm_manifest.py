#!/usr/bin/env python3
"""Build the offline manifest of the openEHR CKM mirror at the pinned commit.

The tests check every archetype that an operational template in
``third_party/ckm/templates/`` uses, and every archetype path that
``docs/templates/TEMPLATE_SPEC.md`` names, against the CKM mirror
(github.com/openEHR/CKM-mirror) at commit ``1801d13`` (ADR-0005). They must not
need the network, and the mirror is not vendored. This script writes what the
tests need into ``third_party/ckm/mirror_manifest.json``:

- for every ADL file at the commit: the archetype ID read from the file's
  header, its path in the mirror, the git blob ID of the file, the SHA-256 of
  its bytes, its ``revision`` and its ``lifecycle_state``, and every at-code
  the file defines in its ontology;
- for the archetypes that a committed OPT or the template specification names
  (the "detailed" set): every node path of the definition with its RM type,
  its occurrences and its English text, and the include pattern of each slot.

Usage::

    # clone the mirror into DIR (outside the repository) and build
    uv run python scripts/build_ckm_manifest.py --clone-into DIR

    # build from an existing clone that has the pinned commit
    uv run python scripts/build_ckm_manifest.py --mirror DIR

    # check the committed manifest against a clone
    uv run python scripts/build_ckm_manifest.py --mirror DIR --verify

The files are read from the commit with ``git cat-file``, not from the working
tree, so the clone may have any branch checked out. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
MIRROR_URL = "https://github.com/openEHR/CKM-mirror"
MIRROR_COMMIT = "1801d1317c2bdedfae19e039417d82dba1f86d2d"
DEFAULT_MANIFEST = REPO_ROOT / "third_party" / "ckm" / "mirror_manifest.json"
DEFAULT_TEMPLATES = REPO_ROOT / "third_party" / "ckm" / "templates"
DEFAULT_SPEC = REPO_ROOT / "docs" / "templates" / "TEMPLATE_SPEC.md"

_OPT = "{http://schemas.openehr.org/v1}"
_XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
ARCHETYPE_ID = re.compile(r"openEHR-EHR-[A-Z_]+\.[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*\.v[0-9]+")
_HEADER_ID = re.compile(r"^archetype\b[^\n]*\n\s*(\S+)", re.MULTILINE)
_REVISION = re.compile(r'\["revision"\]\s*=\s*<"([^"]*)">')
_LIFECYCLE = re.compile(r'lifecycle_state\s*=\s*<"([^"]*)">')
_CODE_KEY = re.compile(r'\["(at[0-9]+(?:\.[0-9]+)*)"\]\s*=\s*<')
_TERM_TEXT = re.compile(r'\["(at[0-9]+(?:\.[0-9]+)*)"\]\s*=\s*<\s*text\s*=\s*<"((?:[^"\\]|\\.)*)">')
_LANGUAGE_KEY = re.compile(r'^\t\t\["([A-Za-z-]+)"\]\s*=\s*<', re.MULTILINE)
_OBJECT = re.compile(r"^(?:allow_archetype\s+)?([A-Z][A-Z0-9_]*)(?:\[(at[0-9.]+)\])?")
_ATTRIBUTE = re.compile(r"^([a-z_][a-z0-9_]*)\b")
_OCCURRENCES = re.compile(r"occurrences\s+matches\s+\{([^}]*)\}")
_INCLUDE = re.compile(r"archetype_id/value\s+matches\s+\{/(.*)/\}")


@dataclass
class _Node:
    """One object node of an archetype definition, while it is being read."""

    path: str
    rm_type: str
    occurrences: str
    text: str
    slot: bool
    includes: list[str] = field(default_factory=list)


def strip_bom(text: str) -> str:
    """Return ``text`` without a leading byte order mark."""
    return text.removeprefix("﻿")


def archetype_id_of(adl: str) -> str:
    """Return the archetype ID that the ADL header declares."""
    match = _HEADER_ID.search(strip_bom(adl))
    if match is None:
        raise ValueError("no archetype header")
    return match.group(1)


def _section(adl: str, name: str) -> str:
    """Return the top-level ADL section ``name`` (from its keyword to the next one)."""
    match = re.search(rf"^{name}\b", adl, re.MULTILINE)
    if match is None:
        return ""
    rest = adl[match.end() :]
    end = re.search(r"^[a-z_]+\b", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def term_codes(adl: str) -> list[str]:
    """Return the at-codes the ontology defines (``term_definitions``), sorted."""
    ontology = _section(strip_bom(adl), "ontology") or _section(strip_bom(adl), "terminology")
    definitions = ontology.split("term_bindings")[0].split("constraint_definitions")[0]
    return sorted(set(_CODE_KEY.findall(definitions)), key=_code_key)


def english_texts(adl: str) -> dict[str, str]:
    """Return the English ``text`` of every at-code in ``term_definitions``."""
    ontology = _section(strip_bom(adl), "ontology") or _section(strip_bom(adl), "terminology")
    definitions = ontology.split("term_bindings")[0].split("constraint_definitions")[0]
    blocks = list(_LANGUAGE_KEY.finditer(definitions))
    for index, match in enumerate(blocks):
        if match.group(1) == "en":
            end = blocks[index + 1].start() if index + 1 < len(blocks) else len(definitions)
            block = definitions[match.end() : end]
            return {code: text.replace('\\"', '"') for code, text in _TERM_TEXT.findall(block)}
    return {}


def _code_key(code: str) -> tuple[tuple[int, ...], str]:
    # Numeric order; the code itself breaks ties such as at0.1 and at0000.1.
    return tuple(int(part) for part in code[2:].split(".")), code


def _without_comment(line: str) -> tuple[str, str]:
    """Split a cADL line into code and its ``--`` comment, outside strings and regexes."""
    in_string = in_regex = False
    for index, char in enumerate(line):
        if char == '"' and not in_regex:
            in_string = not in_string
        elif char == "/" and not in_string and (in_regex or line[index - 1 : index] in "{ |"):
            in_regex = not in_regex
        elif line.startswith("--", index) and not in_string and not in_regex:
            return line[:index], line[index + 2 :].strip()
    return line, ""


def _brace_balance(code: str) -> int:
    balance = 0
    in_string = in_regex = False
    for index, char in enumerate(code):
        if char == '"' and not in_regex:
            in_string = not in_string
        elif char == "/" and not in_string and (in_regex or code[index - 1 : index] in "{ |"):
            in_regex = not in_regex
        elif not in_string and not in_regex:
            balance += {"{": 1, "}": -1}.get(char, 0)
    return balance


def definition_nodes(adl: str) -> list[dict[str, Any]]:
    """Return every object node with an at-code in the definition, as manifest rows.

    Each row has the node's path (``/data[at0001]/items[at0002]``, the root is
    ``/``), its RM type, its occurrences as written (``1..1`` when not
    constrained), its text from the definition comment, and for a slot
    (``allow_archetype``) the include patterns.
    """
    definition = _section(strip_bom(adl), "definition")
    # Each frame is ("attribute", name) or ("object", code or None).
    frames: list[tuple[str, str | None]] = []
    nodes: list[_Node] = []
    open_slot: _Node | None = None
    for raw in definition.splitlines():
        code, comment = _without_comment(raw)
        stripped = code.strip()
        if not stripped:
            continue
        if open_slot is not None:
            include = _INCLUDE.search(stripped)
            if include:
                open_slot.includes.append(include.group(1))
        balance = _brace_balance(stripped)
        attribute = _ATTRIBUTE.match(stripped)
        obj = _OBJECT.match(stripped)
        if (obj and "matches" in stripped) or (obj and stripped.startswith("allow_archetype")):
            rm_type, at_code = obj.group(1), obj.group(2)
            if at_code is not None:
                path = _path(frames, at_code)
                occurrences = _OCCURRENCES.search(stripped)
                node = _Node(
                    path=path,
                    rm_type=rm_type,
                    occurrences=occurrences.group(1).strip() if occurrences else "1..1",
                    text=comment,
                    slot=stripped.startswith("allow_archetype"),
                )
                nodes.append(node)
                if node.slot:
                    open_slot = node
            if balance > 0:
                frames.append(("object", at_code))
        elif attribute and balance > 0 and attribute.group(1) not in {"include", "exclude"}:
            frames.append(("attribute", attribute.group(1)))
        elif balance > 0:
            frames.append(("other", None))
        for _ in range(-balance):
            if frames:
                popped = frames.pop()
                if popped[0] == "object" and open_slot is not None:
                    open_slot = None
    rows = []
    for node in nodes:
        row: dict[str, Any] = {
            "path": node.path,
            "rm_type": node.rm_type,
            "occurrences": node.occurrences,
            "text": node.text,
        }
        if node.slot:
            row["slot_includes"] = node.includes
        rows.append(row)
    return rows


def _path(frames: list[tuple[str, str | None]], at_code: str) -> str:
    """Return the path of a node with ``at_code`` below the open ``frames``."""
    parts = []
    pending_attribute: str | None = None
    for kind, value in frames:
        if kind == "attribute":
            pending_attribute = value
        elif kind == "object" and pending_attribute is not None:
            parts.append(f"/{pending_attribute}[{value}]" if value else f"/{pending_attribute}")
            pending_attribute = None
    if pending_attribute is None:
        return "/"
    return "".join(parts) + f"/{pending_attribute}[{at_code}]"


def opt_archetype_ids(opt_xml: bytes) -> set[str]:
    """Return the archetype IDs of every archetype root in an operational template."""
    root = ET.fromstring(opt_xml)
    found = set()
    for element in root.iter():
        if element.get(_XSI_TYPE) == "C_ARCHETYPE_ROOT":
            value = element.find(f"{_OPT}archetype_id/{_OPT}value")
            if value is not None and value.text:
                found.add(value.text.strip())
    definition = root.find(f"{_OPT}definition/{_OPT}archetype_id/{_OPT}value")
    if definition is not None and definition.text:
        found.add(definition.text.strip())
    return found


def detailed_archetypes(templates: Path, spec: Path) -> set[str]:
    """Return the archetype IDs the committed OPTs and the template spec name."""
    names: set[str] = set()
    for opt in sorted(templates.glob("*.opt")):
        names |= opt_archetype_ids(opt.read_bytes())
    if spec.exists():
        names |= set(ARCHETYPE_ID.findall(spec.read_text(encoding="utf-8")))
    return names


def _git(mirror: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "-C", str(mirror), *args], check=True, capture_output=True, input=stdin
    ).stdout


def adl_blobs(mirror: Path, commit: str) -> Iterator[tuple[str, str, bytes]]:
    """Yield (path, blob ID, bytes) of every ``.adl`` file at ``commit``."""
    listing = _git(mirror, "ls-tree", "-r", "--full-tree", commit).decode("utf-8")
    entries = []
    for line in listing.splitlines():
        meta, path = line.split("\t", 1)
        _mode, kind, blob = meta.split()
        if kind == "blob" and path.endswith(".adl"):
            entries.append((path, blob))
    batch = _git(
        mirror, "cat-file", "--batch", stdin="".join(f"{b}\n" for _, b in entries).encode()
    )
    offset = 0
    for path, blob in entries:
        header_end = batch.index(b"\n", offset)
        _blob, _kind, size = batch[offset:header_end].decode().split()
        start = header_end + 1
        data = batch[start : start + int(size)]
        offset = start + int(size) + 1
        yield path, blob, data


def build_manifest(
    files: Iterable[tuple[str, str, bytes]], commit: str, commit_date: str, detailed: set[str]
) -> dict[str, Any]:
    """Return the manifest for the ADL ``files`` of ``commit``."""
    archetypes: dict[str, dict[str, Any]] = {}
    for path, blob, data in files:
        adl = data.decode("utf-8-sig")
        archetype_id = archetype_id_of(adl)
        if not path.endswith(f"/{archetype_id}.adl"):
            raise ValueError(f"{path}: header declares {archetype_id}")
        if archetype_id in archetypes:
            raise ValueError(f"{archetype_id} is in the mirror twice")
        revision = _REVISION.search(adl)
        lifecycle = _LIFECYCLE.search(adl)
        entry: dict[str, Any] = {
            "path": path,
            "git_blob": blob,
            "sha256": hashlib.sha256(data).hexdigest(),
            "revision": revision.group(1) if revision else None,
            "lifecycle_state": lifecycle.group(1) if lifecycle else None,
            "term_codes": term_codes(adl),
        }
        if archetype_id in detailed:
            texts = english_texts(adl)
            nodes = definition_nodes(adl)
            for node in nodes:
                code = node["path"].rsplit("[", 1)[-1].rstrip("]") if node["path"] != "/" else None
                if code in texts:
                    node["text"] = texts[code]
            entry["nodes"] = nodes
        archetypes[archetype_id] = entry
    return {
        "description": (
            "Archetypes of the openEHR CKM mirror at the pinned commit. "
            "Generated by scripts/build_ckm_manifest.py; do not edit by hand."
        ),
        "repository": MIRROR_URL,
        "commit": commit,
        "commit_date": commit_date,
        "licence_note": (
            "The mirror's LICENSE file names CC BY-SA 3.0 Unported; the archetype files "
            "themselves state CC BY-SA 4.0. See third_party/ckm/ATTRIBUTION.md."
        ),
        "adl_file_count": len(archetypes),
        "detailed": sorted(detailed & archetypes.keys()),
        "archetypes": dict(sorted(archetypes.items())),
    }


def render(manifest: dict[str, Any]) -> str:
    """Return the manifest as the exact text that is committed."""
    return json.dumps(manifest, indent=1, ensure_ascii=False, sort_keys=False) + "\n"


def clone(directory: Path, commit: str) -> Path:
    """Fetch only ``commit`` of the mirror into ``directory`` and return it."""
    directory.mkdir(parents=True, exist_ok=True)
    if not (directory / ".git").exists():
        subprocess.run(["git", "init", "-q", str(directory)], check=True)
        _git(directory, "remote", "add", "origin", MIRROR_URL)
    _git(directory, "fetch", "-q", "--depth", "1", "origin", commit)
    return directory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--mirror", type=Path, help="existing clone with the pinned commit")
    source.add_argument("--clone-into", type=Path, help="directory to fetch the mirror into")
    parser.add_argument("--commit", default=MIRROR_COMMIT)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--templates", type=Path, default=DEFAULT_TEMPLATES)
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC)
    parser.add_argument("--verify", action="store_true", help="compare, do not write")
    args = parser.parse_args(argv)

    mirror = args.mirror if args.mirror else clone(args.clone_into, args.commit)
    commit = _git(mirror, "rev-parse", f"{args.commit}^{{commit}}").decode().strip()
    commit_date = _git(mirror, "show", "-s", "--format=%cI", commit).decode().strip()
    detailed = detailed_archetypes(args.templates, args.spec)
    text = render(build_manifest(adl_blobs(mirror, commit), commit, commit_date, detailed))
    if args.verify:
        if args.manifest.read_text(encoding="utf-8") != text:
            print(f"{args.manifest} does not match the mirror at {commit}", file=sys.stderr)
            return 1
        print(f"{args.manifest} matches the mirror at {commit}")
        return 0
    args.manifest.write_text(text, encoding="utf-8")
    print(f"wrote {args.manifest}: {text.count(chr(10))} lines")
    return 0


if __name__ == "__main__":
    sys.exit(main())
