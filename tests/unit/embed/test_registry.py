"""Tests for the embedder registry (issue 21)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from ehr_strata.contracts import Embedder
from ehr_strata.embed import (
    HashingEmbedder,
    UnknownEmbedderError,
    get_embedder,
    known_embedders,
    serialise,
)
from ehr_strata.embed.model2vec_backend import Model2VecEmbedder


def test_hashing_backend_by_name() -> None:
    embedder = get_embedder("hashing")
    assert isinstance(embedder, HashingEmbedder)
    assert isinstance(embedder, Embedder)
    assert embedder.model_id == "hashing-v1-256"


def test_options_are_passed_to_the_backend() -> None:
    assert get_embedder("hashing", dim=64).model_id == "hashing-v1-64"


def test_model2vec_backend_by_name_with_an_injected_loader() -> None:
    class Fake:
        dim = 256

        def encode(self, sentences: list[str]) -> list[list[float]]:
            return [[1.0] + [0.0] * 255 for _ in sentences]

    embedder = get_embedder("model2vec", loader=lambda repo_id, revision: Fake())
    assert isinstance(embedder, Model2VecEmbedder)
    assert isinstance(embedder, Embedder)


def test_known_names() -> None:
    assert {"hashing", "model2vec"} <= set(known_embedders())
    assert list(known_embedders()) == sorted(known_embedders())


@pytest.mark.parametrize("name", ["", "Hashing", "word2vec"])
def test_unknown_name_lists_the_known_ones(name: str) -> None:
    with pytest.raises(UnknownEmbedderError) as caught:
        get_embedder(name)
    message = str(caught.value)
    assert repr(name) in message
    for known in known_embedders():
        assert known in message
    assert isinstance(caught.value, ValueError)


def test_unknown_option_is_an_error_not_ignored() -> None:
    with pytest.raises(TypeError):
        get_embedder("hashing", dimension=64)


def test_package_exports_the_serialiser() -> None:
    assert callable(serialise)


def test_importing_the_package_does_not_import_a_model_library() -> None:
    script = (
        "import sys\n"
        "import ehr_strata.embed\n"
        "from ehr_strata.embed import get_embedder\n"
        "import ehr_strata.embed.model2vec_backend\n"
        "get_embedder('hashing').embed(['potassium'])\n"
        "loaded = [name for name in ('model2vec', 'numpy', 'tokenizers', 'safetensors',"
        " 'huggingface_hub', 'torch') if name in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
