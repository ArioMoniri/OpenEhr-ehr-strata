#!/usr/bin/env python3
"""Fail when a test is skipped or expected to fail without naming an issue.

The Definition of Done allows no skipped or xfail test without an issue number
in the reason. This script reads Python files with ``ast`` and reports every
``pytest.mark.skip``, ``pytest.mark.skipif`` and ``pytest.mark.xfail`` (as a
decorator, in ``pytestmark`` or in ``pytest.param(marks=...)``) and every
``pytest.skip(...)`` and ``pytest.xfail(...)`` call whose reason is not a string
literal containing ``#<digits>``. In an f-string only the literal parts count,
so the issue number has to be written out. ``#0`` is not an issue number.

Usage: ``python scripts/check_skips.py [PATH ...]`` (default: ``tests``).
Exit status is 0 when clean and 1 otherwise. Standard library only.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

ISSUE_REFERENCE = re.compile(r"#[1-9]\d*")
MARKS = frozenset({"skip", "skipif", "xfail"})
IMPERATIVE = frozenset({"skip", "xfail"})
# Names whose first positional argument is the reason. For ``skipif`` and
# ``mark.xfail`` the first positional argument is the condition.
REASON_IS_FIRST_POSITIONAL = frozenset({"mark.skip", "skip", "xfail"})
REASON_KEYWORDS = frozenset({"reason", "msg"})


@dataclass(frozen=True)
class Violation:
    """One skip or xfail that does not reference an issue."""

    path: str
    line: int
    column: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}:{self.column}: {self.message}"


def _kind(node: ast.expr) -> str | None:
    """Classify ``node`` as ``mark.<name>``, an imperative ``<name>`` or neither."""
    if not isinstance(node, ast.Attribute):
        return None
    base = node.value
    if node.attr in MARKS and (
        (isinstance(base, ast.Attribute) and base.attr == "mark")
        or (isinstance(base, ast.Name) and base.id == "mark")
    ):
        return f"mark.{node.attr}"
    if node.attr in IMPERATIVE and isinstance(base, ast.Name) and base.id == "pytest":
        return node.attr
    return None


def _literal_parts(node: ast.expr) -> list[str] | None:
    """Return the literal text of a string or f-string, or ``None`` otherwise.

    The parts of an f-string are kept separate so that an issue reference
    cannot be assembled across a placeholder.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [
            part.value
            for part in node.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        ]
    return None


def _reason(call: ast.Call, kind: str) -> ast.expr | None:
    """Return the expression that supplies the reason of ``call``, if any."""
    for keyword in call.keywords:
        if keyword.arg in REASON_KEYWORDS:
            return keyword.value
    if kind in REASON_IS_FIRST_POSITIONAL and call.args:
        return call.args[0]
    return None


def _problem(call: ast.Call, kind: str) -> str | None:
    """Describe what is wrong with the reason of ``call``, or return ``None``."""
    reason = _reason(call, kind)
    if reason is None:
        return "has no reason"
    parts = _literal_parts(reason)
    if parts is None:
        return "has a reason that is not a string literal"
    if not any(ISSUE_REFERENCE.search(part) for part in parts):
        return "has a reason without an issue number"
    return None


def find_violations(source: str, path: str) -> list[Violation]:
    """Return the violations in ``source``, ordered by position.

    Raises:
        SyntaxError: if ``source`` is not valid Python.
    """
    tree = ast.parse(source, filename=path)
    called: set[int] = set()
    violations: list[Violation] = []

    def report(node: ast.expr, kind: str, problem: str) -> None:
        name = f"pytest.{kind}"
        message = f"{name} {problem}; give a reason that names an issue, such as '#123'"
        violations.append(Violation(path, node.lineno, node.col_offset + 1, message))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            kind = _kind(node.func)
            if kind is None:
                continue
            called.add(id(node.func))
            problem = _problem(node, kind)
            if problem is not None:
                report(node, kind, problem)

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and id(node) not in called:
            kind = _kind(node)
            # A bare ``pytest.skip`` reference is not a skip; a bare mark is.
            if kind is not None and kind.startswith("mark."):
                report(node, kind, "has no reason")

    return sorted(violations, key=lambda v: (v.line, v.column))


def _python_files(paths: Sequence[str]) -> Iterator[Path]:
    """Yield the Python files named by ``paths``, walking directories.

    Hidden directories inside a given directory are not walked. The parents of
    the given directory are not considered, so a checkout below a dot-directory
    is still checked.
    """
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            yield from sorted(
                p
                for p in path.rglob("*.py")
                if not any(part.startswith(".") for part in p.relative_to(path).parts)
            )
        else:
            yield path


def main(argv: Sequence[str] | None = None) -> int:
    """Check the given paths and return the process exit status."""
    paths = list(sys.argv[1:] if argv is None else argv) or ["tests"]
    failed = False
    for file in _python_files(paths):
        try:
            source = file.read_text(encoding="utf-8")
            violations = find_violations(source, str(file))
        except (OSError, UnicodeDecodeError, SyntaxError) as error:
            print(f"{file}: cannot check: {error}")
            failed = True
            continue
        for violation in violations:
            print(violation)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
