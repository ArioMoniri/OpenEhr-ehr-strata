"""Tests of the model2vec backend against the real model (issue 21, criterion 3).

They carry the ``model`` marker: they need the ``model2vec`` and
``huggingface-hub`` libraries and the files of ``minishlab/potion-base-8M`` at
the pinned revision, which are downloaded from Hugging Face on first use. They
need no Compose stack, so they are in neither ``make test`` nor ``make
test-int``; ``make test-model`` runs them.

The backend is inactive until the licence decision under "Pending decision"
in ADR-0006, so the libraries are not declared or installed, and these tests
skip while they are missing (``support.model2vec.requires_model2vec``, a skip
conditioned on the libraries, not a blanket one). With the libraries
installed they run, and a model that cannot be loaded fails the run.

The shared contract suite runs against this backend from
``tests/contract/test_embedder_contract.py`` under the same marker.
"""

from __future__ import annotations

import math
import resource
import sys
import time

import pytest

from ehr_strata.contracts import Embedder
from ehr_strata.embed import get_embedder
from ehr_strata.embed.model2vec_backend import (
    DEFAULT_DIM,
    DEFAULT_REPO_ID,
    DEFAULT_REVISION,
    Model2VecEmbedder,
)
from support.model2vec import requires_model2vec

pytestmark = [pytest.mark.model, requires_model2vec]


@pytest.fixture(scope="module")
def embedder() -> Embedder:
    return get_embedder("model2vec")


def cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def test_loads_the_pinned_model(embedder: Embedder) -> None:
    assert isinstance(embedder, Model2VecEmbedder)
    assert embedder.model_id == f"model2vec:{DEFAULT_REPO_ID}@{DEFAULT_REVISION}"


def test_vectors_have_the_declared_dimension(embedder: Embedder) -> None:
    assert embedder.dim == DEFAULT_DIM == 256
    vectors = embedder.embed(["Laboratory test result; Potassium 5.9 mmol/L", ""])
    assert [len(vector) for vector in vectors] == [256, 256]
    for vector in vectors:
        assert math.sqrt(sum(value * value for value in vector)) == pytest.approx(1.0, abs=1e-9)


def test_no_torch_is_loaded(embedder: Embedder) -> None:
    embedder.embed(["potassium"])
    assert "model2vec" in sys.modules
    assert "torch" not in sys.modules


def test_related_texts_are_closer_than_unrelated_ones(embedder: Embedder) -> None:
    lab, related, unrelated = embedder.embed(
        [
            "Laboratory test result; Potassium 5.9 mmol/L",
            "blood potassium level",
            "Family history; relative: Mother",
        ]
    )
    assert cosine(lab, related) > cosine(lab, unrelated)


def test_a_thousand_serialised_strings(embedder: Embedder) -> None:
    # A measurement, printed with `pytest -s`; the only assertions are that
    # the work was done. No threshold: the figure depends on the machine.
    texts = [
        f"Laboratory test result; 2026-{1 + n % 12:02d}-{1 + n % 28:02d}; "
        f"Synthetic analyte {n % 37}; Analyte {n % 37} {n % 90 / 10 + 1} mmol/L; "
        f"Comment: synthetic sample {n}"
        for n in range(1000)
    ]
    start = time.perf_counter()
    vectors = embedder.embed(texts)
    seconds = time.perf_counter() - start
    assert len(vectors) == 1000
    assert all(len(vector) == 256 for vector in vectors)
    peak_rss_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(
        f"\nmodel2vec: 1000 texts in {seconds:.3f} s, {1000 / seconds:.0f} vectors/s, "
        f"peak RSS {peak_rss_mib:.0f} MiB"
    )
