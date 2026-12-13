"""Unit tests for the model2vec backend with a tiny fake model (issue 21).

Nothing here downloads or loads a model. The tests against the real
``minishlab/potion-base-8M`` carry the ``model`` marker and are in
``tests/integration/test_model2vec_backend.py`` and
``tests/contract/test_embedder_contract.py``.
"""

from __future__ import annotations

import math
import re
import subprocess
import sys

import pytest

from ehr_strata.contracts import Embedder
from ehr_strata.embed.model2vec_backend import (
    DEFAULT_DIM,
    DEFAULT_REPO_ID,
    DEFAULT_REVISION,
    UNAVAILABLE_MESSAGE,
    Model2VecEmbedder,
    Model2VecUnavailableError,
    load_static_model,
    model2vec_available,
)

OTHER_REVISION = "0123456789abcdef0123456789abcdef01234567"


class FakeRow:
    """Stands in for a numpy row: iterable, with values that are not floats."""

    def __init__(self, values: list[float]) -> None:
        self._values = values

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter([FakeScalar(value) for value in self._values])


class FakeScalar:
    def __init__(self, value: float) -> None:
        self._value = value

    def __float__(self) -> float:
        return self._value


class FakeModel:
    """Embeds a text as (number of characters, number of spaces, 1)."""

    def __init__(self, dim: int = 3) -> None:
        self.dim = dim
        self.calls: list[list[str]] = []

    def encode(self, sentences: list[str]) -> list[FakeRow]:
        self.calls.append(sentences)
        return [
            FakeRow([float(len(s)), float(s.count(" ")), 1.0 if s else 0.0][: self.dim])
            for s in sentences
        ]


class Loader:
    def __init__(self, model: FakeModel) -> None:
        self.model = model
        self.calls: list[tuple[str, str]] = []

    def __call__(self, repo_id: str, revision: str) -> FakeModel:
        self.calls.append((repo_id, revision))
        return self.model


def embedder(model: FakeModel | None = None, **options: object) -> Model2VecEmbedder:
    return Model2VecEmbedder(dim=3, loader=Loader(model or FakeModel()), **options)  # type: ignore[arg-type]


def test_defaults_are_the_pinned_model() -> None:
    assert DEFAULT_REPO_ID == "minishlab/potion-base-8M"
    assert re.fullmatch(r"[0-9a-f]{40}", DEFAULT_REVISION)
    assert DEFAULT_DIM == 256


def test_model_is_loaded_by_repository_and_revision() -> None:
    loader = Loader(FakeModel(dim=DEFAULT_DIM))
    Model2VecEmbedder(loader=loader)
    assert loader.calls == [(DEFAULT_REPO_ID, DEFAULT_REVISION)]


def test_model_id_names_repository_and_revision() -> None:
    made = Model2VecEmbedder(
        "someone/some-model", OTHER_REVISION, dim=3, loader=Loader(FakeModel())
    )
    assert made.model_id == f"model2vec:someone/some-model@{OTHER_REVISION}"
    assert made.dim == 3
    assert isinstance(made, Embedder)


@pytest.mark.parametrize(
    "revision",
    [
        "main",
        "v1.0",
        "",
        OTHER_REVISION[:12],
        OTHER_REVISION.upper(),
        "g" * 40,
        OTHER_REVISION + "0",
        OTHER_REVISION + "\n",
        OTHER_REVISION + "/../main",
        " " + OTHER_REVISION,
    ],
)
def test_revision_must_be_a_full_commit_sha(revision: str) -> None:
    loader = Loader(FakeModel())
    with pytest.raises(ValueError, match="revision"):
        Model2VecEmbedder("someone/some-model", revision, dim=3, loader=loader)
    assert loader.calls == []


@pytest.mark.parametrize("repo_id", ["", "potion-base-8M", "a/b/c", "/model", "someone/"])
def test_repository_must_be_an_explicit_owner_and_name(repo_id: str) -> None:
    with pytest.raises(ValueError, match="repo_id"):
        Model2VecEmbedder(repo_id, OTHER_REVISION, dim=3, loader=Loader(FakeModel()))


def test_model_of_another_dimension_than_declared_is_refused() -> None:
    with pytest.raises(ValueError, match=r"declared.*256.*has 3|has 3.*declared.*256"):
        Model2VecEmbedder(loader=Loader(FakeModel(dim=3)))


