# State of the art, December 2026

Evidence gathered on 2026-12-13 for the Phase 0 decisions and for the
presentation's "research and supporting evidence" criterion.

**How to read this.** Several hosts (arxiv.org, huggingface.co,
ckm.openehr.org, specifications.openehr.org, discourse.openehr.org, snomed.org,
ncbi.nlm.nih.gov, lambda.ai) were unreachable from the build environment.
Claims marked **[R]** were read directly from a primary source (a git
repository, a changelog, PyPI). Claims marked **[S]** come from search-result
summaries of the primary page and must be checked against the full text before
they are cited in the report or on a slide.

## 1. The problem is documented

| Work | Finding relevant to us | Mark |
|---|---|---|
| Cao, Chen, Guo. *EHR-RAG: Bridging Long-Horizon Structured Electronic Health Records and Large Language Models via Enhanced Retrieval-Augmented Generation.* arXiv:2601.21340, 29 Jan 2026 | Existing approaches "rely on truncation or vanilla retrieval strategies that discard clinically relevant events and temporal dependencies". Event- and time-aware hybrid retrieval gives +10.76% average Macro-F1 on four long-horizon tasks. | [S] |
| Masayoshi et al. *EHR-MCP: Real-world Evaluation of Clinical Information Retrieval by Large Language Models via Model Context Protocol.* arXiv:2509.15957, 19 Sep 2025 (Keio University Hospital) | Near-perfect tool selection on simple tasks; weaker on time-dependent ones; long repetitive tool output can overflow the context window. Six tasks, eight patients. | [S] |
| *Can LLMs Reason Over Long Horizons?* arXiv:2610.00562, Oct 2026 | Compares full, recent, episodic, semantic and hybrid context strategies; more history does not guarantee better reasoning; selection and presentation matter. Closest evaluation analogue to ours. | [S] |
| Lee, Bach et al. *FHIR-AgentBench.* arXiv:2509.19319, ML4H 2025 | 2,931 questions on FHIR data; temporal reasoning and navigating thousands of resources are the hard parts. | [S] |
| *MedAgentBench* (Stanford). arXiv:2501.14654 | 300 tasks in a FHIR virtual EHR; best model 69.67% success. | [S] |

## 2. Prior art that overlaps with the idea

| Work | What it already does |
|---|---|
| Yang et al. *When OpenClaw Meets Hospital.* arXiv:2603.11721, Mar 2026 | Page-indexed patient memory with manifest-guided retrieval; argues flat vector retrieval fragments longitudinal structure. Closest architectural analogue. [S] |
| CliCARE, arXiv:2507.22533 (AAAI 2026); GRAIL, arXiv:2602.12828; Hybrid Graph RAG (UCL), arXiv:2602.00009 | Patient-specific temporal graphs and graph retrieval. [S] |
| CLI-RAG, arXiv:2507.06715 | Two-stage clinically structured retrieval over note types. [S] |
| RAPTOR, Sarthi et al., ICLR 2024, arXiv:2401.18059 | Multi-level retrieval tree with semantic layers. [S] |
| Xian et al., npj Digital Medicine, 14 Aug 2025, doi:10.1038/s41746-025-01872-z | Transformer patient embeddings on 102,739 eMERGE patients; one vector per patient. [S] |
| *Time-Aware Contrastive Transformer for Longitudinal Patient Representation Learning*, doi:10.64898/2026.06.23.26356236, about June 2026 | Longitudinal patient representation. Authors not verified. [S] |

### What appears to be new (no counter-example found)
1. A clinically meaningful three-tier partition (acute, chronic, hereditary)
   with a fixed entry tier and explicit typed links downward, instead of
   learned or similarity-based hops.
2. An openEHR-native implementation: tiers derived from archetype semantics,
   links and provenance resolving to composition UID plus archetype path.
3. A hereditary tier that joins family history and genomic variants at
   retrieval time, which the openEHR models leave unlinked.
4. A head-to-head comparison with flat AQL and flat vector retrieval on
   EHRbase.

Safe claim: "the first openEHR-native, provenance-preserving tiered
retrieval". Unsafe claim: "the first hierarchical memory for health records".

### The HNSW analogy
Malkov and Yashunin, IEEE TPAMI 2020;42(4):824-836, arXiv:1603.09320. HNSW
layers are assigned at random, not by meaning, and Munyampirwa, Lakshman and
Coleman (*Down with the Hierarchy*, ICML 2025, arXiv:2412.01940) show that a
flat graph matches HNSW in high dimensions. The analogy holds only for "enter
at a small coarse layer, then descend". Present it as a metaphor.

## 3. openEHR and AI tooling that exists

