# ADR-0007: Reranker

## Decision
Reranking is an optional stage behind a `Reranker` interface, off by default.
It is switched on only if the bake-off shows a gain on the development set
that justifies its latency.

## Candidates
- **BAAI/bge-reranker-v2-m3** (Apache-2.0, 568M; ONNX and int8 builds exist;
  MMTEB-R 58.36).
- **Qwen3-Reranker-0.6B** (Apache-2.0; MMTEB-R 66.36; not in the reranker
  architectures listed by text-embeddings-inference, so served through
  sentence-transformers).

## Rejected
jina-reranker v2, v3, v3.5 (CC BY-NC). mxbai-rerank-v3-listwise (no open
weights found).

## Evidence
Model cards and repository READMEs read 2026-12-13, partly through search
summaries. No published comparison on structured clinical entries was found,
hence the measured bake-off.
