"""What every embedder backend shares: the dimension limit and normalisation.

All backends return unit vectors (see ``ehr_strata.contracts.Embedder``).
``unit_vector`` is the single place that rule is implemented, including the
case of a vector without a direction.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

MAX_DIM = 4000
"""Largest dimension an HNSW index of the store can hold (ADR-0003): 2,000
for ``vector`` and 4,000 for ``halfvec``. A backend refuses a larger one, so
that the problem shows when the embedder is built and not at the first
insert."""

# Outside this range the square of a value may underflow or overflow, and the
# vector is rescaled before its norm is taken.
_SAFE_LOW = 1e-100
_SAFE_HIGH = 1e100


def check_dim(dim: int) -> int:
    """Return ``dim`` if it is a usable embedding dimension.

    Raises:
        TypeError: if ``dim`` is not an ``int`` (a ``bool`` is not accepted).
        ValueError: if ``dim`` is below 1 or above ``MAX_DIM``.
    """
    if type(dim) is not int:
        raise TypeError(f"dim must be an int, not {type(dim).__name__}")
    if not 1 <= dim <= MAX_DIM:
        raise ValueError(f"dim must be between 1 and {MAX_DIM}, not {dim}")
    return dim


def unit_vector(values: Iterable[float]) -> list[float]:
    """Return ``values`` scaled to length one, as a new list of floats.

    A vector of zeros has no direction. It becomes the first basis vector
    ``[1, 0, 0, ...]``: a fixed, valid unit vector, so that the store never
    holds a zero vector, for which cosine distance is undefined. Every text
    without tokens therefore has the same embedding in every backend.

    Only ``+``, ``*``, ``/`` and ``sqrt`` on doubles are used, in the order of
    the values. IEEE 754 rounds each of them correctly, so the result is the
    same on every platform.

    Raises:
        ValueError: if ``values`` is empty or holds a NaN or an infinity.
    """
    vector = [float(value) for value in values]
    if not vector:
        raise ValueError("cannot normalise an empty vector")
    if not all(math.isfinite(value) for value in vector):
        raise ValueError("every value of a vector must be finite")
    largest = max(abs(value) for value in vector)
    if largest == 0.0:
        return [1.0] + [0.0] * (len(vector) - 1)
    if not _SAFE_LOW < largest < _SAFE_HIGH:
        vector = [value / largest for value in vector]
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]