| Tool | What it does | What it does not do |
|---|---|---|
| deak-ai/openehr-mcp-server | MCP tools over EHRbase: list and get templates, create and delete compositions, ad-hoc AQL. | No tiering, links, vector retrieval or path-level provenance. |
| Cadasto/openehr-assistant-mcp (Sebastian Iancu) | CKM archetype search, ADL and AQL guidance. A modelling assistant. | Does not retrieve patient data. |
| ajinkyasabale-github/openehr-mcp | Natural language to AQL. | Flat AQL only. |
| Better Text2AQL | Natural language to AQL. | Flat AQL only. |

All [S]. EHRCON25 (Barcelona, October 2025) had an AI keynote and talks by
Iancu and Ramesh on openEHR and AI. No formal openEHR AI working group was
found.

## 4. openEHR facts the design rests on

- EHRbase latest: **2.40.0**, 2026-12-08 (the proforma names 2.35.1). [R]
- openEHR REST API **1.1.0** released 2026-07-19 and standardises tags at
  `/ehr/{ehr_id}/composition/{uid}/tags`; EHRbase still serves ITEM_TAG at an
  experimental path, off by default, and tags are not AQL-queryable. [R]
- RM 1.2.0 is unreleased; ITEM_TAG (SPECRM-87) sits in post-1.1.0 content. [R]
- EHRbase AQL supports `CONTAINS VERSION` with `commit_audit/time_committed`,
  but only latest versions; there is no change feed in the REST API. [R]
- EHRbase accepts only OPT 1.4; ADL2 endpoints return 501. [R]
- **`EVALUATION.family_history.v2` is in development (2.0.5-alpha), not
  published**, as is `COMPOSITION.family_history.v0`. [R, CKM mirror `1801d13`]
- `CLUSTER.genomic_variant_result.v1` is published (1.1.1) and is carried
  inside `OBSERVATION.laboratory_test_result.v1`; there is no genetic-test
  OBSERVATION and no trio or pedigree model. [R]
- `CLUSTER.problem_qualifier.v2` has a Course label element (`at0077`) with
  Acute, Acute-on-chronic and Chronic. This is a ready-made tier signal. [R]
- Genomics references: Mascia, Uva, Leo, Zanetti. *OpenEHR modeling for
  genomics in clinical practice.* Int J Med Inform 2018;120:147-156. Mascia et
  al. *The openEHR Genomics Project.* Stud Health Technol Inform
  2020;270:443-447, doi:10.3233/SHTI200199. [S]

## 5. Candidate contributions back to the community

These came out of planning and are candidates for `community.md` once raised:

1. ITEM_TAG endpoint path in EHRbase differs from REST API 1.1.0.
2. No standard change feed or event API for derived indexes.
3. Family history archetype still unpublished; our use is review input.
4. No model for linking a relative's variant result, or for a trio.
5. No open-source OPT 1.4 generator; EHRbase has no ADL2 support.
6. A shared tag vocabulary for tier membership (from the proforma).

## 6. Retrieval evidence

- Clinical embedding evidence is thin and does not transfer: JMIR Medical
  Informatics, 7 May 2026 (e94241) found rankings differed between corpora and
  BM25 was near-perfect on known-item queries. [S]
- General models beat medical-specific ones on EHR retrieval in
  arXiv:2409.15163 and arXiv:2401.01943. [S]
- Hybrid fusion: a tuned weighted combination generally beats reciprocal rank
  fusion (Bruch et al., arXiv:2210.11934; arXiv:2604.01733, 2026), and RRF is
  the sound default with no labelled data. [S]
- pgvector 1.0.0 (2026-12-08) turns on iterative index scans for HNSW by
  default, which suits filtered search. CVE-2026-3172 (parallel HNSW build
  overflow, 0.6.0 to 0.8.1) was fixed in 0.8.2. [R]

## 7. Corrections to the project proforma

| Proforma says | Found |
|---|---|
| EHRbase 2.35.1 | 2.40.0 is current (2026-12-08). |
| pgvector 0.8.2 | 1.0.0 is current (2026-12-08); the CVE statement is correct. |
| PostgreSQL 16+ | 16 for EHRbase (its recommendation); 19 is the current major, 18 chosen for the index. |
| Terraform | BUSL-1.1, not open source; OpenTofu proposed. |
| ITEM_TAG "scheduled for RM 1.2.0 and EHRbase already exposes as experimental" | Correct; additionally REST 1.1.0 now standardises a different path. |
| Family history archetype reused for Tier 2 | It is unpublished (in development). |
| BGE-M3, Qwen3-Embedding | Both still credible; choice to be measured. |
| Mascia et al. 2018 | Journal is Int J Med Inform. |
