# ADR-0006: Embedding model

## Decision
An `Embedder` interface with three backends:

1. `hashing`: deterministic, no model, no network. Used by unit tests.
2. `model2vec` with `minishlab/potion-base-8M` (MIT): CPU-only, no torch,
   256 dimensions. Default for `docker compose up` on a laptop and for CI
   smoke runs. Meant as an optional extra (`ehr-strata[model2vec]`), loaded
   by repository id and commit; see Pins.
3. `sentence-transformers`: any Hugging Face model, used on the GPU.

The evaluation model is **not chosen yet**. It is chosen by a bake-off on our
own development questions, because the published evidence does not transfer.

## Pins
Checked on 2026-12-13 (issue #21).

- **Model:** `minishlab/potion-base-8M` at commit
  `bf8b056651a2c21b8d2565580b8569da283cab23` (last modified 2026-03-27), read
  from `https://huggingface.co/api/models/minishlab/potion-base-8M`. The model
  card at that commit states `license: mit`; `config.json` gives
  `hidden_dim: 256` and `normalize: true`. It is a distillation of
  `BAAI/bge-base-en-v1.5`, English only. Only `config.json`,
  `model.safetensors` and `tokenizer.json` are downloaded. The backend
  refuses a branch or tag name as revision.
- **Normalisation:** every backend returns vectors of length one, so cosine
  similarity and inner product agree. A text without tokens becomes the first
  basis vector, never a zero vector, for which cosine distance is undefined.
  The shared contract suite (`tests/contract/test_embedder_contract.py`)
  holds every backend to this.
- **Empty text, the caller rule:** the basis vector is a guarantee for the
  store, not a meaningful embedding: every empty text has the same one. A
  caller therefore does not embed or index a text that is empty after
  stripping, and retrieval rejects an empty query instead of searching with
  it. Both are to be enforced in the indexer and retrieval issues; the
  embedders do not refuse empty text.
- **Hashing embedder:** `hashing-v1-256`, 256 dimensions. The algorithm is in
  `ehr_strata.embed.hashing`. It folds case with `str.casefold` and maps the
  Turkish dotless and dotted i, in both cases, to `i`; this is not Turkish
  locale folding, which the standard library does not have, and it gives up
  the difference between the two letters. Nothing has been indexed with the
  first form of the algorithm, so the id is still `v1`; any later change
  needs a new version in the model id.
- **Library: not pinned yet.** (This paragraph describes the state until the
  ADR-0010 amendment of 2026-12-14, which approved both points it names; see
  Pending decision for what remains to be done.) The extra would pin
  `model2vec==0.13.0` (MIT, released 2026-12-12; 0.12.1 of 2026-12-05 is the
  fallback) and `huggingface-hub==2.7.0` (Apache-2.0, 2026-12-10), which
  fetches the files at the pinned commit because `StaticModel.from_pretrained`
  of this version takes no revision. Neither pulls in torch. Both require
  `tqdm` (4.70.1 declares `MPL-2.0 AND MIT`), and MPL-2.0 is not a permissive
  licence: ADR-0010 allows it only as a development-only exception, so the
  licence check refuses the extra. `numpy` 2.5.5 declares
  `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0`; those are permissive
  but 0BSD, Zlib and CC0-1.0 are not on the ADR-0010 list either. The backend
  and its tests are in the repository; until ADR-0010 settles both points the
  extra is not declared, `get_embedder("model2vec")` fails with an error that
  names the two missing packages, and the tests of `make test-model` skip
  (see Pending decision).

## Pending decision
The `model2vec` backend is **inactive**. Its code, its unit tests (with a
fake model) and its tests against the real model are in the repository, but
its libraries are not declared, so no make target installs them. While they
are missing, `get_embedder("model2vec")` raises `Model2VecUnavailableError`,
whose message points here, and the tests marked `model` skip with a reason
that names this section and issue #21. The skip is conditioned on the two
libraries being importable (`tests/support/model2vec.py`), not a blanket
skip: with them installed the tests run, and a model that cannot be loaded
fails them. Issue #21 stays open for this backend.

**Update 2026-12-14:** both changes below were approved by the project
owner and are recorded in the ADR-0010 amendment of that date; the backend
stays inactive until the steps after the list are carried out.

To enable it, the project owner had to decide two changes to ADR-0010:

1. approve `tqdm` (4.70.1 declares `MPL-2.0 AND MIT`) as a runtime exception
   limited to the optional embedding extra, recorded in ADR-0010 with the
   other exceptions; and
2. add `0BSD`, `Zlib` and `CC0-1.0`, declared by `numpy` 2.5.5, to the
   permissive list of ADR-0010 and to `config/licence_allowlist.toml`.

Once both are approved, re-apply on a branch from `main`:

- `4844469` (on the branch of issue #21): the packaging test that requires
  the `model2vec` extra and its two exact pins;
- `90fb9a5` (same branch): the extra in `pyproject.toml` with
  `model2vec==0.13.0` and `huggingface-hub==2.7.0`, the lock entries in
  `uv.lock` and the CHANGELOG and ADR-0006 lines. The lock is regenerated
  with `uv lock` rather than taken from the commit, since `main` has moved;
  the pins are re-checked against PyPI first (rule 8).

Then record the model and the libraries in `NOTICE`, and make
`tests/unit/test_check_licences.py::test_installed_dependencies_of_this_project_pass`
run the checker with the extras, as `make licences` does, since the unit
jobs install none. `make test-model` then runs the 18 model tests against the
real model instead of skipping them.

## Serialised text
The serialiser (`ehr_strata.embed.serialise`) writes what a reader of the
entry would read: its name, relationship, date, code labels, quantities and
text items. Structural identifiers are left out: qualifiers (at-codes),
links, folder paths, provenance (the entry's own archetype ID among it) and
`contained_archetypes`, the archetype IDs of the clusters inside the entry
(ADR-0015, amendment of 2026-12-13). The rules and the structured filters
read those fields exactly; in the text they would only add tokens that
every entry of the same shape shares. A test pins that a record gives the
same text with or without contained archetypes.

## Bake-off shortlist
| Model | Licence | Size | Dim | Why |
|---|---|---|---|---|
| BAAI/bge-m3 | MIT | 568M | 1024 | Dense and sparse from one model; did well in earlier EHR retrieval studies. |
| Qwen3-Embedding-0.6B | Apache-2.0 | 0.6B | 1024 (Matryoshka) | Best-evidenced small model on MMTEB (mean 64.33). |
| granite-embedding-311m-multilingual-r2 | Apache-2.0 | 311M | 768 | Encoder-sized challenger, 32K context. |

BM25 and BGE-M3 sparse are included as lexical baselines. Qwen3-Embedding-4B
(2,560 dimensions, truncated or stored as `halfvec`) is run once as a quality
ceiling if GPU time allows.

## Rejected
- jina-embeddings v3, v4, v5: non-commercial licences.
- google/embeddinggemma-300m: Gemma terms, gated.
- Clinical-specific encoders (BioBERT, ClinicalBERT): trailed general models
  in the studies below.
- harrier-oss-v1-27b: does not fit a 24 GB GPU.

## Evidence, and why it is thin
- JMIR Medical Informatics, 7 May 2026 (e94241): ten models plus BM25 on three
  small clinical corpora. Rankings did not carry over between corpora; BM25
  was near-perfect on known-item queries; the authors recommend local
  validation.
- arXiv 2409.15163 and 2401.01943: general models beat medical-specific ones
  on EHR retrieval.
- Nothing was found that evaluates current models on short serialised
  structured entries, genomic variants or Turkish clinical text.
- Model-card details (licences, sizes, scores) were read through search
  summaries because huggingface.co was unreachable from the build
  environment. The bake-off issue re-checks each card before pinning.

## Selection criteria
Recall@10 and nDCG@10 on the development set, licence, peak memory and
throughput on one A10 and on CPU, and maturity. A model wins only if its gain
over the next smaller one is larger than the run-to-run spread.

## Consequences
Codes, units, LOINC identifiers and HGVS strings are filtered structurally and
never matched through embeddings.
