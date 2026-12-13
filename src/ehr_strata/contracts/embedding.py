"""The embedder contract of ``docs/SPEC.md`` section 7.

The members and their types are those of the spec and change only with an
ADR. ``tests/contract/test_embedder_contract.py`` pins them and holds the one
suite every backend must pass. That suite also fixes what the spec leaves
open; see ``Embedder``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


@runtime_checkable
class Embedder(Protocol):
    """Turns texts into vectors of a fixed dimension.

    What every implementation guarantees, beyond the types:

    * one vector per text, in the order of the texts; an empty sequence gives
      an empty list;
    * every vector has ``dim`` values, each a finite ``float``;
    * every vector has length one (L2 norm), so cosine similarity and inner
      product agree. A text that has no direction of its own, such as the
      empty string, is embedded as the first basis vector ``[1, 0, 0, ...]``
      rather than as a zero vector, for which cosine distance is undefined.
      This keeps the store safe; it does not make empty text worth indexing.
      Callers do not embed or index empty text, and retrieval rejects an
      empty query (ADR-0006);
    * the same text gives the same vector within a process, alone or in a
      batch (exactly for the hashing embedder, within float32 rounding for a
      model).

    ``isinstance(obj, Embedder)`` checks only that the three members exist.
    """

    model_id: str
    """Identifies the algorithm or model and its version; stored with an index
    build, so a different ``model_id`` means a rebuild (ADR-0003)."""
    dim: int
    """Number of values in every vector."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit vector of ``dim`` floats per text, in order."""
        ...
