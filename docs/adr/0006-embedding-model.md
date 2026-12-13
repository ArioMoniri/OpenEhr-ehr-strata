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
- **Library: not pinned yet, blocked by ADR-0010.** The extra would pin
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
  names the two missing packages, and `make test-model` fails.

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
