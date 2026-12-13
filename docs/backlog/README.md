# Backlog

Draft issues, one file each. IDs are local (F, D, T, I, L, R, A, E, P, X) until they are created as GitHub issues, when each file gets its issue number. Sizes: S about half a day, M one to two days, L three or more.

59 issues in 10 epics.

## Epic 1: Foundations

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| F1 | Repository skeleton and tooling | S | none | 1 |
| F2 | CI: lint, type check, unit tests, licence check | S | F1 | 2 |
| F3 | Compose stack: EHRbase, its database, index database | M | F1 | 2 |
| F4 | openEHR REST client | M | F3 | 3 |
| F5 | Template set v0 and upload command | M | F4 | 4 |
| F6 | CI: integration job with EHRbase | S | F2, F3 | 3 |

## Epic 2: Data

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| D1 | Composition builders | M | F5 | 5 |
| D2 | Fixture patients and golden files | L | D1, T1 | 6 |
| D3 | Synthea runner and FHIR conversion | L | D1 | 6 |
| D4 | Variant catalogue from ClinVar and GenCC | S | F1 | 2 |
| D5 | Hereditary generator | L | D1, D4 | 6 |
| D6 | Loader and manifest | M | F4, D1 | 6 |
| D7 | Cohort recipes: 50 for CI, 500 for evaluation | S | D3, D5, D6 | 7 |
| D8 | Terminology guard for committed data | S | F1 | 2 |

## Epic 3: Tier model

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| T1 | Contract: canonical record, tier assignment, rule file schema (contract) | S | F1 | 2 |
| T2 | Flattener: composition to canonical records | L | T1, F4 | 4 |
| T3 | Rules engine and tier_model.yaml v0.1 | M | T1 | 3 |
| T4 | Clinician overrides | S | T3 | 4 |
| T5 | Golden tier tests and unassigned report | M | T2, T3, D2, D6 | 7 |

## Epic 4: Index

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| I1 | Contract: index schema and IndexStore (contract) | M | T1, F3 | 3 |
| I2 | Serialiser and embedder backends | M | T1 | 3 |
| I3 | IndexStore implementation | M | I1 | 4 |
| I4 | Ingestion worker and change detection | M | I3, I2, T2, T3, F4 | 5 |
| I5 | Rebuild command and rebuild property test | M | I4 | 6 |
| I6 | Retier job | S | I4 | 6 |
| I7 | GPU embedder backend and Lambda runbook | S | I2 | 4 |

## Epic 5: Links

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| L1 | Contract: edges and LinkSource (contract) | S | I1 | 4 |
| L2 | Link sources: RM LINK and shared codes | M | L1, T2 | 5 |
| L3 | Link sources: composition context, FOLDER, ITEM_TAG | M | L1, F4 | 5 |
| L4 | Hereditary link sources | M | L1, D4 | 5 |
| L5 | Link builder wiring and golden edge tests | M | L2, L3, L4, I4, D2 | 7 |

## Epic 6: Retrieval

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| R1 | Contract: retrieval request, result, Retriever (contract) | S | L1 | 5 |
| R2 | Structured filters | M | R1, I3 | 6 |
| R3 | Time weighting | S | R1 | 6 |
| R4 | Flat vector mode | M | R1, I3, I2 | 6 |
| R5 | Flat AQL mode | M | R1, F4 | 6 |
| R6 | Tiered mode | L | R2, R3, L5, R4 | 8 |
| R7 | Golden retrieval tests on fixtures | M | R4, R5, R6 | 9 |
| R8 | Embedding bake-off | S | R7, I7 | 10 |
| R9 | Reranker interface and bake-off | S | R6 | 9 |

## Epic 7: API and MCP

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| A1 | Contract: OpenAPI and MCP tool schemas (contract) | S | R1 | 6 |
| A2 | REST service | M | A1, R6, R5 | 9 |
| A3 | MCP server | M | A1, R6 | 9 |
| A4 | Provenance resolution | S | A2 | 10 |

## Epic 8: Evaluation

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| E1 | Contract: evaluation file formats (contract) | S | R1 | 6 |
| E2 | Evaluation protocol and rating sheet | S | E1 | 7 |
| E3 | Question generator | M | E1, D7 | 8 |
| E4 | Metrics | S | E1 | 7 |
| E5 | Evaluation harness | M | E3, E4, R7, A2 | 10 |
| E6 | CI: 50-patient evaluation smoke run | S | E5, F6 | 11 |
| E7 | Report generator and clinician ratings | M | E5 | 11 |

## Epic 9: Packaging and docs

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| P1 | One-command start | M | A2, A3, D6, I5 | 10 |
| P2 | Tutorial and user documentation | M | P1 | 11 |
| P3 | Reference deployment with OpenTofu (optional) | M | P1 | 11 |

## Epic 10: Presentation pack

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| X1 | Architecture and data-flow diagrams | S | P1 | 11 |
| X2 | tier_model.md with a worked patient | M | T5, L5 | 8 |
| X3 | openehr_usage.md | S | A2 | 10 |
| X4 | Demo script, recorded fallback and screenshots | M | P1 | 11 |
| X5 | Written pack: what's new, limitations, community log, report outline, slides | M | E7, X2, X3 | 12 |

