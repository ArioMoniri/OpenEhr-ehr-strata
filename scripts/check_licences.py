#!/usr/bin/env python3
"""Check the licences of the installed dependencies against ADR-0010.

Usage::

    python scripts/check_licences.py [--pyproject FILE] [--allowlist FILE] [--path DIR ...]

Every installed distribution is put in one of two groups:

* **runtime**: the transitive closure of ``project.dependencies`` and of
  every extra in ``project.optional-dependencies`` in ``pyproject.toml``.
  These must carry a licence from the permissive allow-list.
* **development**: everything else that is installed (test tools, linters and
  what they pull in). These must carry a permissive licence too, unless the
  distribution is named as a development-only exception in the allow-list
  file and still declares the licence the exception was granted for.

A runtime distribution that is not permissive passes only if it is named as a
runtime exception in the allow-list, still declares the licence the exception
was granted for, and is reached only through the one extra the exception is
limited to: not from ``project.dependencies`` nor from any other extra.

The licence is read from the installed metadata: ``License-Expression``
(PEP 639) when present, otherwise the legacy ``License`` field and the
``License ::`` trove classifiers. A distribution whose licence cannot be
determined is an offender. So are a legacy ``License`` value that is neither a
known name nor an expression, a runtime requirement without an environment
marker that is not installed, and a distribution without a name.

The exit status is 0 when every distribution passes, 1 when there is at least
one offender (listed on standard error) and 2 for a usage or policy-file error.

Only the standard library is used, so the check cannot be broken by, or hide,
one of the dependencies it inspects.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PYPROJECT = REPO_ROOT / "pyproject.toml"
DEFAULT_ALLOWLIST = REPO_ROOT / "config" / "licence_allowlist.toml"

RUNTIME = "runtime"
DEVELOPMENT = "development"

ALLOWED = "allowed"
EXCEPTION = "exception"
REFUSED = "refused"

_POLICY_KEYS = {"permissive", "legacy_names", "development_exception", "runtime_exception"}
_EXCEPTION_KEYS = {"name", "licence", "reason"}
_RUNTIME_EXCEPTION_KEYS = {"name", "licence", "extra", "reason"}

_REQUIREMENT = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[(?P<extras>[^\]]*)\])?"
)
_EXTRA_MARKER = re.compile(
    r"""extra\s*==\s*["'](?P<a>[^"']+)["']|["'](?P<b>[^"']+)["']\s*==\s*extra"""
)
_EXPRESSION_TOKEN = re.compile(r"\s*(\(|\)|[A-Za-z0-9.+:-]+)")
_CLASSIFIER_PREFIX = "License ::"
# Classifiers that say a licence exists without saying which one.
_UNSPECIFIC_CLASSIFIERS = {"license :: osi approved", "license :: dfsg approved"}
# A legacy `License` field longer than this holds prose or the licence text.
_LEGACY_FIELD_LIMIT = 100
_PLACEHOLDERS = {"", "unknown", "none"}
# Legacy `License` values that point at the licence file instead of naming a
# licence. They claim nothing, so they cannot contradict a classifier. The
# list is deliberately exact: any other text that is not a known name is
# treated as a licence claim that could not be read, and refused.
_POINTERS = {
    "license",
    "license.txt",
    "license.md",
    "see license",
    "see license file",
    "see license.txt",
    "see the license file",
}


class PolicyError(ValueError):
    """The allow-list file is missing a key, has an unknown one or a bad value."""


class ExpressionError(ValueError):
    """A string is not a licence expression this script can read."""


@dataclass(frozen=True)
class DevelopmentException:
    """A distribution allowed for development despite a non-permissive licence."""

    name: str
    licence: str
    reason: str


@dataclass(frozen=True)
class RuntimeException:
    """A runtime distribution allowed despite a non-permissive licence, inside one extra."""

    name: str
    licence: str
    extra: str
    reason: str


@dataclass(frozen=True)
class Policy:
    """The contents of the allow-list file."""

    permissive: frozenset[str]
    legacy_names: dict[str, str]
    development_exceptions: dict[str, DevelopmentException]
    runtime_exceptions: dict[str, RuntimeException] = field(default_factory=dict)

    def permits(self, identifier: str) -> bool:
        """Return whether ``identifier`` is a permissive licence."""
        return identifier.casefold() in self.permissive


@dataclass(frozen=True)
class Finding:
    """The verdict for one distribution."""

    name: str
    version: str
    scope: str
    licence: str | None
    status: str
    note: str


def normalise(name: str) -> str:
    """Return the PEP 503 normalised form of a distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def load_policy(path: Path) -> Policy:
    """Read and validate the allow-list file at ``path``.

    Raises:
        PolicyError: if the file has an unknown key or a malformed entry. An
            unknown key is an error so that a new kind of exception cannot be
            added to the file without this script enforcing it.
    """
    with path.open("rb") as handle:
        try:
            data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as error:
            raise PolicyError(f"{path}: {error}") from error

    unknown = set(data) - _POLICY_KEYS
    if unknown:
        raise PolicyError(f"{path}: unknown key(s) {sorted(unknown)}")

    permissive = data.get("permissive", {})
    identifiers = permissive.get("spdx") if isinstance(permissive, dict) else None
    if (
        not isinstance(identifiers, list)
        or not identifiers
        or not all(isinstance(item, str) and item.strip() for item in identifiers)
        or set(permissive) != {"spdx"}
    ):
        raise PolicyError(f"{path}: [permissive] needs a non-empty list `spdx` and nothing else")

    legacy = data.get("legacy_names", {})
    if not isinstance(legacy, dict) or not all(
        isinstance(value, str) and value.strip() for value in legacy.values()
    ):
        raise PolicyError(f"{path}: [legacy_names] must map names to SPDX identifiers")

    exceptions: dict[str, DevelopmentException] = {}
    entries = data.get("development_exception", [])
    if not isinstance(entries, list):
        raise PolicyError(f"{path}: development_exception must be an array of tables")
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _EXCEPTION_KEYS:
            raise PolicyError(
                f"{path}: each development_exception needs exactly {sorted(_EXCEPTION_KEYS)}"
            )
        if not all(isinstance(value, str) and value.strip() for value in entry.values()):
            raise PolicyError(f"{path}: exception {entry.get('name')!r} has a blank field")
        name = normalise(entry["name"])
        if name in exceptions:
            raise PolicyError(f"{path}: development_exception {name!r} is listed twice")
        exceptions[name] = DevelopmentException(name, entry["licence"].strip(), entry["reason"])

    runtime: dict[str, RuntimeException] = {}
    entries = data.get("runtime_exception", [])
    if not isinstance(entries, list):
        raise PolicyError(f"{path}: runtime_exception must be an array of tables")
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _RUNTIME_EXCEPTION_KEYS:
            raise PolicyError(
                f"{path}: each runtime_exception needs exactly {sorted(_RUNTIME_EXCEPTION_KEYS)}"
            )
        if not all(isinstance(value, str) and value.strip() for value in entry.values()):
            raise PolicyError(f"{path}: exception {entry.get('name')!r} has a blank field")
        name = normalise(entry["name"])
        if name in runtime or name in exceptions:
            raise PolicyError(f"{path}: exception {name!r} is listed twice")
        runtime[name] = RuntimeException(
            name, entry["licence"].strip(), normalise(entry["extra"].strip()), entry["reason"]
        )
    return Policy(
        runtime_exceptions=runtime,
        permissive=frozenset(item.strip().casefold() for item in identifiers),
        legacy_names={key.strip().casefold(): value.strip() for key, value in legacy.items()},
        development_exceptions=exceptions,
    )