def test_vectors_are_plain_floats_of_length_one() -> None:
    (vector,) = embedder().embed(["ab cd"])
    assert all(type(value) is float for value in vector)
    norm = math.sqrt(5.0**2 + 1.0**2 + 1.0**2)
    assert vector == pytest.approx([5.0 / norm, 1.0 / norm, 1.0 / norm])


def test_text_the_model_maps_to_zero_becomes_the_first_basis_vector() -> None:
    assert embedder().embed([""]) == [[1.0, 0.0, 0.0]]


def test_empty_input_does_not_call_the_model() -> None:
    model = FakeModel()
    assert embedder(model).embed([]) == []
    assert model.calls == []


def test_texts_are_passed_as_one_batch_in_order() -> None:
    model = FakeModel()
    vectors = embedder(model).embed(("a", "bb b"))
    assert model.calls == [["a", "bb b"]]
    assert len(vectors) == 2 and vectors[0] != vectors[1]


def test_wrong_number_of_rows_from_the_model_is_an_error() -> None:
    class Short(FakeModel):
        def encode(self, sentences: list[str]) -> list[FakeRow]:
            return super().encode(sentences)[:-1]

    with pytest.raises(RuntimeError, match=r"1 vector.*2 texts"):
        embedder(Short()).embed(["a", "b"])


def test_row_of_the_wrong_length_is_an_error() -> None:
    model = FakeModel()
    made = embedder(model)
    model.dim = 2
    with pytest.raises(RuntimeError, match=r"length 2.*dim is 3"):
        made.embed(["a"])


def test_missing_library_gives_an_error_that_names_what_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A None entry makes `import model2vec` raise ImportError whether or not
    # the library is installed.
    monkeypatch.setitem(sys.modules, "model2vec", None)
    with pytest.raises(Model2VecUnavailableError) as caught:
        load_static_model(DEFAULT_REPO_ID, DEFAULT_REVISION)
    assert isinstance(caught.value, ImportError)
    message = str(caught.value)
    # It names what is missing and where the pins are, and does not point at
    # an extra, which may not be declared (ADR-0006).
    assert "model2vec" in message and "huggingface-hub" in message
    assert "ADR-0006" in message
    assert "ehr-strata[" not in message and "pip install" not in message


# --- inactive until the licence decision (ADR-0006, "Pending decision") ------


@pytest.mark.parametrize(
    "missing", [("model2vec",), ("huggingface_hub",), ("model2vec", "huggingface_hub")]
)
def test_backend_is_unavailable_when_a_library_is_missing(
    monkeypatch: pytest.MonkeyPatch, missing: tuple[str, ...]
) -> None:
    for name in missing:
        monkeypatch.setitem(sys.modules, name, None)
    assert model2vec_available() is False


def test_availability_follows_the_two_libraries(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    expected = all(
        importlib.util.find_spec(name) is not None for name in ("model2vec", "huggingface_hub")
    )
    assert model2vec_available() is expected


def test_asking_for_availability_imports_no_library() -> None:
    script = (
        "import sys\n"
        "from ehr_strata.embed.model2vec_backend import model2vec_available\n"
        "model2vec_available()\n"
        "loaded = [name for name in ('model2vec', 'numpy', 'huggingface_hub', 'torch')"
        " if name in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_missing_library_error_says_the_backend_is_inactive_pending_a_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "model2vec", None)
    with pytest.raises(Model2VecUnavailableError) as caught:
        load_static_model(DEFAULT_REPO_ID, DEFAULT_REVISION)
    message = str(caught.value)
    assert "inactive" in message
    assert "licence" in message
    assert "Pending decision" in message
    assert message == UNAVAILABLE_MESSAGE


def test_model_skip_marker_is_conditioned_on_the_libraries() -> None:
    # make test-model skips the model tests only when the libraries are not
    # installed; with them installed the tests run and a model that cannot be
    # loaded fails them.
    from support.model2vec import requires_model2vec

    assert requires_model2vec.name == "skipif"
    assert requires_model2vec.args == (not model2vec_available(),)
    reason = requires_model2vec.kwargs["reason"]
    assert "#21" in reason
    assert "ADR-0006" in reason and "not installed" in reason
