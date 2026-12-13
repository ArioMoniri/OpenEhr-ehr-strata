"""Embedder backends by name.

``get_embedder`` is how the rest of the system obtains an embedder from the
``embedding backend`` setting of ``config/strata.yaml`` (SPEC section 9).

Extension point
---------------
A backend is one entry in ``_BACKENDS``: a name and a function that takes the
options as keyword arguments and returns an object satisfying
``ehr_strata.contracts.Embedder``. To add one:

1. write the backend in its own module of this package. If it needs a heavy
   library, import that library inside the function or method that uses it,
   never at module level, and make it an extra in ``pyproject.toml``;
2. add its factory to ``_BACKENDS``;
3. add its name to ``BACKENDS`` in ``tests/contract/test_embedder_contract.py``
   so that the shared contract suite runs against it.

The ``sentence-transformers`` backend of ADR-0006 (any Hugging Face model, on
the GPU) is issue #26 and is added exactly this way; it is not implemented
here.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ehr_strata.contracts import Embedder
from ehr_strata.embed.hashing import HashingEmbedder
from ehr_strata.embed.model2vec_backend import Model2VecEmbedder


class UnknownEmbedderError(ValueError):
    """No embedder backend has the requested name."""


# Importing the two modules above loads no model library: the model2vec
# backend imports model2vec only when a model is loaded.
_BACKENDS: dict[str, Callable[..., Embedder]] = {
    "hashing": HashingEmbedder,
    "model2vec": Model2VecEmbedder,
    # "sentence-transformers": issue #26.
}


def known_embedders() -> tuple[str, ...]:
    """Return the names ``get_embedder`` accepts, in alphabetical order."""
    return tuple(sorted(_BACKENDS))


def get_embedder(name: str, **options: Any) -> Embedder:
    """Create the embedder backend called ``name``.

    Args:
        name: ``"hashing"`` or ``"model2vec"``. Names are case-sensitive.
        **options: keyword arguments of the backend, for example ``dim`` for
            ``hashing`` and ``repo_id``, ``revision`` and ``dim`` for
            ``model2vec``. An option the backend does not have is a
            ``TypeError``.

    Raises:
        UnknownEmbedderError: if there is no backend of that name; the
            message lists the known names.
    """
    try:
        factory = _BACKENDS[name]
    except KeyError:
        known = ", ".join(known_embedders())
        raise UnknownEmbedderError(
            f"unknown embedder backend {name!r}; known backends: {known}"
        ) from None
    return factory(**options)
