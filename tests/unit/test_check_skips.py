"""Acceptance tests for the skip-marker lint rule (issue 1, criterion 4).

A ``skip``, ``skipif`` or ``xfail`` must name an issue (``#<digits>``) in its
reason. The samples below are source strings, so this file itself stays clean.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_skips.py"

GOOD_SAMPLES = {
    "no markers": """
import pytest

def test_plain():
    assert True
""",
    "skip with issue": """
import pytest

@pytest.mark.skip(reason="waiting for the loader, see #13")
def test_a():
    pass
""",
    "skip positional reason": """
import pytest

@pytest.mark.skip("blocked by #4")
def test_a():
    pass
""",
    "skipif with issue": """
import sys
import pytest

@pytest.mark.skipif(sys.platform == "win32", reason="#21: no Windows support yet")
def test_a():
    pass
""",
    "xfail with issue": """
import pytest

@pytest.mark.xfail(reason="known defect #7", strict=True)
def test_a():
    pass
""",
    "module pytestmark with issue": """
import pytest

pytestmark = pytest.mark.skip(reason="#3")
""",
    "param mark with issue": """
import pytest

@pytest.mark.parametrize("x", [pytest.param(1, marks=pytest.mark.xfail(reason="#9"))])
def test_a(x):
    pass
""",
    "imported mark with issue": """
from pytest import mark

@mark.skip(reason="#12 pending")
def test_a():
    pass
""",
    "imperative skip with issue": """
import pytest

def test_a():
    pytest.skip("service missing, #6")
""",
    "imperative xfail with issue": """
import pytest

def test_a():
    pytest.xfail(reason="#6")
""",
    "implicitly concatenated reason": """
import pytest

@pytest.mark.skip(reason="a long reason " "that ends with #40")
def test_a():
    pass
""",
    "f-string reason with a literal issue": """
import pytest

SERVICE = "loader"

@pytest.mark.skip(reason=f"waiting for {SERVICE}, see #13")
def test_a():
    pass
""",
    "other markers are ignored": """
import pytest

@pytest.mark.integration
@pytest.mark.parametrize("x", [1])
def test_a(x):
    pass
""",
}

BAD_SAMPLES = {
    "bare skip": (
        """
import pytest

@pytest.mark.skip
def test_a():
    pass
""",
        4,
    ),
    "skip without arguments": (
        """
import pytest

@pytest.mark.skip()
def test_a():
    pass
""",
        4,
    ),
    "skip reason without issue": (
        """
import pytest

@pytest.mark.skip(reason="flaky")
def test_a():
    pass
""",
        4,
    ),
    "skip positional reason without issue": (
        """
import pytest

@pytest.mark.skip("flaky")
def test_a():
    pass
""",
        4,
    ),
    "hash without digits": (
        """
import pytest

@pytest.mark.skip(reason="see issue # later")
def test_a():
    pass
""",
        4,
    ),
    "skipif without reason": (
        """
import sys
import pytest

@pytest.mark.skipif(sys.platform == "win32")
def test_a():
    pass
""",
        5,
    ),
    "skipif reason without issue": (
        """
import sys
import pytest

@pytest.mark.skipif(sys.platform == "win32", reason="no Windows")
def test_a():
    pass
""",
        5,
    ),
    "skipif string condition is not a reason": (
        """
import pytest

@pytest.mark.skipif("sys.version_info < (3, 99)  # 99")
def test_a():
    pass
""",
        4,
    ),
    "bare xfail": (
        """
import pytest

@pytest.mark.xfail
def test_a():
    pass
""",
        4,
    ),
    "xfail reason without issue": (
        """
import pytest

@pytest.mark.xfail(reason="broken", strict=True)
def test_a():
    pass
""",
        4,
    ),
    "module pytestmark without issue": (
        """
import pytest

pytestmark = pytest.mark.skip(reason="later")
""",
        4,
    ),
    "param mark without issue": (
        """
import pytest

@pytest.mark.parametrize(
    "x",
    [pytest.param(1, marks=pytest.mark.xfail(reason="broken"))],
)
def test_a(x):
    pass
""",
        6,
    ),
    "imported mark without issue": (
        """
from pytest import mark

@mark.skip(reason="pending")
def test_a():
    pass
""",
        4,
    ),
    "imperative skip without issue": (
        """
import pytest

def test_a():
    pytest.skip("service missing")
""",
        5,
    ),
    "imperative xfail without reason": (
        """
import pytest

def test_a():
    pytest.xfail()
""",
        5,
    ),
    "f-string reason with the issue only in a placeholder": (
        """
import pytest

ISSUE = 5

@pytest.mark.skip(reason=f"see #{ISSUE}")
def test_a():
    pass
""",
        6,
    ),
    "f-string reason without an issue": (
        """
import pytest

SERVICE = "loader"

@pytest.mark.xfail(reason=f"waiting for {SERVICE}")
def test_a():
    pass
