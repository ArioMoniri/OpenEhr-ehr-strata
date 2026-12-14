"""Acceptance tests for the dependency licence check (issue 2, criteria 2 and 3).

Criterion 2: ``scripts/check_licences.py`` exits non-zero for a dependency
whose licence is not in the allow-list, tested with a fake distribution.
Criterion 3: the exceptions in ADR-0010 are the only non-permissive entries
allowed.

The fake distributions are ``*.dist-info`` directories written to a temporary
directory, which is what an installer leaves behind. Nothing is downloaded.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_licences.py"
ALLOWLIST = REPO_ROOT / "config" / "licence_allowlist.toml"
ADR = REPO_ROOT / "docs" / "adr" / "0010-licence-policy.md"

# ADR-0010: "MIT, BSD, Apache-2.0, PostgreSQL, PSF, ISC, 0BSD, Zlib or
# CC0-1.0", as SPDX identifiers. Python-2.0 and Python-2.0.1 are the SPDX names
# of the PSF licence stack.
ADR_PERMISSIVE = re.compile(
    r"^(MIT|BSD-2-Clause|BSD-3-Clause|Apache-2\.0|PostgreSQL|PSF-2\.0|Python-2\.0(\.1)?|ISC"
    r"|0BSD|Zlib|CC0-1\.0)$"
)
# The Python distributions ADR-0010 excepts for development only.
ADR_EXCEPTIONS = {"hypothesis": "MPL-2.0", "pathspec": "MPL-2.0"}
# The runtime exceptions of ADR-0010: name -> (licence, the one extra it is limited to).
ADR_RUNTIME_EXCEPTIONS = {"tqdm": ("MPL-2.0 AND MIT", "model2vec")}

GPL_CLASSIFIER = "License :: OSI Approved :: GNU General Public License v3 (GPLv3)"
MIT_CLASSIFIER = "License :: OSI Approved :: MIT License"
BSD_CLASSIFIER = "License :: OSI Approved :: BSD License"
MPL_CLASSIFIER = "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)"

MIT_TEXT = """MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction.
"""


def add_distribution(
    site: Path,
    name: str,
    *,
    version: str = "1.0.0",
    expression: str | None = None,
    licence: str | None = None,
    classifiers: tuple[str, ...] = (),
    requires: tuple[str, ...] = (),
) -> None:
    """Write a fake installed distribution to ``site``."""
    lines = ["Metadata-Version: 2.4", f"Name: {name}", f"Version: {version}"]
    if expression is not None:
        lines.append(f"License-Expression: {expression}")
    if licence is not None:
        first, *rest = licence.splitlines()
        lines.append(f"License: {first}")
        lines.extend(f"        {line}" for line in rest)
    lines.extend(f"Classifier: {classifier}" for classifier in classifiers)
    lines.extend(f"Requires-Dist: {requirement}" for requirement in requires)
    folder = site / f"{name.replace('-', '_')}-{version}.dist-info"
    folder.mkdir(parents=True)
    (folder / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")


class Project:
    """A fake project: a ``pyproject.toml`` and a directory of distributions."""

    def __init__(
        self, root: Path, *dependencies: str, optional: dict[str, list[str]] | None = None
    ) -> None:
        self.site = root / "site-packages"
        self.site.mkdir()
        self.pyproject = root / "pyproject.toml"
        listed = ", ".join(f'"{dependency}"' for dependency in dependencies)
        text = f'[project]\nname = "fake-project"\nversion = "0"\ndependencies = [{listed}]\n'
        if optional:
            text += "\n[project.optional-dependencies]\n"
            for extra, requirements in optional.items():
                text += f"{extra} = {requirements!r}\n".replace("'", '"')
        self.pyproject.write_text(text, encoding="utf-8")
        add_distribution(
            self.site,
            "fake-project",
            version="0",
            expression="Apache-2.0",
            requires=dependencies,
        )

    def add(self, name: str, **fields: Any) -> None:
        add_distribution(self.site, name, **fields)

    def check(self) -> subprocess.CompletedProcess[str]:
        assert SCRIPT.is_file(), "scripts/check_licences.py does not exist"
        assert ALLOWLIST.is_file(), "config/licence_allowlist.toml does not exist"
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--pyproject",
                str(self.pyproject),
                "--allowlist",
                str(ALLOWLIST),
                "--path",
                str(self.site),
            ],
            capture_output=True,
            text=True,
            check=False,
        )


@pytest.fixture
def project(tmp_path: Path) -> Project:
    """A project whose only runtime dependency is the MIT-licensed ``alpha``."""
    fake = Project(tmp_path, "alpha==1.0.0")
    fake.add("alpha", expression="MIT")
    return fake


@pytest.fixture(scope="module")
def checker() -> ModuleType:
    assert SCRIPT.is_file(), "scripts/check_licences.py does not exist"
    spec = importlib.util.spec_from_file_location("check_licences", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def allowlist() -> dict[str, Any]:
    assert ALLOWLIST.is_file(), "config/licence_allowlist.toml does not exist"
    with ALLOWLIST.open("rb") as handle:
        return tomllib.load(handle)


def offenders(result: subprocess.CompletedProcess[str]) -> str:
    """Return the part of the output that lists the offending distributions."""
    assert result.returncode == 1, result.stdout + result.stderr
    return result.stderr


# --- criterion 2: a licence outside the allow-list fails --------------------


def test_permissive_dependencies_pass(project: Project) -> None:
    project.add("beta", expression="BSD-3-Clause")
    result = project.check()
    assert result.returncode == 0, result.stdout + result.stderr


def test_runtime_dependency_outside_the_allow_list_fails(tmp_path: Path) -> None:
    fake = Project(tmp_path, "copyleft==2.1.0")
    fake.add("copyleft", version="2.1.0", expression="GPL-3.0-or-later")
    listed = offenders(fake.check())
    assert "copyleft" in listed
    assert "2.1.0" in listed
    assert "GPL-3.0-or-later" in listed
    assert "runtime" in listed


def test_development_dependency_outside_the_allow_list_fails(project: Project) -> None:
    project.add("devtool", expression="AGPL-3.0-only")
    listed = offenders(project.check())
    assert "devtool" in listed
    assert "development" in listed


def test_every_offender_is_listed(project: Project) -> None:
    project.add("first", expression="GPL-2.0-only")
    project.add("second", expression="LGPL-3.0-only")
    listed = offenders(project.check())
    assert "first" in listed
    assert "second" in listed
    assert "alpha" not in listed


def test_transitive_runtime_dependency_is_checked_as_runtime(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha==1.0.0")
    fake.add("alpha", expression="MIT", requires=("Middle_Layer>=1",))
    fake.add("middle-layer", expression="MIT", requires=("hypothesis (>=6)",))
    # Allowed for development only, so it must fail once it is reachable at runtime.
    fake.add("hypothesis", expression="MPL-2.0")
    listed = offenders(fake.check())
    assert "hypothesis" in listed
    assert "runtime" in listed


def test_distribution_without_a_licence_fails(project: Project) -> None:
    project.add("mystery")
    listed = offenders(project.check())
    assert "mystery" in listed
    assert "could not be determined" in listed


def test_unknown_placeholder_is_not_a_licence(project: Project) -> None:
    project.add("placeholder", licence="UNKNOWN")
    listed = offenders(project.check())
    assert "placeholder" in listed
    assert "could not be determined" in listed


def test_direct_dependency_that_is_not_installed_fails(tmp_path: Path) -> None:
    fake = Project(tmp_path, "absent==1.0.0")
    listed = offenders(fake.check())
    assert "absent" in listed
    assert "not installed" in listed


def test_transitive_runtime_dependency_that_is_not_installed_fails(tmp_path: Path) -> None:
    # `alpha` needs `absent` unconditionally, so a complete environment has it.
    fake = Project(tmp_path, "alpha==1.0.0")
    fake.add("alpha", expression="MIT", requires=("absent>=2",))
    listed = offenders(fake.check())
    assert "absent" in listed
    assert "not installed" in listed
    assert "runtime" in listed


def test_requested_extra_that_is_not_installed_fails(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha[speed]==1.0.0")
    fake.add("alpha", expression="MIT", requires=('absent>=2; extra == "speed"',))
    listed = offenders(fake.check())
    assert "absent" in listed
    assert "not installed" in listed


@pytest.mark.parametrize(
    "requirement",
    [
        'absent>=2; python_version < "3.0"',
        'absent>=2; sys_platform == "win32"',
        'absent>=2; extra == "unrequested"',
        'absent>=2; extra == "speed" and sys_platform == "win32"',
    ],
)
def test_missing_requirement_behind_a_marker_is_not_an_offender(
    tmp_path: Path, requirement: str
) -> None:
    # Environment markers cannot be evaluated with the standard library, so a
    # requirement behind one may legitimately be absent on this platform.
    fake = Project(tmp_path, "alpha[speed]==1.0.0")
    fake.add("alpha", expression="MIT", requires=(requirement,))
    result = fake.check()
    assert result.returncode == 0, result.stdout + result.stderr


def test_optional_dependency_is_checked_as_runtime(tmp_path: Path) -> None:
    # An extra of this project is shipped to whoever installs it, so the
    # development-only exception must not cover it.
    fake = Project(tmp_path, "alpha==1.0.0", optional={"fuzz": ["hypothesis==6.0.0"]})
    fake.add("alpha", expression="MIT")
    fake.add("hypothesis", version="6.0.0", expression="MPL-2.0")
    listed = offenders(fake.check())
    assert "hypothesis" in listed
    assert "runtime" in listed


def test_optional_dependency_that_is_not_installed_fails(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha==1.0.0", optional={"gpu": ["absent==1.0.0"]})
    fake.add("alpha", expression="MIT")
    listed = offenders(fake.check())
    assert "absent" in listed
    assert "not installed" in listed


def test_extra_that_refers_to_the_project_itself_is_followed(tmp_path: Path) -> None:
    fake = Project(
        tmp_path,
        "alpha==1.0.0",
        optional={"fuzz": ["hypothesis==6.0.0"], "all": ["fake-project[fuzz]"]},
    )
    fake.add("alpha", expression="MIT")
    fake.add("hypothesis", version="6.0.0", expression="MPL-2.0")
    listed = offenders(fake.check())
    assert "hypothesis" in listed
    assert "fake-project" not in listed


def test_distribution_without_a_name_fails(project: Project) -> None:
    folder = project.site / "nameless-1.0.0.dist-info"
    folder.mkdir()
    (folder / "METADATA").write_text(
        "Metadata-Version: 2.4\nVersion: 1.0.0\nLicense-Expression: MIT\n", encoding="utf-8"
    )
    listed = offenders(project.check())
    assert "no Name" in listed
    assert "nameless-1.0.0.dist-info" in listed


# --- criterion 3: named development-only exceptions -------------------------


def test_named_exception_passes_as_a_development_dependency(project: Project) -> None:
    project.add("hypothesis", expression="MPL-2.0")
    project.add("pathspec", classifiers=(MPL_CLASSIFIER,))
    result = project.check()
    assert result.returncode == 0, result.stdout + result.stderr
    # The exceptions that were used are reported, never applied silently.
    assert "hypothesis" in result.stdout
    assert "pathspec" in result.stdout
    assert "exception" in result.stdout


def test_exception_does_not_cover_another_distribution(project: Project) -> None:
    project.add("lookalike", expression="MPL-2.0")
    assert "lookalike" in offenders(project.check())


def test_exception_does_not_cover_a_runtime_dependency(tmp_path: Path) -> None:
    fake = Project(tmp_path, "hypothesis==6.0.0")
    fake.add("hypothesis", version="6.0.0", expression="MPL-2.0")
    listed = offenders(fake.check())
    assert "hypothesis" in listed
    assert "runtime" in listed


def test_exception_does_not_cover_a_different_licence(project: Project) -> None:
    project.add("hypothesis", expression="AGPL-3.0-only")
    assert "hypothesis" in offenders(project.check())


def test_extra_of_a_runtime_dependency_is_development_only(project: Project) -> None:
    # `alpha` needs hypothesis only for its own "test" extra, which the
    # project does not request, so hypothesis is not part of the runtime set.
    shutil.rmtree(project.site / "alpha-1.0.0.dist-info")
    project.add("alpha", expression="MIT", requires=('hypothesis>=6; extra == "test"',))
    project.add("hypothesis", expression="MPL-2.0")
    result = project.check()
    assert result.returncode == 0, result.stdout + result.stderr


def test_requested_extra_is_part_of_the_runtime_set(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha[test]==1.0.0")
    fake.add("alpha", expression="MIT", requires=('hypothesis>=6; extra == "test"',))
    fake.add("hypothesis", expression="MPL-2.0")
    listed = offenders(fake.check())
    assert "hypothesis" in listed
    assert "runtime" in listed


def test_allow_list_holds_only_the_licences_named_in_the_adr(allowlist: dict[str, Any]) -> None:
    permissive = allowlist["permissive"]["spdx"]
    assert permissive, "the allow-list is empty"
    for identifier in permissive:
        assert ADR_PERMISSIVE.match(identifier), f"{identifier} is not permissive under ADR-0010"


def test_legacy_names_resolve_to_spdx_identifiers(allowlist: dict[str, Any]) -> None:
    # A legacy name may translate to a licence that is not allowed (so that the
    # report names it), but never to something that is not an identifier.
    for legacy, identifier in allowlist["legacy_names"].items():
        assert re.match(r"^[A-Za-z0-9.+-]+$", identifier), f"{legacy!r} -> {identifier!r}"


def test_exceptions_are_exactly_those_in_the_adr(allowlist: dict[str, Any]) -> None:
    exceptions = allowlist["development_exception"]
    assert {entry["name"]: entry["licence"] for entry in exceptions} == ADR_EXCEPTIONS
    adr_lines = ADR.read_text(encoding="utf-8").splitlines()
    for entry in exceptions:
        assert entry["reason"].strip(), f"{entry['name']} has no reason"
        assert set(entry) == {"name", "licence", "reason"}
        recorded = [
            line
            for line in adr_lines
            if entry["name"] in line and entry["licence"] in line and "xception" in line
        ]
        assert recorded, f"ADR-0010 does not record the exception for {entry['name']}"


def test_unconfirmed_exception_is_marked_as_pending(allowlist: dict[str, Any]) -> None:
    # An exception counts as approved only when the ADR table has a row for it
    # with an approval date; any other exception must say that it is pending.
    adr_lines = ADR.read_text(encoding="utf-8").splitlines()
    approved = {
        entry["name"]
        for entry in allowlist["development_exception"]
        if any(
            line.startswith(f"| {entry['name']} |") and "xception approved 20" in line
            for line in adr_lines
        )
    }
    assert "hypothesis" in approved
    for entry in allowlist["development_exception"]:
        if entry["name"] in approved:
            continue
        assert "pending" in entry["reason"], f"{entry['name']}: the reason hides that it is pending"
        recorded = " ".join(
            line for line in adr_lines if entry["name"] in line or "not yet approved" in line
        )
        assert "pending the fellow's confirmation" in recorded
        assert "not yet approved" in recorded


def test_runtime_exceptions_are_exactly_those_in_the_adr(allowlist: dict[str, Any]) -> None:
    # Approved 2026-12-14: tqdm, limited to the optional embedding extra. Any
    # other runtime exception, or this one widened to another extra, fails.
    assert set(allowlist) == {
        "permissive",
        "legacy_names",
        "development_exception",
        "runtime_exception",
    }
    entries = allowlist["runtime_exception"]
    assert {e["name"]: (e["licence"], e["extra"]) for e in entries} == ADR_RUNTIME_EXCEPTIONS
    adr_lines = ADR.read_text(encoding="utf-8").splitlines()
    for entry in entries:
        assert set(entry) == {"name", "licence", "extra", "reason"}
        assert any(
            line.startswith(f"| {entry['name']} |")
            and entry["licence"] in line
            and f"`{entry['extra']}`" in line
            and "xception approved 2026-12-14" in line
            for line in adr_lines
        ), f"ADR-0010 does not record the runtime exception for {entry['name']}"


# --- runtime exceptions limited to one extra (ADR-0010, 2026-12-14) ---------


TQDM = "MPL-2.0 AND MIT"


def test_runtime_exception_passes_inside_its_extra(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha==1.0.0", optional={"model2vec": ["tqdm==4.70.1"]})
    fake.add("alpha", expression="MIT")
    fake.add("tqdm", version="4.70.1", expression=TQDM)
    result = fake.check()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "tqdm" in result.stdout
    assert "exception" in result.stdout


def test_runtime_exception_passes_when_pulled_in_by_its_extra(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha==1.0.0", optional={"model2vec": ["model2vec==0.13.0"]})
    fake.add("alpha", expression="MIT")
    fake.add("model2vec", version="0.13.0", expression="MIT", requires=("tqdm",))
    fake.add("tqdm", version="4.70.1", expression=TQDM)
    result = fake.check()
    assert result.returncode == 0, result.stdout + result.stderr


def test_runtime_exception_does_not_cover_a_core_dependency(tmp_path: Path) -> None:
    fake = Project(tmp_path, "tqdm==4.70.1", optional={"model2vec": ["tqdm==4.70.1"]})
    fake.add("tqdm", version="4.70.1", expression=TQDM)
    listed = offenders(fake.check())
    assert "tqdm" in listed
    assert "model2vec" in listed


def test_runtime_exception_does_not_cover_a_core_transitive_dependency(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha==1.0.0")
    fake.add("alpha", expression="MIT", requires=("tqdm",))
    fake.add("tqdm", version="4.70.1", expression=TQDM)
    assert "tqdm" in offenders(fake.check())


def test_runtime_exception_does_not_cover_another_extra(tmp_path: Path) -> None:
    fake = Project(
        tmp_path,
        "alpha==1.0.0",
        optional={"model2vec": ["tqdm==4.70.1"], "gpu": ["tqdm==4.70.1"]},
    )
    fake.add("alpha", expression="MIT")
    fake.add("tqdm", version="4.70.1", expression=TQDM)
    assert "tqdm" in offenders(fake.check())


@pytest.mark.parametrize(
    "expression", ["GPL-3.0-only", "MPL-2.0", "MPL-2.0 AND GPL-3.0-only", "MIT AND MPL-2.0"]
)
def test_runtime_exception_does_not_cover_a_different_licence(
    tmp_path: Path, expression: str
) -> None:
    fake = Project(tmp_path, "alpha==1.0.0", optional={"model2vec": ["tqdm==4.70.1"]})
    fake.add("alpha", expression="MIT")
    fake.add("tqdm", version="4.70.1", expression=expression)
    assert "tqdm" in offenders(fake.check())


def test_runtime_exception_does_not_cover_a_development_dependency(tmp_path: Path) -> None:
    # The model2vec extra exists, but tqdm is reached only from a tool that is
    # not part of the runtime set.
    fake = Project(tmp_path, "alpha==1.0.0", optional={"model2vec": ["beta==1.0.0"]})
    fake.add("alpha", expression="MIT")
    fake.add("beta", expression="MIT")
    fake.add("devtool", expression="MIT", requires=("tqdm",))
    fake.add("tqdm", version="4.70.1", expression=TQDM)
    listed = offenders(fake.check())
    assert "tqdm" in listed
    assert "development" in listed


def test_runtime_exception_does_not_cover_an_unreached_distribution(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha==1.0.0", optional={"model2vec": ["beta==1.0.0"]})
    fake.add("alpha", expression="MIT")
    fake.add("beta", expression="MIT")
    fake.add("tqdm", version="4.70.1", expression=TQDM)
    assert "tqdm" in offenders(fake.check())


def test_runtime_exception_holds_through_an_extra_that_refers_to_the_project(
    tmp_path: Path,
) -> None:
    # `all = ["fake-project[model2vec]"]` stands for the model2vec extra's own
    # content (ADR-0010), so it does not count as another route to tqdm.
    fake = Project(
        tmp_path,
        "alpha==1.0.0",
        optional={"model2vec": ["tqdm==4.70.1"], "all": ["fake-project[model2vec]"]},
    )
    fake.add("alpha", expression="MIT")
    fake.add("tqdm", version="4.70.1", expression=TQDM)
    result = fake.check()
    assert result.returncode == 0, result.stdout + result.stderr


def test_runtime_exception_does_not_cover_another_distribution(tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha==1.0.0", optional={"model2vec": ["lookalike==1.0.0"]})
    fake.add("alpha", expression="MIT")
    fake.add("lookalike", expression=TQDM)
    assert "lookalike" in offenders(fake.check())


def test_runtime_exception_without_an_extra_is_rejected(
    checker: ModuleType, tmp_path: Path
) -> None:
    policy = tmp_path / "allowlist.toml"
    policy.write_text(
        '[permissive]\nspdx = ["MIT"]\n\n[[runtime_exception]]\n'
        'name = "tqdm"\nlicence = "MPL-2.0"\nreason = "x"\n',
        encoding="utf-8",
    )
    with pytest.raises(checker.PolicyError):
        checker.load_policy(policy)


def test_runtime_exception_with_a_blank_extra_is_rejected(
    checker: ModuleType, tmp_path: Path
) -> None:
    policy = tmp_path / "allowlist.toml"
    policy.write_text(
        '[permissive]\nspdx = ["MIT"]\n\n[[runtime_exception]]\n'
        'name = "tqdm"\nlicence = "MPL-2.0"\nextra = ""\nreason = "x"\n',
        encoding="utf-8",
    )
    with pytest.raises(checker.PolicyError):
        checker.load_policy(policy)


def test_name_in_both_exception_tables_is_rejected(checker: ModuleType, tmp_path: Path) -> None:
    policy = tmp_path / "allowlist.toml"
    policy.write_text(
        '[permissive]\nspdx = ["MIT"]\n\n[[development_exception]]\n'
        'name = "tqdm"\nlicence = "MPL-2.0"\nreason = "x"\n\n[[runtime_exception]]\n'
        'name = "tqdm"\nlicence = "MPL-2.0"\nextra = "model2vec"\nreason = "x"\n',
        encoding="utf-8",
    )
    with pytest.raises(checker.PolicyError):
        checker.load_policy(policy)


@pytest.mark.parametrize("identifier", ["0BSD", "Zlib", "CC0-1.0"])
def test_licences_added_on_2026_12_14_are_permissive(project: Project, identifier: str) -> None:
    project.add("beta", expression=identifier)
    result = project.check()
    assert result.returncode == 0, result.stdout + result.stderr


def test_numpy_expression_is_permissive(project: Project) -> None:
    # numpy 2.5.5 declares this expression (ADR-0006).
    project.add("numpy", expression="BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0")
    result = project.check()
    assert result.returncode == 0, result.stdout + result.stderr


# --- licence metadata: expression, legacy field, classifiers ----------------


@pytest.mark.parametrize(
    "expression",
    [
        "MIT",
        "mit",
        "Apache-2.0 OR BSD-2-Clause",
        "MIT OR GPL-3.0-only",
        "MIT AND BSD-3-Clause",
        "(MIT OR ISC) AND PSF-2.0",
        "GPL-2.0-only OR (Apache-2.0 AND MIT)",
    ],
)
def test_allowed_licence_expressions(project: Project, expression: str) -> None:
    project.add("subject", expression=expression)
    result = project.check()
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "expression",
    [
        "GPL-3.0-only",
        "MIT AND GPL-3.0-only",
        "MPL-2.0 OR LGPL-3.0-only",
        "(MIT OR ISC) AND MPL-2.0",
        "GPL-2.0-only WITH Classpath-exception-2.0",
        "Apache-2.0 WITH LLVM-exception",
        "MIT-0",
        "LicenseRef-Proprietary",
        "MIT OR",
        "MIT BSD-3-Clause",
        "(MIT",
    ],
)
def test_refused_licence_expressions(project: Project, expression: str) -> None:
    project.add("subject", expression=expression)
    assert "subject" in offenders(project.check())


@pytest.mark.parametrize(
    ("licence", "classifiers"),
    [
        ("MIT", ()),
        ("MIT License", ()),
        ("Apache 2.0", ()),
        ("BSD", (BSD_CLASSIFIER,)),
        (None, (MIT_CLASSIFIER,)),
        (None, ("License :: OSI Approved :: Apache Software License",)),
        ("Python-2.0.1", ("License :: OSI Approved :: Python Software Foundation License",)),
        # The full licence text in the legacy field says nothing a machine can
        # use; the classifier decides.
        (MIT_TEXT, (MIT_CLASSIFIER,)),
        ("x" * 101, (MIT_CLASSIFIER,)),
        # A pointer to the licence file names no licence, so it cannot
        # contradict the classifier. Only the exact phrases the script lists
        # are read this way; any other unrecognised text is refused below.
        ("see the LICENSE file", (MIT_CLASSIFIER,)),
        ("See LICENSE", (MIT_CLASSIFIER,)),
        ("LICENSE.txt", (MIT_CLASSIFIER,)),
        (None, ("License :: OSI Approved", MIT_CLASSIFIER)),
    ],
)
def test_allowed_legacy_metadata(
    project: Project, licence: str | None, classifiers: tuple[str, ...]
) -> None:
    project.add("subject", licence=licence, classifiers=classifiers)
    result = project.check()
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("licence", "classifiers"),
    [
        ("GPLv3", ()),
        ("Proprietary", ()),
        (None, (GPL_CLASSIFIER,)),
        (None, (MIT_CLASSIFIER, GPL_CLASSIFIER)),
        # The two legacy sources disagree: the stricter reading wins.
        ("GPL-3.0-only", (MIT_CLASSIFIER,)),
        ("MIT", (GPL_CLASSIFIER,)),
        # A short licence name the allow-list does not know is a licence claim
        # that cannot be read. It is never dropped in favour of the classifier.
        ("GNU General Public License v3", (MIT_CLASSIFIER,)),
        ("GPL v3", (MIT_CLASSIFIER,)),
        ("Dual licensed, see the website", (MIT_CLASSIFIER,)),
        ("GNU General Public License v3", ()),
        (None, ("License :: Other/Proprietary License",)),
        (None, ("License :: OSI Approved",)),
        (MIT_TEXT, ()),
        ("see the LICENSE file", ()),
    ],
)
def test_refused_legacy_metadata(
    project: Project, licence: str | None, classifiers: tuple[str, ...]
) -> None:
    project.add("subject", licence=licence, classifiers=classifiers)
    assert "subject" in offenders(project.check())


def test_unreadable_licence_name_is_named_in_the_report(project: Project) -> None:
    project.add("subject", licence="GNU General Public License v3", classifiers=(MIT_CLASSIFIER,))
    listed = offenders(project.check())
    assert "subject" in listed
    assert "GNU General Public License v3" in listed
    assert "could not be determined" in listed


def test_licence_expression_supersedes_legacy_metadata(project: Project) -> None:
    # PEP 639: when License-Expression is present the legacy fields are ignored.
    project.add("subject", expression="MIT", classifiers=(GPL_CLASSIFIER,))
    result = project.check()
    assert result.returncode == 0, result.stdout + result.stderr


# --- the functions behind the command ---------------------------------------


def test_check_returns_one_finding_per_distribution(checker: ModuleType, tmp_path: Path) -> None:
    fake = Project(tmp_path, "alpha==1.0.0")
    fake.add("alpha", expression="MIT", requires=("beta",))
    fake.add("beta", expression="ISC")
    fake.add("hypothesis", expression="MPL-2.0")
    fake.add("gamma", expression="GPL-3.0-only")

    findings = checker.check(
        checker.installed_distributions([str(fake.site)]),
        runtime_requirements=["alpha==1.0.0"],
        policy=checker.load_policy(ALLOWLIST),
        project_name="fake-project",
    )

    summary = {
        finding.name: (finding.scope, finding.status, finding.licence) for finding in findings
    }
    assert summary == {
        "alpha": ("runtime", "allowed", "MIT"),
        "beta": ("runtime", "allowed", "ISC"),
        "gamma": ("development", "refused", "GPL-3.0-only"),
        "hypothesis": ("development", "exception", "MPL-2.0"),
    }


def test_policy_file_with_an_unknown_key_is_rejected(checker: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(
        '[permissive]\nspdx = ["MIT"]\n\n[runtime_exception]\nname = "anything"\n',
        encoding="utf-8",
    )
    with pytest.raises(checker.PolicyError):
        checker.load_policy(path)


def test_exception_without_a_reason_is_rejected(checker: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(
        '[permissive]\nspdx = ["MIT"]\n\n'
        '[[development_exception]]\nname = "hypothesis"\nlicence = "MPL-2.0"\nreason = " "\n',
        encoding="utf-8",
    )
    with pytest.raises(checker.PolicyError):
        checker.load_policy(path)


# --- the real project -------------------------------------------------------


def test_installed_dependencies_of_this_project_pass() -> None:
    assert SCRIPT.is_file(), "scripts/check_licences.py does not exist"
    result = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pydantic" in result.stdout


def test_make_licences_runs_the_script() -> None:
    make = shutil.which("make")
    assert make is not None, "make is not installed"
    result = subprocess.run(
        [make, "--dry-run", "licences"], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "scripts/check_licences.py" in result.stdout