# --- licence expressions ----------------------------------------------------


def _tokenise(expression: str) -> list[str]:
    tokens: list[str] = []
    position = 0
    text = expression.strip()
    while position < len(text):
        match = _EXPRESSION_TOKEN.match(text, position)
        if match is None:
            raise ExpressionError(f"unexpected character at {text[position:]!r}")
        tokens.append(match.group(1))
        position = match.end()
    if not tokens:
        raise ExpressionError("empty expression")
    return tokens


class _ExpressionParser:
    """Recursive-descent evaluator for SPDX licence expressions.

    ``A OR B`` passes when either side passes (the licensee may choose),
    ``A AND B`` when both do. ``A WITH exception`` is treated as a licence of
    its own, so it passes only if that exact combination is allowed.
    """

    _OPERATORS = frozenset({"AND", "OR", "WITH"})

    def __init__(self, tokens: list[str], permits: Callable[[str], bool]) -> None:
        self._tokens = tokens
        self._permits = permits
        self._position = 0

    def evaluate(self) -> bool:
        result = self._or()
        if self._position != len(self._tokens):
            raise ExpressionError(f"unexpected {self._tokens[self._position]!r}")
        return result

    def _peek(self) -> str | None:
        return self._tokens[self._position] if self._position < len(self._tokens) else None

    def _operator(self, word: str) -> bool:
        token = self._peek()
        if token is not None and token.upper() == word:
            self._position += 1
            return True
        return False

    def _or(self) -> bool:
        result = self._and()
        while self._operator("OR"):
            # Evaluate the right-hand side first: it must be parsed either way.
            result = self._and() or result
        return result

    def _and(self) -> bool:
        result = self._with()
        while self._operator("AND"):
            result = self._with() and result
        return result

    def _with(self) -> bool:
        token = self._peek()
        if token == "(":
            self._position += 1
            result = self._or()
            if self._peek() != ")":
                raise ExpressionError("missing closing parenthesis")
            self._position += 1
            return result
        licence = self._identifier()
        if self._operator("WITH"):
            return self._permits(f"{licence} WITH {self._identifier()}")
        return self._permits(licence)

    def _identifier(self) -> str:
        token = self._peek()
        if token is None or token in "()" or token.upper() in self._OPERATORS:
            raise ExpressionError(f"expected a licence identifier, got {token!r}")
        self._position += 1
        return token


