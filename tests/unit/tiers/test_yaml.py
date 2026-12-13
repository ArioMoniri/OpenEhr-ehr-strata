"""Safe YAML reading shared by the rule and override loaders (review of PR #76).

A file of a few hundred bytes can describe, through aliases, a structure
with a billion values ("billion laughs"). PyYAML builds it cheaply, because an
alias is the same object, not a copy; what must not happen is a walk over the
expanded structure. Both loaders refuse such a file quickly, with a clear
error, and the limit is ``MAX_EXPANDED_VALUES`` (ADR-0019).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ehr_strata.contracts import RuleDocumentError
from ehr_strata.tiers import load_overrides, load_rules
from ehr_strata.tiers._yaml import MAX_EXPANDED_VALUES, expanded_size, structure_problem
from ehr_strata.tiers.overrides import OverrideDocumentError


def laughs(levels: int, width: int = 10) -> str:
    """An alias file whose last level expands to ``width ** (levels + 1)`` strings."""
    lines = [f"a0: &a0 [{', '.join(['x'] * width)}]"]
    for level in range(1, levels + 1):
        lines.append(f"a{level}: &a{level} [{', '.join([f'*a{level - 1}'] * width)}]")
    return "\n".join(lines) + "\n"


LOADERS: list[tuple[Callable[[Path], Any], type[Exception], str]] = [
    (load_overrides, OverrideDocumentError, "format: 1\noverrides: []\n"),
    (load_rules, RuleDocumentError, "version: '1'\nrules: []\n"),
]


@pytest.mark.parametrize(("loader", "error", "tail"), LOADERS, ids=["overrides", "rules"])
def test_a_billion_laughs_file_is_refused_quickly(
    tmp_path: Path, loader: Callable[[Path], Any], error: type[Exception], tail: str
) -> None:
    path = tmp_path / "laughs.yaml"
    path.write_text(laughs(8) + tail, encoding="utf-8")
    assert path.stat().st_size < 1024
    started = time.monotonic()
    with pytest.raises(error, match="expands to more than") as caught:
        loader(path)
    assert time.monotonic() - started < 10
    assert str(path) in str(caught.value)
    assert f"{MAX_EXPANDED_VALUES:,}" in str(caught.value)


@pytest.mark.parametrize(("loader", "error", "tail"), LOADERS, ids=["overrides", "rules"])
def test_a_file_with_a_few_shared_aliases_still_loads_or_fails_on_content(
    tmp_path: Path, loader: Callable[[Path], Any], error: type[Exception], tail: str
) -> None:
    # Three levels: 10 000 values, under the limit. The loader gets past the
    # structure check and refuses the unknown top-level keys, as before.
    path = tmp_path / "few.yaml"
    path.write_text(laughs(3) + tail, encoding="utf-8")
    with pytest.raises(error) as caught:
        loader(path)
    assert "expands to more than" not in str(caught.value)
    assert "refers to itself" not in str(caught.value)


def test_expanded_size_counts_shared_values_each_time_they_appear() -> None:
    leaf = ["x", "y"]
    middle = [leaf, leaf, leaf]
    assert expanded_size({"a": middle, "b": middle}) == 1 + 2 * (1 + 3 * (1 + 2))
    assert expanded_size("x") == 1
    assert expanded_size({}) == 1


def test_expanded_size_of_a_deep_alias_chain_is_fast() -> None:
    node: Any = ["x"] * 10
    for _ in range(60):
        node = [node] * 10
    started = time.monotonic()
    assert expanded_size(node) > 10**60
    assert time.monotonic() - started < 1


def test_a_cycle_is_reported_and_a_diamond_is_not() -> None:
    cyclic: list[Any] = []
    cyclic.append(cyclic)
    assert structure_problem({"a": cyclic}) == "a YAML alias refers to itself"
    shared = ["x"]
    assert structure_problem({"a": shared, "b": [shared, shared]}) is None


def test_the_limit_is_inclusive() -> None:
    flat = ["x"] * (MAX_EXPANDED_VALUES - 1)
    assert expanded_size(flat) == MAX_EXPANDED_VALUES
    assert structure_problem(flat) is None
    assert structure_problem([*flat, "x"]) is not None


def test_the_shipped_rule_file_is_far_below_the_limit() -> None:
    from importlib import resources

    import yaml  # type: ignore[import-untyped]

    text = resources.files("ehr_strata.tiers").joinpath("tier_model.yaml").read_text("utf-8")
    assert expanded_size(yaml.safe_load(text)) < MAX_EXPANDED_VALUES // 10
