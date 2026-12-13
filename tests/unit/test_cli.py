"""Unit tests for the ``strata`` command line (issue 5).

The upload against a real EHRbase is in ``tests/integration/test_templates.py``.
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest

from ehr_strata import cli


def test_strata_is_the_console_script(pyproject: dict[str, Any]) -> None:
    assert pyproject["project"]["scripts"] == {"strata": "ehr_strata.cli:main"}


def test_templates_upload_has_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["templates", "upload", "--help"])
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert "--directory" in out
    assert "--ehrbase-url" in out
    assert "third_party/ckm/templates" in out


def test_without_a_command_it_prints_usage_and_fails(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main([])
    assert exit_info.value.code == 2
    assert "usage: strata" in capsys.readouterr().err


def test_the_url_comes_from_the_option_then_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("STRATA_EHRBASE_URL", raising=False)
    assert cli.build_parser().parse_args(["templates", "upload"]).ehrbase_url == (
        "http://127.0.0.1:8080/ehrbase"
    )
    monkeypatch.setenv("STRATA_EHRBASE_URL", "http://127.0.0.1:1/ehrbase")
    assert cli.build_parser().parse_args(["templates", "upload"]).ehrbase_url == (
        "http://127.0.0.1:1/ehrbase"
    )
    args = cli.build_parser().parse_args(["templates", "upload", "--ehrbase-url", "http://h/e"])
    assert args.ehrbase_url == "http://h/e"


def test_an_empty_directory_fails_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["templates", "upload", "--directory", str(tmp_path)])
    assert code == 1
    err = capsys.readouterr().err
    assert "no operational template" in err
    assert "Traceback" not in err


def test_an_unreachable_server_fails_without_a_traceback(
    repo_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A port nothing listens on: the connection is refused.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    code = cli.main(
        [
            "templates",
            "upload",
            "--directory",
            str(repo_root / "third_party/ckm/templates"),
            "--ehrbase-url",
            f"http://127.0.0.1:{port}/ehrbase",
        ]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "error:" in err
    assert "Traceback" not in err
