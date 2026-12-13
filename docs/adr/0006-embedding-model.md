# ADR-0006: Embedding model

## Decision
An `Embedder` interface with three backends:

1. `hashing`: deterministic, no model, no network. Used by unit tests.
2. `model2vec` with `minishlab/potion-base-8M` (MIT): CPU-only, no torch.
   Default for `docker compose up` on a laptop and for CI smoke runs.
3. `sentence-transformers`: any Hugging Face model, used on the GPU.

The evaluation model is **not chosen yet**. It is chosen by a bake-off on our
own development questions, because the published evidence does not transfer.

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
