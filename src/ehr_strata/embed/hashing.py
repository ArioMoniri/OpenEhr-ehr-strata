r"""The hashing embedder: deterministic, no model, no network.

It is the embedder of the unit, contract and golden tests (ADR-0006,
``docs/TEST_STRATEGY.md``), so its output must be the same bytes in every
process, on every platform and under every supported Python version.

Algorithm ``v1``
----------------
1. The text is normalised to Unicode form NFKC and lower-cased.
2. Tokens are found with ``\d+(?:\.\d+)+|\w+``: a decimal number such as
   ``5.9`` is one token, otherwise a token is a run of letters, digits and
   underscores. Everything else separates tokens.
3. Each token ``t`` gives the feature ``w:t`` with weight 1 and, for every
   three consecutive characters ``g`` of ``<t>``, the feature ``c:g`` with
   weight 0.5. The character n-grams keep spelling variants and inflected
   forms close to each other.
4. A feature is hashed with BLAKE2b (8-byte digest, read as a big-endian
   integer ``h``). Its weight is added to bucket ``(h >> 1) % dim`` with sign
   ``+`` if the lowest bit of ``h`` is 1 and ``-`` otherwise (signed feature
   hashing, so that collisions cancel instead of piling up).
5. The vector is scaled to length one. A text without tokens, or one whose
   features cancel exactly, becomes the first basis vector (see
   ``ehr_strata.embed.base.unit_vector``).

Nothing depends on ``hash()``, which is salted per process, nor on the
iteration order of a set or dict. The weights and their sums are exact binary
fractions and the remaining operations are correctly rounded by IEEE 754.

One limit: step 1 and ``\w`` read the Unicode tables of the running Python.
A character whose case mapping, normal form or category changed between
Unicode versions could be treated differently by two Python versions. No
such character is in ASCII, Latin-1 or the Turkish alphabet.

Any change to these steps needs a new version in ``model_id``, because an
index built with the old one would no longer match (ADR-0003).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterator, Sequence

from ehr_strata.embed.base import check_dim, unit_vector

ALGORITHM_VERSION = "v1"
DEFAULT_DIM = 256

_TOKEN = re.compile(r"\d+(?:\.\d+)+|\w+")
_NGRAM = 3
_WORD_WEIGHT = 1.0
_NGRAM_WEIGHT = 0.5


def _features(text: str) -> Iterator[tuple[str, float]]:
    """Yield the weighted features of ``text`` in the order they occur."""
    for token in _TOKEN.findall(unicodedata.normalize("NFKC", text).lower()):
        yield "w:" + token, _WORD_WEIGHT
        padded = "<" + token + ">"
        for start in range(len(padded) - _NGRAM + 1):
            yield "c:" + padded[start : start + _NGRAM], _NGRAM_WEIGHT


class HashingEmbedder:
    """Signed feature hashing of words and character trigrams into ``dim`` buckets.

    Implements ``ehr_strata.contracts.Embedder``. The module docstring
    describes the algorithm.
    """

    def __init__(self, dim: int = DEFAULT_DIM) -> None:
        """Create an embedder with ``dim`` buckets.

        Raises:
            TypeError: if ``dim`` is not an ``int``.
            ValueError: if ``dim`` is below 1 or above the index limit.
        """
        self.dim: int = check_dim(dim)
        self.model_id: str = f"hashing-{ALGORITHM_VERSION}-{self.dim}"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit vector per text; each text is embedded on its own."""
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        buckets = [0.0] * self.dim
        for feature, weight in _features(text):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "big")
            buckets[(value >> 1) % self.dim] += weight if value & 1 else -weight
        return unit_vector(buckets)
