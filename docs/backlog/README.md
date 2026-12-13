# Backlog

Draft issues, one file each. IDs are local (F, D, T, I, L, R, A, E, P, X) until they are created as GitHub issues, when each file gets its issue number. Sizes: S about half a day, M one to two days, L three or more.

59 issues in 10 epics.

## Epic 1: Foundations

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #1 (F1) | Repository skeleton and tooling | S | none | 1 |
| #2 (F2) | CI: lint, type check, unit tests, licence check | S | #1 (F1) | 2 |
| #3 (F3) | Compose stack: EHRbase, its database, index database | M | #1 (F1) | 2 |
| #4 (F4) | openEHR REST client | M | #3 (F3) | 3 |
| #5 (F5) | Template set v0 and upload command | M | #4 (F4) | 4 |
| #6 (F6) | CI: integration job with EHRbase | S | #2 (F2), #3 (F3) | 3 |

## Epic 2: Data

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #8 (D1) | Composition builders | M | #5 (F5) | 5 |
| #9 (D2) | Fixture patients and golden files | L | #8 (D1), #7 (T1) | 6 |
| #10 (D3) | Synthea runner and FHIR conversion | L | #8 (D1) | 6 |
| #11 (D4) | Variant catalogue from ClinVar and GenCC | S | #1 (F1) | 2 |
| #12 (D5) | Hereditary generator | L | #8 (D1), #11 (D4) | 6 |
| #13 (D6) | Loader and manifest | M | #4 (F4), #8 (D1) | 6 |
| #14 (D7) | Cohort recipes: 50 for CI, 500 for evaluation | S | #10 (D3), #12 (D5), #13 (D6) | 7 |
| #15 (D8) | Terminology guard for committed data | S | #1 (F1) | 2 |

## Epic 3: Tier model

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #7 (T1) | Contract: canonical record, tier assignment, rule file schema (contract) | S | #1 (F1) | 2 |
| #16 (T2) | Flattener: composition to canonical records | L | #7 (T1), #4 (F4) | 4 |
| #17 (T3) | Rules engine and tier_model.yaml v0.1 | M | #7 (T1) | 3 |
| #18 (T4) | Clinician overrides | S | #17 (T3) | 4 |
| #19 (T5) | Golden tier tests and unassigned report | M | #16 (T2), #17 (T3), #9 (D2), #13 (D6) | 7 |

## Epic 4: Index

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #20 (I1) | Contract: index schema and IndexStore (contract) | M | #7 (T1), #3 (F3) | 3 |
| #21 (I2) | Serialiser and embedder backends | M | #7 (T1) | 3 |
| #22 (I3) | IndexStore implementation | M | #20 (I1) | 4 |
| #23 (I4) | Ingestion worker and change detection | M | #22 (I3), #21 (I2), #16 (T2), #17 (T3), #4 (F4) | 5 |
| #24 (I5) | Rebuild command and rebuild property test | M | #23 (I4) | 6 |
| #25 (I6) | Retier job | S | #23 (I4) | 6 |
| #26 (I7) | GPU embedder backend and Lambda runbook | S | #21 (I2) | 4 |

## Epic 5: Links

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #27 (L1) | Contract: edges and LinkSource (contract) | S | #20 (I1) | 4 |
| #28 (L2) | Link sources: RM LINK and shared codes | M | #27 (L1), #16 (T2) | 5 |
| #29 (L3) | Link sources: composition context, FOLDER, ITEM_TAG | M | #27 (L1), #4 (F4) | 5 |
| #30 (L4) | Hereditary link sources | M | #27 (L1), #11 (D4) | 5 |
| #31 (L5) | Link builder wiring and golden edge tests | M | #28 (L2), #29 (L3), #30 (L4), #23 (I4), #9 (D2) | 7 |

## Epic 6: Retrieval

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #32 (R1) | Contract: retrieval request, result, Retriever (contract) | S | #27 (L1) | 5 |
| #33 (R2) | Structured filters | M | #32 (R1), #22 (I3) | 6 |
| #34 (R3) | Time weighting | S | #32 (R1) | 6 |
| #35 (R4) | Flat vector mode | M | #32 (R1), #22 (I3), #21 (I2) | 6 |
| #36 (R5) | Flat AQL mode | M | #32 (R1), #4 (F4) | 6 |
| #37 (R6) | Tiered mode | L | #33 (R2), #34 (R3), #31 (L5), #35 (R4) | 8 |
| #38 (R7) | Golden retrieval tests on fixtures | M | #35 (R4), #36 (R5), #37 (R6) | 9 |
| #39 (R8) | Embedding bake-off | S | #38 (R7), #26 (I7) | 10 |
| #40 (R9) | Reranker interface and bake-off | S | #37 (R6) | 9 |

## Epic 7: API and MCP

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #41 (A1) | Contract: OpenAPI and MCP tool schemas (contract) | S | #32 (R1) | 6 |
| #42 (A2) | REST service | M | #41 (A1), #37 (R6), #36 (R5) | 9 |
| #43 (A3) | MCP server | M | #41 (A1), #37 (R6) | 9 |
| #44 (A4) | Provenance resolution | S | #42 (A2) | 10 |

## Epic 8: Evaluation

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #45 (E1) | Contract: evaluation file formats (contract) | S | #32 (R1) | 6 |
| #46 (E2) | Evaluation protocol and rating sheet | S | #45 (E1) | 7 |
| #47 (E3) | Question generator | M | #45 (E1), #14 (D7) | 8 |
| #48 (E4) | Metrics | S | #45 (E1) | 7 |
| #49 (E5) | Evaluation harness | M | #47 (E3), #48 (E4), #38 (R7), #42 (A2) | 10 |
| #50 (E6) | CI: 50-patient evaluation smoke run | S | #49 (E5), #6 (F6) | 11 |
| #51 (E7) | Report generator and clinician ratings | M | #49 (E5) | 11 |

## Epic 9: Packaging and docs

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #52 (P1) | One-command start | M | #42 (A2), #43 (A3), #13 (D6), #24 (I5) | 10 |
| #53 (P2) | Tutorial and user documentation | M | #52 (P1) | 11 |
| #54 (P3) | Reference deployment with OpenTofu (optional) | M | #52 (P1) | 11 |

## Epic 10: Presentation pack

| ID | Title | Size | Depends on | Group |
|---|---|---|---|---|
| #55 (X1) | Architecture and data-flow diagrams | S | #52 (P1) | 11 |
| #56 (X2) | tier_model.md with a worked patient | M | #19 (T5), #31 (L5) | 8 |
| #57 (X3) | openehr_usage.md | S | #42 (A2) | 10 |
| #58 (X4) | Demo script, recorded fallback and screenshots | M | #52 (P1) | 11 |
| #59 (X5) | Written pack: what's new, limitations, community log, report outline, slides | M | #51 (E7), #56 (X2), #57 (X3) | 12 |