""",
        6,
    ),
    "issue number zero": (
        """
import pytest

@pytest.mark.skip(reason="see #0")
def test_a():
    pass
""",
        4,
    ),
    "f-string issue number zero": (
        """
import pytest

SERVICE = "loader"

@pytest.mark.skip(reason=f"{SERVICE} #0")
def test_a():
    pass
""",
        6,
    ),
    "reason that is not a literal": (
        """
import pytest

REASON = "#5"

@pytest.mark.skip(reason=REASON)
def test_a():
    pass
""",
        6,
    ),
}


@pytest.fixture(scope="module")
def check_skips() -> ModuleType:
    """Load ``scripts/check_skips.py`` as a module."""
    assert SCRIPT.is_file(), f"{SCRIPT} is missing"
    spec = importlib.util.spec_from_file_location("check_skips", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", sorted(GOOD_SAMPLES))
def test_good_sample_has_no_violations(check_skips: ModuleType, name: str) -> None:
    assert check_skips.find_violations(GOOD_SAMPLES[name], "sample.py") == []


@pytest.mark.parametrize("name", sorted(BAD_SAMPLES))
def test_bad_sample_is_reported_once_at_its_line(check_skips: ModuleType, name: str) -> None:
    source, line = BAD_SAMPLES[name]
    violations = check_skips.find_violations(source, "sample.py")
    assert len(violations) == 1
    assert violations[0].path == "sample.py"
    assert violations[0].line == line


def test_every_marker_in_a_file_is_reported(check_skips: ModuleType) -> None:
    source = """
import pytest

@pytest.mark.skip
def test_a():
    pass

@pytest.mark.xfail(reason="broken")
def test_b():
    pass

@pytest.mark.skip(reason="#1")
def test_c():
    pass
"""
    violations = check_skips.find_violations(source, "sample.py")
    assert [v.line for v in violations] == [4, 8]


def test_main_passes_on_clean_tree(
    check_skips: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "test_ok.py").write_text(GOOD_SAMPLES["skip with issue"], encoding="utf-8")
    assert check_skips.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out == ""


def test_main_fails_and_reports_location(
    check_skips: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    bad = nested / "test_bad.py"
    bad.write_text(BAD_SAMPLES["skip reason without issue"][0], encoding="utf-8")
    (tmp_path / "test_ok.py").write_text(GOOD_SAMPLES["skip with issue"], encoding="utf-8")

    assert check_skips.main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert f"{bad}:4:" in out
    assert "skip" in out
    assert "test_ok.py" not in out


def test_main_checks_an_absolute_path_below_a_hidden_directory(
    check_skips: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A checkout can live under a dot-directory (a worktree, for example). Only
    # hidden directories inside the given path are skipped, never its parents.
    tests_dir = tmp_path / ".dot" / "co" / "tests"
    tests_dir.mkdir(parents=True)
    bad = tests_dir / "test_bad.py"
    bad.write_text(BAD_SAMPLES["bare skip"][0], encoding="utf-8")

    assert tests_dir.is_absolute()
    assert check_skips.main([str(tests_dir)]) == 1
    assert f"{bad}:4:" in capsys.readouterr().out


def test_main_skips_hidden_directories_inside_the_given_path(
    check_skips: ModuleType, tmp_path: Path
) -> None:
    hidden = tmp_path / "tests" / ".venv"
    hidden.mkdir(parents=True)
    (hidden / "test_vendored.py").write_text(BAD_SAMPLES["bare skip"][0], encoding="utf-8")
    assert check_skips.main([str(tmp_path / "tests")]) == 0


def test_main_accepts_a_single_file(check_skips: ModuleType, tmp_path: Path) -> None:
    bad = tmp_path / "test_bad.py"
    bad.write_text(BAD_SAMPLES["bare xfail"][0], encoding="utf-8")
    assert check_skips.main([str(bad)]) == 1


def test_main_fails_on_a_file_that_does_not_parse(
    check_skips: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "test_broken.py").write_text("def broken(:\n", encoding="utf-8")
    assert check_skips.main([str(tmp_path)]) == 1
    assert "test_broken.py" in capsys.readouterr().out


def test_main_fails_on_a_missing_path(check_skips: ModuleType, tmp_path: Path) -> None:
    assert check_skips.main([str(tmp_path / "absent")]) == 1


def test_script_runs_with_the_standard_library_only(tmp_path: Path) -> None:
    assert SCRIPT.is_file(), f"{SCRIPT} is missing"
    bad = tmp_path / "test_bad.py"
    bad.write_text(BAD_SAMPLES["bare skip"][0], encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert f"{bad}:4:" in result.stdout


def test_repository_tests_have_no_unreferenced_skips(check_skips: ModuleType) -> None:
    tests_dir = Path(__file__).resolve().parents[1]
    assert check_skips.main([str(tests_dir)]) == 0
