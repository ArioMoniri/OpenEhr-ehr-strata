"""Tests for ``scripts/use_containerd_image_store.py`` (issue 6).

The integration workflow runs the script as root on the hosted runner to
switch Docker Engine to the containerd image store before the images are
pulled (ADR-0018). It edits the daemon configuration and keeps every setting
the runner image already has.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "use_containerd_image_store.py"
FEATURE = "containerd-snapshotter"


@pytest.fixture(scope="module")
def store() -> ModuleType:
    assert SCRIPT.is_file(), "scripts/use_containerd_image_store.py does not exist"
    spec = importlib.util.spec_from_file_location("use_containerd_image_store", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("text", ["", "  \n", "{}"])
def test_an_empty_configuration_gets_the_feature(store: ModuleType, text: str) -> None:
    assert json.loads(store.enable(text)) == {"features": {FEATURE: True}}


def test_existing_settings_are_kept(store: ModuleType) -> None:
    current = {
        "exec-opts": ["native.cgroupdriver=cgroupfs"],
        "cgroup-parent": "/actions_job",
        "features": {"buildkit": True},
    }
    assert json.loads(store.enable(json.dumps(current))) == {
        "exec-opts": ["native.cgroupdriver=cgroupfs"],
        "cgroup-parent": "/actions_job",
        "features": {"buildkit": True, FEATURE: True},
    }


def test_a_disabled_feature_is_turned_on(store: ModuleType) -> None:
    text = json.dumps({"features": {FEATURE: False}})
    assert json.loads(store.enable(text))["features"] == {FEATURE: True}


def test_the_result_ends_with_a_newline(store: ModuleType) -> None:
    assert store.enable("{}").endswith("}\n")


@pytest.mark.parametrize("text", ["[]", '"x"', "{", '{"features": []}'])
def test_a_configuration_that_is_not_an_object_is_refused(store: ModuleType, text: str) -> None:
    with pytest.raises(ValueError, match="daemon configuration"):
        store.enable(text)


def test_main_writes_the_file_and_creates_it_when_missing(
    store: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "docker" / "daemon.json"
    assert store.main([str(path)]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == {"features": {FEATURE: True}}

    path.write_text(json.dumps({"cgroup-parent": "/actions_job"}), encoding="utf-8")
    assert store.main([str(path)]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "cgroup-parent": "/actions_job",
        "features": {FEATURE: True},
    }


def test_main_reports_a_broken_file_and_leaves_it_alone(
    store: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "daemon.json"
    path.write_text("{ not json", encoding="utf-8")
    assert store.main([str(path)]) == 1
    assert path.read_text(encoding="utf-8") == "{ not json"
    assert "daemon configuration" in capsys.readouterr().err