def expression_is_permitted(expression: str, permits: Callable[[str], bool]) -> bool:
    """Evaluate an SPDX licence expression against ``permits``.

    Raises:
        ExpressionError: if ``expression`` is not a well-formed expression.
    """
    return _ExpressionParser(_tokenise(expression), permits).evaluate()


def _is_expression(text: str) -> bool:
    try:
        expression_is_permitted(text, lambda _identifier: True)
    except ExpressionError:
        return False
    return True


def _is_compound(expression: str) -> bool:
    return len(_tokenise(expression)) > 1


# --- reading the licence of a distribution ----------------------------------


def declared_licence(
    dist: metadata.Distribution, legacy_names: dict[str, str]
) -> tuple[str | None, str]:
    """Return the licence expression ``dist`` declares, and where it came from.

    ``License-Expression`` supersedes everything else (PEP 639). Without it,
    every usable legacy source is combined with ``AND``, so that a
    distribution whose classifiers and ``License`` field disagree is judged by
    the stricter of the two.

    The legacy ``License`` field is free text. A value of several lines or of
    more than 100 characters is the licence text or prose, and a value in
    ``_POINTERS`` only refers to the licence file; both are ignored and the
    classifiers decide. Any other value is a licence claim: it must be a name
    from ``legacy_names`` or an SPDX expression. If it is neither, the licence
    is undetermined whatever the classifiers say, because a name this script
    cannot read (``GNU General Public License v3``) may contradict them.

    Returns:
        ``(expression, source)``; ``expression`` is ``None`` when nothing in
        the metadata identifies a licence.
    """
    meta = dist.metadata
    expression = (meta.get("License-Expression") or "").strip()
    if expression:
        return expression, "License-Expression"

    parts: list[str] = []
    sources: list[str] = []

    for classifier in meta.get_all("Classifier") or []:
        classifier = " ".join(classifier.split())
        if not classifier.startswith(_CLASSIFIER_PREFIX):
            continue
        key = classifier.casefold()
        if key in _UNSPECIFIC_CLASSIFIERS:
            continue
        # An unrecognised classifier becomes an identifier that no allow-list
        # contains, so the distribution is refused and the report names it.
        identifier = legacy_names.get(key) or "LicenseRef-" + re.sub(
            r"[^A-Za-z0-9.]+", "-", classifier.rsplit("::", 1)[1].strip()
        ).strip("-")
        if identifier not in parts:
            parts.append(identifier)
        if "classifier" not in sources:
            sources.append("classifier")

    field = (meta.get("License") or "").strip()
    key = " ".join(field.split()).casefold()
    is_claim = (
        key not in _PLACEHOLDERS
        and key not in _POINTERS
        and "\n" not in field
        and len(field) <= _LEGACY_FIELD_LIMIT
    )
    if is_claim:
        resolved = legacy_names.get(key)
        if resolved is None and _is_expression(field):
            resolved = field
        if resolved is None:
            return None, f"License field {field!r} is not a licence name the allow-list knows"
        if resolved not in parts:
            parts.append(resolved)
        sources.append("License field")

    if not parts:
        return None, "no usable licence metadata"
    if len(parts) == 1:
        return parts[0], " and ".join(sources)
    joined = " AND ".join(f"({part})" if _is_compound(part) else part for part in parts)
    return joined, " and ".join(sources)


