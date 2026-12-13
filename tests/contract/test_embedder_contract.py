"""The contract every embedder backend honours (issue 21, criterion 4).

``Embedder`` is the Protocol of ``docs/SPEC.md`` section 7. One suite runs
against every backend of the registry; a backend added later is added to
``BACKENDS`` and must pass unchanged.

The suite decides one thing the spec leaves open: **every vector has length
one**, for every backend and every input, so cosine similarity and inner
product agree and the store may use either. A text a backend cannot give a
direction (no tokens) is embedded as the first basis vector.

The ``model2vec`` cases carry the ``model`` marker: they load the real model,
are left out of ``make test`` and run in ``make test-model``, where a model
that cannot be loaded is a failure. While the backend is inactive (its
libraries are not installed until the licence decision under "Pending
decision" in ADR-0006) they skip, on a condition on the libraries only.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import get_type_hints

import pytest

from ehr_strata import contracts
from ehr_strata.contracts import Embedder
from ehr_strata.embed import get_embedder
from support.model2vec import requires_model2vec

pytestmark = pytest.mark.contract

# Backend name and the tolerance within which a batch must equal one-by-one
# embedding. The hashing embedder is exact; a model computing in float32 gets
# a small allowance.
BACKENDS = [
    pytest.param(("hashing", 0.0), id="hashing"),
    pytest.param(
        ("model2vec", 1e-6), id="model2vec", marks=[pytest.mark.model, requires_model2vec]
    ),
]

TEXTS = [
    "Laboratory test result; 2026-12-01; Potassium 5.9 mmol/L",
    "Blood pressure; 2026-12-01; Systolic 128 mm[Hg]; Diastolic 82 mm[Hg]",
    "Family history; relative: Mother; 2026-10-05",
    "",
    "   ",
    "Aile \u00f6yk\u00fcs\u00fc: meme kanseri",
    "x",
    "Laboratory test result; 2026-12-01; Potassium 5.9 mmol/L",
]


@pytest.fixture(scope="module", params=BACKENDS)
def backend(request: pytest.FixtureRequest) -> tuple[Embedder, float]:
    name, tolerance = request.param
    return get_embedder(name), tolerance


@pytest.fixture
def embedder(backend: tuple[Embedder, float]) -> Embedder:
    return backend[0]


@pytest.fixture
def tolerance(backend: tuple[Embedder, float]) -> float:
    return backend[1]


def norm(vector: Sequence[float]) -> float:
    return math.sqrt(sum(value * value for value in vector))


# --- the Protocol itself -------------------------------------------------------


def test_protocol_is_exported_from_the_contracts_package() -> None:
    assert "Embedder" in contracts.__all__
    assert contracts.Embedder is Embedder


def test_protocol_members_are_those_of_the_spec() -> None:
    assert get_type_hints(Embedder) == {"model_id": str, "dim": int}
    assert get_type_hints(Embedder.embed) == {"texts": Sequence[str], "return": list[list[float]]}


def test_protocol_is_runtime_checkable() -> None:
    class Complete:
        model_id = "fake"
        dim = 1

        def embed(self, texts: Sequence[str]) -> list[list[float]]:
            return [[1.0] for _ in texts]

    class NoEmbed:
        model_id = "fake"
        dim = 1

    assert isinstance(Complete(), Embedder)
    assert not isinstance(NoEmbed(), Embedder)
    assert not isinstance(object(), Embedder)


# --- every backend -------------------------------------------------------------


def test_backend_satisfies_the_protocol(embedder: Embedder) -> None:
    assert isinstance(embedder, Embedder)
    assert isinstance(embedder.model_id, str) and embedder.model_id
    assert type(embedder.dim) is int and embedder.dim > 0


def test_one_vector_per_text_in_order(embedder: Embedder) -> None:
    vectors = embedder.embed(TEXTS)
    assert isinstance(vectors, list)
    assert len(vectors) == len(TEXTS)
    assert vectors[0] == vectors[-1]  # the same text twice in one batch
    assert vectors[0] != vectors[1]


def test_every_vector_has_the_declared_dimension(embedder: Embedder) -> None:
    for vector in embedder.embed(TEXTS):
        assert isinstance(vector, list)
        assert len(vector) == embedder.dim


def test_every_value_is_a_finite_float(embedder: Embedder) -> None:
    for vector in embedder.embed(TEXTS):
        assert all(type(value) is float and math.isfinite(value) for value in vector)


def test_every_vector_has_length_one(embedder: Embedder) -> None:
    for text, vector in zip(TEXTS, embedder.embed(TEXTS), strict=True):
        assert norm(vector) == pytest.approx(1.0, abs=1e-9), repr(text)


def test_same_input_gives_the_same_output(embedder: Embedder) -> None:
    assert embedder.embed(TEXTS) == embedder.embed(TEXTS)


def test_empty_input_gives_an_empty_list(embedder: Embedder) -> None:
    assert embedder.embed([]) == []
    assert embedder.embed(()) == []


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_text_without_content_is_the_first_basis_vector(embedder: Embedder, text: str) -> None:
    # The guarantee of contracts/embedding.py, exactly: never a zero vector.
    # It protects the store; callers still do not embed or index empty text
    # and retrieval rejects an empty query (ADR-0006).
    assert embedder.embed([text]) == [[1.0] + [0.0] * (embedder.dim - 1)]


def test_batch_equals_one_by_one(embedder: Embedder, tolerance: float) -> None:
    batch = embedder.embed(TEXTS)
    single = [embedder.embed([text])[0] for text in TEXTS]
    if tolerance == 0.0:
        assert batch == single
    else:
        for together, alone in zip(batch, single, strict=True):
            assert together == pytest.approx(alone, abs=tolerance)


def test_any_sequence_of_texts_is_accepted(embedder: Embedder) -> None:
    assert embedder.embed(tuple(TEXTS[:2])) == embedder.embed(TEXTS[:2])


def test_result_does_not_alias_between_calls(embedder: Embedder) -> None:
    first = embedder.embed(["x"])
    first[0][0] = 42.0
    assert embedder.embed(["x"])[0][0] != 42.0
