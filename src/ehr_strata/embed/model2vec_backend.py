"""The model2vec backend: static embeddings on the CPU, without torch.

Default backend for a laptop and for CI smoke runs (ADR-0006). The model is
named by its Hugging Face repository **and** a commit of that repository, so
that the same vectors come out tomorrow: a branch name such as ``main`` is
refused.

**Inactive until a licence decision.** The ``model2vec`` and
``huggingface-hub`` packages are not dependencies of this project, not even
as an extra: one of their dependencies is not allowed by ADR-0010 as it
stands, and what is needed to enable the backend is in the "Pending decision"
section of ADR-0006. Until then the libraries are not installed by any make
target, ``get_embedder("model2vec")`` raises ``Model2VecUnavailableError``
and the tests against the real model skip. The code is kept, typed and
unit-tested with a fake model, so that enabling the backend is only a matter
of declaring the extra.

Nothing in this module imports the libraries, or numpy, until a model is
loaded, so importing ``ehr_strata.embed`` stays cheap and works without them;
``model2vec_available`` checks for them without importing them.

Loading: ``model2vec`` 0.13.0 cannot be told a revision, so the three files a
static model consists of are fetched at the pinned commit with
``huggingface_hub.snapshot_download`` (into the usual Hugging Face cache, and
from it without network once they are there) and the model is loaded from
that folder.
"""

from __future__ import annotations

import importlib.util
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Protocol

from ehr_strata.embed.base import check_dim, unit_vector

DEFAULT_REPO_ID = "minishlab/potion-base-8M"
DEFAULT_REVISION = "bf8b056651a2c21b8d2565580b8569da283cab23"
"""Commit of the model repository, read from the Hugging Face API on
2026-12-13 (last modified 2026-03-27). Model card licence: MIT. See ADR-0006."""
DEFAULT_DIM = 256
"""Dimension of ``potion-base-8M``, from ``hidden_dim`` in its ``config.json``."""

MODEL_FILES = ("config.json", "model.safetensors", "tokenizer.json")
"""The files of the model repository that are downloaded; the ONNX export and
the sentence-transformers wrappers are not needed."""

_REPO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


REQUIRED_MODULES = ("model2vec", "huggingface_hub")
"""Import names of the two libraries the backend needs."""

UNAVAILABLE_MESSAGE = (
    "the model2vec backend is inactive: it requires the model2vec and "
    "huggingface-hub packages, which are not installed and not declared as "
    "dependencies until a licence decision is taken; what is needed and the "
    "versions to use are under 'Pending decision' in "
    "docs/adr/0006-embedding-model.md (ADR-0006)"
)
"""Text of ``Model2VecUnavailableError``."""


class Model2VecUnavailableError(ImportError):
    """The ``model2vec`` or ``huggingface-hub`` package is not installed."""


def model2vec_available() -> bool:
    """Return whether both libraries of the backend are installed.

    The libraries are looked up, not imported.
    """
    return all(importlib.util.find_spec(name) is not None for name in REQUIRED_MODULES)


class StaticModelLike(Protocol):
    """The part of ``model2vec.StaticModel`` this backend uses."""

    @property
    def dim(self) -> int:
        """Dimension of the vectors of the model."""
        ...

    def encode(self, sentences: list[str]) -> Iterable[Iterable[Any]]:
        """Return one row of numbers per sentence."""
        ...


ModelLoader = Callable[[str, str], StaticModelLike]
"""Takes a repository id and a commit SHA and returns the loaded model."""


def load_static_model(repo_id: str, revision: str) -> StaticModelLike:
    """Download ``repo_id`` at ``revision`` if needed and load it with model2vec.

    Raises:
        Model2VecUnavailableError: if the two packages are not installed.
    """
    try:
        from model2vec import StaticModel
    except ImportError as error:
        raise Model2VecUnavailableError(UNAVAILABLE_MESSAGE) from error
    # The lines below need the library and the model files; they are run by
    # the tests marked `model` (make test-model), not by the unit tests.
    from huggingface_hub import snapshot_download  # pragma: no cover

    folder = snapshot_download(  # pragma: no cover
        repo_id=repo_id, revision=revision, allow_patterns=list(MODEL_FILES)
    )
    model: StaticModelLike = StaticModel.from_pretrained(folder)  # pragma: no cover
    return model  # pragma: no cover


class Model2VecEmbedder:
    """A model2vec static model behind ``ehr_strata.contracts.Embedder``.

    The vectors are converted to Python floats and scaled to length one in
    double precision, whatever the model itself does, and a text the model
    maps to the zero vector (the empty string) becomes the first basis vector
    (see ``ehr_strata.embed.base.unit_vector``).
    """

    def __init__(
        self,
        repo_id: str = DEFAULT_REPO_ID,
        revision: str = DEFAULT_REVISION,
        *,
        dim: int = DEFAULT_DIM,
        loader: ModelLoader | None = None,
    ) -> None:
        """Load the model.

        Args:
            repo_id: Hugging Face repository, ``owner/name``.
            revision: full commit SHA of that repository (40 hexadecimal
                digits, lower case). A branch or tag name is refused.
            dim: the dimension the caller expects. It is declared, not read
                from the model, because the index is built for one dimension
                (ADR-0003); a model with another dimension is refused.
            loader: how to load the model; ``load_static_model`` by default.
                Tests pass a fake.

        Raises:
            ValueError: if ``repo_id`` or ``revision`` is malformed, ``dim``
                is out of range, or the loaded model has another dimension.
            TypeError: if ``dim`` is not an ``int``.
            Model2VecUnavailableError: if the model library is not installed.
        """
        if not _REPO_ID.fullmatch(repo_id):
            raise ValueError(f"repo_id must be 'owner/name' on Hugging Face, not {repo_id!r}")
        if not _COMMIT_SHA.fullmatch(revision):
            raise ValueError(
                "revision must be the full commit SHA of the model repository "
                f"(40 lower-case hexadecimal digits), not {revision!r}"
            )
        self.dim: int = check_dim(dim)
        self.model_id: str = f"model2vec:{repo_id}@{revision}"
        self._model = (loader or load_static_model)(repo_id, revision)
        if self._model.dim != self.dim:
            raise ValueError(
                f"{repo_id}@{revision} has {self._model.dim} dimensions, "
                f"but the declared dim is {self.dim}"
            )

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit vector per text; the texts are encoded as one batch.

        Raises:
            RuntimeError: if the model returns the wrong number of vectors or
                a vector of the wrong length.
        """
        if not texts:
            return []
        vectors = [unit_vector(row) for row in self._model.encode(list(texts))]
        if len(vectors) != len(texts):
            raise RuntimeError(
                f"the model returned {len(vectors)} vector(s) for {len(texts)} texts"
            )
        for vector in vectors:
            if len(vector) != self.dim:
                raise RuntimeError(
                    f"the model returned a vector of length {len(vector)}, but dim is {self.dim}"
                )
        return vectors