# --- runtime closure --------------------------------------------------------


def _parse_requirement(requirement: str) -> tuple[str, frozenset[str], str]:
    """Split a requirement string into name, requested extras and marker."""
    match = _REQUIREMENT.match(requirement)
    if match is None:
        raise ValueError(f"cannot read the requirement {requirement!r}")
    extras = frozenset(
        normalise(extra.strip()) for extra in (match["extras"] or "").split(",") if extra.strip()
    )
    _, _, marker = requirement.partition(";")
    return normalise(match["name"]), extras, marker


def _applies(marker: str, extras: frozenset[str]) -> bool:
    """Return whether a requirement applies given the extras that were requested.

    Only ``extra`` markers are evaluated. Any other marker (Python version,
    platform) is taken to apply, which can only make the runtime set larger.
    """
    gated = {normalise(match["a"] or match["b"]) for match in _EXTRA_MARKER.finditer(marker)}
    return not gated or bool(gated & extras)


def _has_environment_marker(marker: str) -> bool:
    """Return whether ``marker`` constrains anything besides one extra."""
    marker = marker.strip()
    return bool(marker) and _EXTRA_MARKER.fullmatch(marker) is None


def runtime_closure(
    requirements: Iterable[str],
    installed: dict[str, metadata.Distribution],
    skip: str | None = None,
) -> tuple[set[str], set[str]]:
    """Return the runtime distributions and the required ones that are missing.

    The closure starts from ``requirements`` and follows ``Requires-Dist`` of
    each installed distribution. A requirement that applies and is not
    installed is reported as missing, at any depth, unless it carries an
    environment marker (Python version, platform): those cannot be evaluated
    with the standard library, so such a requirement may be absent for a good
    reason and is skipped.

    Args:
        requirements: the direct runtime requirements.
        installed: the installed distributions by normalised name.
        skip: a normalised name to leave out, namely the project itself when
            one of its extras refers to another.

    Returns:
        ``(runtime, missing)`` as sets of normalised names.
    """
    runtime: set[str] = set()
    missing: set[str] = set()
    followed: dict[str, frozenset[str] | None] = {}
    queue: list[tuple[str, frozenset[str]]] = []

    for requirement in requirements:
        name, extras, marker = _parse_requirement(requirement)
        if name == skip or not _applies(marker, frozenset()):
            continue
        if name in installed:
            queue.append((name, extras))
        elif not _has_environment_marker(marker):
            missing.add(name)

    while queue:
        name, extras = queue.pop()
        seen = followed.get(name)
        if seen is not None and extras <= seen:
            continue
        extras = extras | (seen or frozenset())
        followed[name] = extras
        runtime.add(name)
        for requirement in installed[name].requires or []:
            child, child_extras, marker = _parse_requirement(requirement)
            if child == skip or not _applies(marker, extras):
                continue
            if child in installed:
                queue.append((child, child_extras))
            elif not _has_environment_marker(marker):
                missing.add(child)

    return runtime, missing


