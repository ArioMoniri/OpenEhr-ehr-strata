"""The pilot-3 protocol (issue 138), no services.

Criteria:

1. ``docs/eval/PILOT_PROTOCOL_3.md`` exists, states version ``pilot-3`` and
   the harness names it, while the pilot-2 protocol stays the default of
   ``make eval-smoke`` on ci50.
2. It keeps the arms, ablations, k and metrics of pilot-2, and fixes the
   cohort ci50-v2, the development split, the hashing embedder and no tuning.
3. It is committed before any pilot-3 run: no committed pilot-3 result file
   is older than the protocol.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ehr_strata.eval import harness


def test_the_harness_names_the_pilot_3_protocol(repo_root: Path) -> None:
    assert Path("docs/eval/PILOT_PROTOCOL_3.md") == harness.PILOT_3_PROTOCOL
    assert harness.PILOT_3_PROTOCOL_VERSION == "pilot-3"
    assert harness.PILOT_PROTOCOL_VERSION == "pilot-2"
    text = (repo_root / harness.PILOT_3_PROTOCOL).read_text(encoding="utf-8")
    assert f"Version: {harness.PILOT_3_PROTOCOL_VERSION}" in text


def test_pilot_3_keeps_the_pilot_2_design_on_ci50_v2(repo_root: Path) -> None:
    text = (repo_root / harness.PILOT_3_PROTOCOL).read_text(encoding="utf-8")
    for arm in ("tiered", "flat_vector", "flat_aql", "flat_aql_order"):
        assert f"`{arm}`" in text
    for ablation in ("no_links", "no_time", "no_tier2"):
        assert f"`{ablation}`" in text
    for metric in ("Recall@k", "Precision@k", "nDCG@k", "MRR", "p50", "p95"):
        assert metric in text
    assert "k = 30" in text and "`k_per_tier` 10" in text
    assert harness.PILOT_K == 30 and harness.PILOT_K_PER_TIER == 10
    for fixed in ("`ci50-v2`", "development split only", "hashing embedder", "No tuning"):
        assert fixed in text, fixed


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_the_protocol_predates_its_results(repo_root: Path) -> None:
    results = Path("docs/eval/PILOT_RESULTS_3.md")
    added = _git(repo_root, "log", "--diff-filter=A", "--format=%H", "--", str(results))
    if not added:
        return
    assert _git(repo_root, "rev-parse", "--is-shallow-repository") == "false", (
        "checking the commit order needs the full history (fetch-depth: 0); in a shallow"
        " clone every file looks added by the same grafted commit"
    )
    protocol = _git(
        repo_root, "log", "--diff-filter=A", "--format=%H", "--", str(harness.PILOT_3_PROTOCOL)
    )
    assert protocol, "the pilot-3 protocol is not committed"
    ancestor = subprocess.run(
        ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", protocol, added],
        check=False,
    )
    assert ancestor.returncode == 0 and protocol != added
