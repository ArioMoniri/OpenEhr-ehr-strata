"""Record to text to vector: the serialiser and the embedder backends.

``serialise`` writes the short text form of a canonical record;
``get_embedder`` returns a backend that turns such texts into unit vectors
(``ehr_strata.contracts.Embedder``). Importing this package loads no model
library.
"""

from __future__ import annotations

from ehr_strata.embed.hashing import HashingEmbedder
from ehr_strata.embed.model2vec_backend import Model2VecEmbedder
from ehr_strata.embed.registry import UnknownEmbedderError, get_embedder, known_embedders
from ehr_strata.embed.serialise import (
    DEFAULT_MAX_CHARS,
    TRUNCATION_SUFFIX,
    format_number,
    serialise,
)

__all__ = [
    "DEFAULT_MAX_CHARS",
    "TRUNCATION_SUFFIX",
    "HashingEmbedder",
    "Model2VecEmbedder",
    "UnknownEmbedderError",
    "format_number",
    "get_embedder",
    "known_embedders",
    "serialise",
]