# --- the check --------------------------------------------------------------


def installed_distributions(paths: Sequence[str] | None = None) -> list[metadata.Distribution]:
    """Return the distributions installed on ``paths`` (default: ``sys.path``)."""
    if paths is None:
        return list(metadata.distributions())
    return list(metadata.distributions(path=list(paths)))


def check(
    distributions: Iterable[metadata.Distribution],
    *,
    runtime_requirements: Iterable[str],
    policy: Policy,
    project_name: str | None = None,
    optional_requirements: Mapping[str, Iterable[str]] | None = None,
) -> list[Finding]:
    """Judge every distribution against ``policy``.

    Args:
        distributions: the installed distributions to judge.
        runtime_requirements: the project's direct runtime requirements:
            ``project.dependencies`` and every list in
            ``project.optional-dependencies``.
        policy: the allow-list.
        project_name: the project's own distribution, which is not judged.
        optional_requirements: ``project.optional-dependencies`` by extra.
            A runtime exception applies only to a distribution that is
            reached through its extra and through nothing else in
            ``runtime_requirements``; without this mapping no runtime
            exception applies.

    Returns:
        One finding per distribution, sorted by name, plus one for each
        runtime requirement that is not installed and one for each
        distribution that has no name.
    """
    own = normalise(project_name) if project_name else None
    installed: dict[str, metadata.Distribution] = {}
    findings: list[Finding] = []
    for dist in distributions:
        name = (dist.metadata.get("Name") or "").strip()
        if not name:
            # Nothing ties this metadata to a requirement, so it can be put in
            # neither group and its licence field proves nothing.
            location = Path(str(getattr(dist, "_path", "unknown location"))).name
            findings.append(
                Finding(
                    f"({location})",
                    dist.metadata.get("Version") or "-",
                    DEVELOPMENT,
                    None,
                    REFUSED,
                    "the installed metadata has no Name, so it cannot be checked",
                )
            )
        # The first distribution found for a name is the one Python imports.
        elif normalise(name) not in installed:
            installed[normalise(name)] = dist

    runtime, missing = runtime_closure(runtime_requirements, installed, skip=own)

    findings.extend(
        Finding(name, "-", RUNTIME, None, REFUSED, "is not installed, so it cannot be checked")
        for name in missing
    )
    requirements = list(runtime_requirements)
    groups = {
        normalise(extra): list(group) for extra, group in (optional_requirements or {}).items()
    }
    outside: dict[str, set[str]] = {}
    for extra in {exception.extra for exception in policy.runtime_exceptions.values()}:
        # Everything but the extra: the core dependencies and every other extra.
        rest = list(requirements)
        for requirement in groups.get(extra, []):
            if requirement in rest:
                rest.remove(requirement)
        outside[extra] = runtime_closure(rest, installed, skip=own)[0]
    for name, dist in installed.items():
        if name == own:
            continue
        scope = RUNTIME if name in runtime else DEVELOPMENT
        licence, source = declared_licence(dist, policy.legacy_names)
        finding = _judge(name, dist.version, scope, licence, source, policy)
        exception = policy.runtime_exceptions.get(name)
        if finding.status == REFUSED and exception is not None and licence is not None:
            finding = _judge_runtime_exception(
                finding, exception, licence, groups, outside.get(exception.extra, set())
            )
        findings.append(finding)
    return sorted(findings, key=lambda finding: finding.name)


