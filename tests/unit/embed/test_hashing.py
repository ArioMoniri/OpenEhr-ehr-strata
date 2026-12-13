"""Tests for the hashing embedder (issue 21, criterion 2).

The embedder must give the same bytes in every process, on every platform and
under every supported Python version, so nothing in it may depend on
``hash()``, on set or dict iteration order of hashed keys, or on a library
whose arithmetic differs between machines.
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
import subprocess
import sys
from collections.abc import Sequence

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ehr_strata.contracts import Embedder
from ehr_strata.embed.hashing import HashingEmbedder, normalise

TEXTS = [
    "serum potassium 5.9 mmol/L",
    "Family history; relative: Mother; 2026-10-05",
    "Aile \u00f6yk\u00fcs\u00fc: meme kanseri",
    "",
    "!!!",
]

# sha256 over the little-endian IEEE 754 doubles of one vector. The values
# were computed once with an independent implementation of algorithm v1 and
# are fixed here: a different digest on any platform or Python version means
# the embedder is not portable, or that the algorithm changed without a new
# version in ``model_id``.
KNOWN_ANSWERS = [
    (
        "serum potassium 5.9 mmol/L",
        256,
        "cbaf8252f184e96d169f85f06285c14aef72350dd66f38805af4a543236ee1a1",
    ),
    (
        "Aile \u00f6yk\u00fcs\u00fc: meme kanseri",
        64,
        "6a798120715b1ce7c02ae9ca00ddc12a3937e1f0fa207445e78f5097613513ad",
    ),
    (
        "\u0130stanbul I\u015eIK \u0131\u015f\u0131k Stra\u00dfe",
        256,
        "70511d0fabf93d36287bed5cdc17ad0a715d864a0cd5f90f7265b74e7e8b6441",
    ),
]


def packed(vector: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(vector)}d", *vector)


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    # Both are unit vectors, so the inner product is the cosine.
    return sum(a * b for a, b in zip(left, right, strict=True))


def test_default_dimension_and_model_id() -> None:
    embedder = HashingEmbedder()
    assert embedder.dim == 256
    assert embedder.model_id == "hashing-v1-256"
    assert isinstance(embedder, Embedder)


def test_model_id_names_the_dimension() -> None:
    assert HashingEmbedder(dim=64).model_id == "hashing-v1-64"
    assert len(HashingEmbedder(dim=64).embed(["potassium"])[0]) == 64


@pytest.mark.parametrize("dim", [0, -1, 4001])
def test_dimension_outside_the_index_limits_is_rejected(dim: int) -> None:
    # ADR-0003: an HNSW index holds at most 4,000 dimensions (halfvec).
    with pytest.raises(ValueError, match="dim"):
        HashingEmbedder(dim=dim)


@pytest.mark.parametrize("dim", [True, 256.0, "256"])
def test_dimension_must_be_an_integer(dim: object) -> None:
    with pytest.raises(TypeError, match="dim"):
        HashingEmbedder(dim=dim)  # type: ignore[arg-type]


@pytest.mark.parametrize(("text", "dim", "digest"), KNOWN_ANSWERS)
def test_known_answers(text: str, dim: int, digest: str) -> None:
    (vector,) = HashingEmbedder(dim=dim).embed([text])
    assert hashlib.sha256(packed(vector)).hexdigest() == digest


def test_one_token_by_hand() -> None:
    # "a" has two features: the word "w:a" (weight 1, bucket 1, sign +) and
    # the padded trigram "c:<a>" (weight 0.5, bucket 4, sign -). The bucket
    # and sign come from blake2b with an 8-byte digest read big-endian: the
    # lowest bit is the sign, the remaining bits modulo dim the bucket.
    for feature, bucket, positive in (("w:a", 1, True), ("c:<a>", 4, False)):
        value = int.from_bytes(
            hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest(), "big"
        )
        assert ((value >> 1) % 8, bool(value & 1)) == (bucket, positive)
    norm = math.sqrt(1.0 + 0.25)
    expected = [0.0, 1.0 / norm, 0.0, 0.0, -0.5 / norm, 0.0, 0.0, 0.0]
    assert HashingEmbedder(dim=8).embed(["a"]) == [expected]


@pytest.mark.parametrize("seed", ["0", "1", "4242"])
def test_same_bytes_in_another_process_with_another_hash_seed(seed: str) -> None:
    script = (
        "import struct, sys\n"
        "from ehr_strata.embed.hashing import HashingEmbedder\n"
        f"texts = {TEXTS!r}\n"
        "for vector in HashingEmbedder().embed(texts):\n"
        "    sys.stdout.write(struct.pack(f'<{len(vector)}d', *vector).hex() + '\\n')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env=os.environ | {"PYTHONHASHSEED": seed},
    )
    assert result.returncode == 0, result.stderr
    here = [packed(vector).hex() for vector in HashingEmbedder().embed(TEXTS)]
    assert result.stdout.split() == here


def test_text_without_tokens_is_the_first_basis_vector() -> None:
    # A zero vector has no direction, and cosine distance to it is undefined.
    # Every text without a token is given the same fixed unit vector instead.
    basis = [1.0] + [0.0] * 255
    assert HashingEmbedder().embed(["", "   ", "!!!", "; :"]) == [basis] * 4


def test_case_and_unicode_form_do_not_matter() -> None:
    embedder = HashingEmbedder()
    assert embedder.embed(["Serum POTASSIUM"]) == embedder.embed(["serum potassium"])
    # "\u00fc" composed, and "u" followed by a combining diaeresis.
    assert embedder.embed(["\u00f6yk\u00fcs\u00fc"]) == embedder.embed(["o\u0308yku\u0308su\u0308"])


@pytest.mark.parametrize(
    "spellings",
    [
        # Capital dotted I: lower() would give "i" + U+0307 and split the word.
        ["\u0130stanbul", "istanbul", "ISTANBUL", "Istanbul", "i\u0307stanbul"],
        # Dotless and dotted i in both cases: all four letters fold to "i".
        ["I\u015eIK", "\u0131\u015f\u0131k", "i\u015fik", "\u0130\u015e\u0130K"],
        ["D\u0130YABET", "diyabet", "DIYABET", "d\u0131yabet"],
        # Full case folding, not lower(): sharp s.
        ["Stra\u00dfe", "STRASSE", "strasse"],
    ],
)
def test_case_folding_is_the_same_for_every_spelling(spellings: list[str]) -> None:
    vectors = HashingEmbedder().embed(spellings)
    assert all(vector == vectors[0] for vector in vectors), spellings


def test_capital_dotted_i_does_not_split_a_word() -> None:
    embedder = HashingEmbedder()
    assert embedder.embed(["\u0130stanbul"]) != embedder.embed(["i stanbul"])


def test_other_diacritics_are_kept() -> None:
    embedder = HashingEmbedder()
    (umlaut,) = embedder.embed(["g\u00f6z"])
    (plain,) = embedder.embed(["goz"])
    assert umlaut != plain
    # A combining dot above is removed only after "i".
    assert embedder.embed(["z\u0307"]) != embedder.embed(["z"])


def test_punctuation_and_spacing_do_not_matter() -> None:
    embedder = HashingEmbedder()
    assert embedder.embed(["serum;  potassium\n"]) == embedder.embed(["serum potassium"])


def test_a_decimal_number_is_one_token() -> None:
    embedder = HashingEmbedder()
    (whole,) = embedder.embed(["5.9"])
    (split,) = embedder.embed(["5 9"])
    assert whole != split


def test_texts_that_share_tokens_are_closer_than_unrelated_texts() -> None:
    embedder = HashingEmbedder()
    lab, analyte, unrelated = embedder.embed(
        ["serum potassium 5.9 mmol/L", "potassium", "family history of breast cancer"]
    )
    assert cosine(lab, analyte) > 0.3
    assert cosine(lab, analyte) > cosine(lab, unrelated) + 0.3


def test_a_misspelling_stays_close_through_shared_character_ngrams() -> None:
    embedder = HashingEmbedder()
    word, typo, other = embedder.embed(["potassium", "potasium", "creatinine"])
    assert cosine(word, typo) > 0.4
    assert cosine(word, typo) > cosine(word, other)


@pytest.mark.property
@given(st.lists(st.text(max_size=40), max_size=8), st.sampled_from([1, 2, 8, 256]))
def test_every_vector_is_a_finite_unit_vector(texts: list[str], dim: int) -> None:
    vectors = HashingEmbedder(dim=dim).embed(texts)
    assert len(vectors) == len(texts)
    for vector in vectors:
        assert len(vector) == dim
        assert all(type(value) is float and math.isfinite(value) for value in vector)
        assert math.sqrt(sum(value * value for value in vector)) == pytest.approx(1.0, abs=1e-12)


@pytest.mark.property
@given(st.lists(st.text(max_size=40), max_size=8))
def test_batch_equals_one_by_one(texts: list[str]) -> None:
    embedder = HashingEmbedder()
    assert embedder.embed(texts) == [embedder.embed([text])[0] for text in texts]


def test_the_folded_text_is_composed_again() -> None:
    # Case folding decomposes U+01F0 into "j" and U+030C. The last step of
    # the frozen algorithm composes them again, so the token stays one word.
    assert normalise("ǰx") == "ǰx"
    assert normalise("İ́") == "í"
