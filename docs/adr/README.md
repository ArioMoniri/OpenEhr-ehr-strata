# Decision records

Each record names the candidates, the evidence with dates, the criteria and
what was rejected. All evidence was gathered on 2026-12-13. Where a source
could only be read through search snippets (several hosts were unreachable
from the build environment), the record says so and the claim is re-verified
by the issue that pins the version.

| # | Decision | Status |
|---|---|---|
| 0001 | Language and tooling: Python 3.12+, uv, ruff, mypy | Proposed |
| 0002 | CDR: EHRbase 2.40.0 on PostgreSQL 16 | Proposed |
| 0003 | Index store and schema: PostgreSQL 18 + pgvector 1.0.0, one schema per tier | Proposed |
| 0004 | FHIR to openEHR: our own builder, not openFHIR | Proposed |
| 0005 | Templates and archetypes: reuse IPS OPTs, export the rest from Archetype Designer | Accepted 2026-12-13: start with IPS templates |
| 0006 | Embedding model: interface plus measured bake-off | Proposed, bake-off pending |
| 0007 | Reranker: optional stage, measured bake-off | Proposed, bake-off pending |
| 0008 | Change detection: AQL watermark on VERSION plus reconciliation; amended for the ingestion worker (#23) | Proposed |
| 0009 | API and MCP: FastAPI and the official `mcp` SDK 2.x | Proposed |
| 0010 | Licence policy and recorded exceptions | Accepted 2026-12-13 |
| 0011 | Terminology in published data (SNOMED CT, LOINC) | Accepted 2026-12-13 |
| 0012 | Hereditary data: families as separate EHRs, ClinVar and GenCC catalogue; amended: relative links name the proband entries they cover, how hereditary edges are matched | Proposed |
| 0013 | Time-dependent tiering: materialised `as_of` and Tier 0 bands | Accepted by the fellow 2026-12-13; to be shown to the supervisor |
| 0014 | GPU use: optional, Lambda `gpu_1x_a10` | Proposed |
| 0015 | Record and rule contracts: `RmLink`, `OverrideRef`, model invariants, rule file vocabulary, `jsonschema` 4.26.0 | Proposed |
| 0016 | Rule predicate semantics, qualifier keys for the flattener, v0.1 rule file decisions, `pyyaml` 6.0.4 | Accepted 2026-12-13 |
| 0017 | Index store contract and schema: `TierQuery`, `Hit`, `EdgeHit`, filter semantics, one model per index, the record in every row, Tier 2 edges, checked group roles | Proposed |
| 0018 | CI integration job: image pulls without an account (Docker Hub, then `mirror.gcr.io` by digest), containerd image store on the runner, no image cache, `actions/upload-artifact` v7.0.2 | Proposed |
| 0019 | Clinician overrides: a YAML file under version control, keyed on versioned object ID and entry path, duplicates refused, never out of Tier 2; ITEM_TAG deferred | Proposed |
| 0020 | Link source contract: pure sources over the records they are given, edges only between assigned records, both directions for symmetric types, hereditary edges in Tier 2, nothing of Tier 2 in other edges | Proposed |
| 0021 | Flattener: AQL entry paths with name predicates and `#n` ordinals, `record_id` encoding, data value mapping, date completion, entry times, qualifier sources as data (`extraction.yaml`), diagnostics instead of exceptions | Proposed |
| 0022 | Retrieval contract: scope as an argument, searched, withheld and not-requested tiers, no counts for withheld tiers, provenance and the edge path on every item, filters on entry items, one ranking per result, one tier rule for every mode | Proposed |
| 0023 | Evaluation file formats: split and content hash on question sets, ground truth by generator ID, run files with provenance and protocol, pilot versus final, "not rated" as a status | Proposed |
| 0024 | Templates: the 2020 IPS draft composition template (CKM 1013.26.376) for now, on superseded archetypes recorded against the CKM mirror's history | Accepted 2026-12-14 by the owner |
| 0025 | Loader IDs: uuid5 of kind, recipe, seed and generator IDs under a fixed namespace; IDs restricted to the contract pattern; the server's system ID on composition UIDs | Proposed |
| 0026 | A project composition template generated in code from the CKM mirror at `1801d13` (option (c) of ADR-0005): twelve current archetypes, four slots filled, nothing narrowed; what the generator does not support | Proposed |