def _judge(
    name: str, version: str, scope: str, licence: str | None, source: str, policy: Policy
) -> Finding:
    if licence is None:
        return Finding(
            name, version, scope, None, REFUSED, f"licence could not be determined ({source})"
        )
    try:
        permitted = expression_is_permitted(licence, policy.permits)
    except ExpressionError as error:
        return Finding(
            name, version, scope, licence, REFUSED, f"licence expression cannot be read: {error}"
        )
    if permitted:
        return Finding(name, version, scope, licence, ALLOWED, source)

    exception = policy.development_exceptions.get(name)
    if exception is None:
        return Finding(name, version, scope, licence, REFUSED, "licence is not in the allow-list")
    if scope != DEVELOPMENT:
        return Finding(
            name,
            version,
            scope,
            licence,
            REFUSED,
            "its exception covers development use only, but it is a runtime dependency",
        )
    if licence.casefold() != exception.licence.casefold():
        return Finding(
            name,
            version,
            scope,
            licence,
            REFUSED,
            f"its exception was granted for {exception.licence}, not for this licence",
        )
    return Finding(name, version, scope, licence, EXCEPTION, exception.reason)


def _judge_runtime_exception(
    finding: Finding,
    exception: RuntimeException,
    licence: str,
    groups: Mapping[str, list[str]],
    outside: set[str],
) -> Finding:
    """Apply a runtime exception to a distribution the allow-list refused."""

    def refuse(note: str) -> Finding:
        return Finding(finding.name, finding.version, finding.scope, licence, REFUSED, note)

    if finding.scope != RUNTIME or exception.extra not in groups:
        return refuse(
            f"its exception covers the `{exception.extra}` extra only, and it is not reached "
            "through that extra"
        )
    if licence.casefold() != exception.licence.casefold():
        return refuse(f"its exception was granted for {exception.licence}, not for this licence")
    if finding.name in outside:
        return refuse(
            f"its exception covers the `{exception.extra}` extra only, but it is also reached "
            "from the core dependencies or another extra"
        )
    return Finding(
        finding.name, finding.version, finding.scope, licence, EXCEPTION, exception.reason
    )


def _report(findings: Sequence[Finding]) -> int:
    width = max((len(finding.name) for finding in findings), default=0)
    for finding in findings:
        if finding.status != REFUSED:
            print(
                f"{finding.name:<{width}}  {finding.version:<12} {finding.scope:<11} "
                f"{finding.status:<9} {finding.licence}"
                + (f"  ({finding.note})" if finding.status == EXCEPTION else "")
            )
    offenders = [finding for finding in findings if finding.status == REFUSED]
    used = sum(1 for finding in findings if finding.status == EXCEPTION)
    passed = len(findings) - len(offenders)
    print(f"{passed} distribution(s) pass, {used} of them by an exception.")
    if not offenders:
        return 0
    print(f"{len(offenders)} distribution(s) fail the licence policy (ADR-0010):", file=sys.stderr)
    for finding in offenders:
        declared = f"{finding.licence}: " if finding.licence else ""
        print(
            f"  {finding.name} {finding.version} ({finding.scope} dependency): "
            f"{declared}{finding.note}",
            file=sys.stderr,
        )
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Run the check and return the process exit status."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    parser.add_argument(
        "--pyproject",
        type=Path,
        default=DEFAULT_PYPROJECT,
        help="project file whose project.dependencies define the runtime set",
    )
    parser.add_argument(
        "--allowlist", type=Path, default=DEFAULT_ALLOWLIST, help="licence allow-list file"
    )
    parser.add_argument(
        "--path",
        action="append",
        metavar="DIR",
        help="directory to read installed distributions from (repeatable; default: sys.path)",
    )
    arguments = parser.parse_args(argv)

    try:
        policy = load_policy(arguments.allowlist)
        with arguments.pyproject.open("rb") as handle:
            project = tomllib.load(handle).get("project", {})
        findings = check(
            installed_distributions(arguments.path),
            runtime_requirements=[
                *project.get("dependencies", []),
                *(
                    requirement
                    for group in project.get("optional-dependencies", {}).values()
                    for requirement in group
                ),
            ],
            policy=policy,
            project_name=project.get("name"),
            optional_requirements=project.get("optional-dependencies", {}),
        )
    except (OSError, ValueError) as error:
        print(f"check_licences: {error}", file=sys.stderr)
        return 2
    return _report(findings)


if __name__ == "__main__":
    sys.exit(main())
