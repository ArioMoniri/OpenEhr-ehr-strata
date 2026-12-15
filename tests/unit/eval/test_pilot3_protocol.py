"""The pilot-3 protocol (issue 138), no services.

Criteria:

1. ``docs/eval/PILOT_PROTOCOL_3.md`` exists, states version ``pilot-3`` and
   the harness names it, while the pilot-2 protocol stays the default of
   ``make eval-smoke`` on ci50.
2. It keeps the arms, ablations, k and metrics of pilot-2, and fixes the
   cohort ci50-v2, the development split, the hashing embedder and no tuning.
3. It is committed before any pilot-3 run (issue 143, ADR-0023 amendment).
   A pilot protocol is merged to ``main`` in its own pull request before the
   run, so on ``main`` the commit adding a protocol is a strict ancestor of
   the commit adding its results. Pilot-3 alone was squash-merged together
   with its protocol (#139); its order is proved from the recorded commits of
   that pull request instead, and the test fails, never passes, when those
   commits cannot be fetched.
"""

from __future__ import annotations

import json
import re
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


EVAL_DOCS = Path("docs/eval")
# The only pilot allowed to prove its order from a manifest: it predates the
# rule that a protocol is merged in its own pull request (issue 143).
GRANDFATHERED = {"3"}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _has_commit(repo: Path, sha: str) -> bool:
    probe = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"],
        check=False,
        capture_output=True,
    )
    return probe.returncode == 0


def _is_strict_ancestor(repo: Path, older: str, newer: str) -> bool:
    probe = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", older, newer], check=False
    )
    return probe.returncode == 0 and older != newer


def _added(repo: Path, path: Path) -> str:
    """Return the commit on HEAD's history that first added ``path``."""
    commits = _git(repo, "log", "--diff-filter=A", "--format=%H", "--", str(path))
    return commits.splitlines()[-1] if commits else ""


def _require_full_history(repo: Path) -> None:
    assert _git(repo, "rev-parse", "--is-shallow-repository") == "false", (
        "checking the commit order needs the full history (fetch-depth: 0); in a shallow"
        " clone every file looks added by the same grafted commit"
    )


def _pilots(repo: Path) -> dict[str, Path]:
    """Map each pilot suffix ("" for pilot-2, "3", ...) to its results file."""
    found: dict[str, Path] = {}
    for path in sorted((repo / EVAL_DOCS).glob("PILOT_RESULTS*.md")):
        match = re.fullmatch(r"PILOT_RESULTS(?:_(\d+))?\.md", path.name)
        assert match, f"unexpected results file name: {path.name}"
        found[match.group(1) or ""] = EVAL_DOCS / path.name
    return found


def _protocol_for(suffix: str) -> Path:
    return EVAL_DOCS / (f"PILOT_PROTOCOL_{suffix}.md" if suffix else "PILOT_PROTOCOL.md")


def _manifest_for(suffix: str) -> Path:
    return EVAL_DOCS / f"PILOT_PROVENANCE_{suffix}.json"


def test_only_pilot_3_proves_its_order_by_manifest(repo_root: Path) -> None:
    manifests = {
        p.name.removeprefix("PILOT_PROVENANCE_").removesuffix(".json")
        for p in (repo_root / EVAL_DOCS).glob("PILOT_PROVENANCE_*.json")
    }
    assert manifests == GRANDFATHERED, (
        "a pilot after pilot-3 must merge its protocol in its own pull request first;"
        f" manifests found for {sorted(manifests)}"
    )


def test_each_protocol_is_merged_before_its_results(repo_root: Path) -> None:
    pilots = _pilots(repo_root)
    assert "" in pilots and "3" in pilots
    _require_full_history(repo_root)
    for suffix, results in pilots.items():
        if suffix in GRANDFATHERED:
            continue
        protocol = _added(repo_root, _protocol_for(suffix))
        assert protocol, f"{_protocol_for(suffix)} is not committed"
        added = _added(repo_root, results)
        assert _is_strict_ancestor(repo_root, protocol, added), (
            f"{_protocol_for(suffix)} ({protocol}) must be merged to main in its own pull"
            f" request before {results} ({added})"
        )


def _fetch_pull(repo: Path, pull: int) -> str:
    """Fetch ``refs/pull/<pull>/head`` from origin and return its commit."""
    ref = f"refs/pull/{pull}/head"
    fetched = subprocess.run(
        ["git", "-C", str(repo), "fetch", "--no-tags", "--quiet", "origin", ref],
        check=False,
        capture_output=True,
        text=True,
    )
    assert fetched.returncode == 0, (
        f"cannot fetch {ref} from origin, so the pilot-3 protocol order cannot be"
        f" verified (this test fails rather than passes offline): {fetched.stderr.strip()}"
    )
    return _git(repo, "rev-parse", "FETCH_HEAD")


def test_the_pilot_3_protocol_predates_its_run(repo_root: Path) -> None:
    manifest_path = repo_root / _manifest_for("3")
    assert manifest_path.is_file(), f"{_manifest_for('3')} records the pilot-3 order"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["protocol_path"] == str(harness.PILOT_3_PROTOCOL)
    assert manifest["results_path"] == "docs/eval/PILOT_RESULTS_3.md"
    pull = manifest["source_pull_request"]
    protocol_commit = manifest["protocol_commit"]
    run_commit = manifest["run_commit"]
    for sha in (protocol_commit, run_commit):
        assert re.fullmatch(r"[0-9a-f]{40}", sha), f"not a full commit id: {sha}"
    assert isinstance(pull, int)
    _require_full_history(repo_root)
    # The squash commit on main that brought the pilot in names the pull request.
    squash = _added(repo_root, Path(manifest["results_path"]))
    assert f"(#{pull})" in _git(repo_root, "log", "-1", "--format=%s", squash)
    head = _fetch_pull(repo_root, pull)
    assert _has_commit(repo_root, protocol_commit) and _has_commit(repo_root, run_commit)
    # Both commits belong to that pull request, protocol strictly first.
    assert _is_strict_ancestor(repo_root, run_commit, head) or run_commit == head
    assert _is_strict_ancestor(repo_root, protocol_commit, run_commit)
    # The run commit is the one that added the results, and the protocol was
    # already there in the form now on main.
    path = manifest["protocol_path"]
    assert _git(repo_root, "rev-parse", f"{protocol_commit}:{path}") == _git(
        repo_root, "rev-parse", f"HEAD:{path}"
    ), "the protocol on main differs from the one committed before the run"
    _git(repo_root, "cat-file", "-e", f"{protocol_commit}:{path}")
    added_in_run = _git(
        repo_root,
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "--diff-filter=A",
        "-r",
        run_commit,
    ).splitlines()
    assert manifest["results_path"] in added_in_run
    assert path not in added_in_run
