# ADR-0006: Embedding model

## Decision
An `Embedder` interface with three backends:

1. `hashing`: deterministic, no model, no network. Used by unit tests.
2. `model2vec` with `minishlab/potion-base-8M` (MIT): CPU-only, no torch,
   256 dimensions. Default for `docker compose up` on a laptop and for CI
   smoke runs. An optional extra (`ehr-strata[model2vec]`), loaded by
   repository id and commit; see Pins.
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
- **Hashing embedder:** `hashing-v1-256`, 256 dimensions. The algorithm is in
  `ehr_strata.embed.hashing`; any change to it needs a new version in the
  model id.
- **Library:** `model2vec==0.13.0` (MIT, released 2026-12-12) and
  `huggingface-hub==2.7.0` (Apache-2.0), which downloads the files at the
  pinned commit because `StaticModel.from_pretrained` of this version takes
  no revision. model2vec 0.13.0 was one day old; against 0.12.1 (2026-12-05)
  it adds a Rust backend for sparse models, which is not used here, and
  0.12.1 is the fallback. It does not pull in torch. What it installs, with
  the licence each distribution declares: numpy 2.5.5
  (BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0), tokenizers 0.23.3
  (Apache-2.0), safetensors 0.8.0 (Apache-2.0), model2vec-rs 0.6.1 (MIT),
  jinja2 3.1.6 and markupsafe 3.0.4 (BSD-3-Clause), pyyaml 6.0.4 (MIT),
  tqdm 4.70.1 (MPL-2.0 AND MIT), and through huggingface-hub: hf-xet 1.8.2
  (Apache-2.0), httpx2 and httpcore2 2.18.1 (BSD-3-Clause), anyio 4.16.0,
  h11 0.16.0, filelock 4.5.3 and truststore 0.10.5 (MIT), click 8.5.1,
  fsspec 2026.9.0 and idna 3.22 (BSD-3-Clause), packaging 26.4
  (Apache-2.0 OR BSD-2-Clause), typing-extensions 4.16.0 (PSF-2.0).
- **Open, needs a decision under ADR-0010:** two of these are outside the
  allow-list as it stands. tqdm is MPL-2.0 AND MIT and is required by both
  model2vec and huggingface-hub, and ADR-0010 has no runtime exception.
  numpy's expression names 0BSD, Zlib and CC0-1.0 for bundled components;
  all three are permissive but not listed. Until ADR-0010 and
  `config/licence_allowlist.toml` are changed, `make licences` fails with the
  extra installed. Nothing in ADR-0010 was changed by issue #21.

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
