# Dependency graph and parallel groups

An issue's group is one more than the highest group among the issues it depends on. Issues in the same group have no dependency on each other and own different files, so they can run in parallel, at most four at a time. After a group merges, the full suite runs before the next group starts.

## Parallel groups

| Group | Issues |
|---|---|
| 1 | F1 Repository skeleton and tooling |
| 2 | F2 CI: lint, type check, unit tests, licence check, F3 Compose stack: EHRbase, its database, index database, T1 Contract: canonical record, tier assignment, rule file schema, D4 Variant catalogue from ClinVar and GenCC, D8 Terminology guard for committed data |
| 3 | F4 openEHR REST client, F6 CI: integration job with EHRbase, T3 Rules engine and tier_model.yaml v0.1, I1 Contract: index schema and IndexStore, I2 Serialiser and embedder backends |
| 4 | F5 Template set v0 and upload command, T2 Flattener: composition to canonical records, T4 Clinician overrides, I3 IndexStore implementation, I7 GPU embedder backend and Lambda runbook, L1 Contract: edges and LinkSource |
| 5 | D1 Composition builders, I4 Ingestion worker and change detection, L2 Link sources: RM LINK and shared codes, L3 Link sources: composition context, FOLDER, ITEM_TAG, L4 Hereditary link sources, R1 Contract: retrieval request, result, Retriever |
| 6 | D2 Fixture patients and golden files, D3 Synthea runner and FHIR conversion, D5 Hereditary generator, D6 Loader and manifest, I5 Rebuild command and rebuild property test, I6 Retier job, R2 Structured filters, R3 Time weighting, R4 Flat vector mode, R5 Flat AQL mode, A1 Contract: OpenAPI and MCP tool schemas, E1 Contract: evaluation file formats |
| 7 | D7 Cohort recipes: 50 for CI, 500 for evaluation, T5 Golden tier tests and unassigned report, L5 Link builder wiring and golden edge tests, E2 Evaluation protocol and rating sheet, E4 Metrics |
| 8 | R6 Tiered mode, E3 Question generator, X2 tier_model.md with a worked patient |
| 9 | R7 Golden retrieval tests on fixtures, R9 Reranker interface and bake-off, A2 REST service, A3 MCP server |
| 10 | R8 Embedding bake-off, A4 Provenance resolution, E5 Evaluation harness, P1 One-command start, X3 openehr_usage.md |
| 11 | E6 CI: 50-patient evaluation smoke run, E7 Report generator and clinician ratings, P2 Tutorial and user documentation, P3 Reference deployment with OpenTofu (optional), X1 Architecture and data-flow diagrams, X4 Demo script, recorded fallback and screenshots |
| 12 | X5 Written pack: what's new, limitations, community log, report outline, slides |

The stops fall after T5 (epic 3), after R7 to R9 (epic 6), at E2 (protocol sign-off) and after E7 (epic 8).

## Graph

```mermaid
flowchart LR
  subgraph E1["1. Foundations"]
    F1["F1 Repository skeleton and tooling"]
    F2["F2 CI: lint, type check, unit tests, licence check"]
    F3["F3 Compose stack: EHRbase, its database, index database"]
    F4["F4 openEHR REST client"]
    F5["F5 Template set v0 and upload command"]
    F6["F6 CI: integration job with EHRbase"]
  end
  subgraph E2["2. Data"]
    D1["D1 Composition builders"]
    D2["D2 Fixture patients and golden files"]
    D3["D3 Synthea runner and FHIR conversion"]
    D4["D4 Variant catalogue from ClinVar and GenCC"]
    D5["D5 Hereditary generator"]
    D6["D6 Loader and manifest"]
    D7["D7 Cohort recipes: 50 for CI, 500 for evaluation"]
    D8["D8 Terminology guard for committed data"]
  end
  subgraph E3["3. Tier model"]
    T1["T1 Contract: canonical record, tier assignment, rule file schema"]
    T2["T2 Flattener: composition to canonical records"]
    T3["T3 Rules engine and tier_model.yaml v0.1"]
    T4["T4 Clinician overrides"]
    T5["T5 Golden tier tests and unassigned report"]
  end
  subgraph E4["4. Index"]
    I1["I1 Contract: index schema and IndexStore"]
    I2["I2 Serialiser and embedder backends"]
    I3["I3 IndexStore implementation"]
    I4["I4 Ingestion worker and change detection"]
    I5["I5 Rebuild command and rebuild property test"]
    I6["I6 Retier job"]
    I7["I7 GPU embedder backend and Lambda runbook"]
  end
  subgraph E5["5. Links"]
    L1["L1 Contract: edges and LinkSource"]
    L2["L2 Link sources: RM LINK and shared codes"]
    L3["L3 Link sources: composition context, FOLDER, ITEM_TAG"]
    L4["L4 Hereditary link sources"]
    L5["L5 Link builder wiring and golden edge tests"]
  end
  subgraph E6["6. Retrieval"]
    R1["R1 Contract: retrieval request, result, Retriever"]
    R2["R2 Structured filters"]
    R3["R3 Time weighting"]
    R4["R4 Flat vector mode"]
    R5["R5 Flat AQL mode"]
    R6["R6 Tiered mode"]
    R7["R7 Golden retrieval tests on fixtures"]
    R8["R8 Embedding bake-off"]
    R9["R9 Reranker interface and bake-off"]
  end
  subgraph E7["7. API and MCP"]
    A1["A1 Contract: OpenAPI and MCP tool schemas"]
    A2["A2 REST service"]
    A3["A3 MCP server"]
    A4["A4 Provenance resolution"]
  end
  subgraph E8["8. Evaluation"]
    E1["E1 Contract: evaluation file formats"]
    E2["E2 Evaluation protocol and rating sheet"]
    E3["E3 Question generator"]
    E4["E4 Metrics"]
    E5["E5 Evaluation harness"]
    E6["E6 CI: 50-patient evaluation smoke run"]
    E7["E7 Report generator and clinician ratings"]
  end
  subgraph E9["9. Packaging and docs"]
    P1["P1 One-command start"]
    P2["P2 Tutorial and user documentation"]
    P3["P3 Reference deployment with OpenTofu (optional)"]
  end
  subgraph E10["10. Presentation pack"]
    X1["X1 Architecture and data-flow diagrams"]
    X2["X2 tier_model.md with a worked patient"]
    X3["X3 openehr_usage.md"]
    X4["X4 Demo script, recorded fallback and screenshots"]
    X5["X5 Written pack: what's new, limitations, community log, report outline, slides"]
  end
  F1 --> F2
  F1 --> F3
  F3 --> F4
  F4 --> F5
  F2 --> F6
  F3 --> F6
  F1 --> T1
  F5 --> D1
  D1 --> D2
  T1 --> D2
  D1 --> D3
  F1 --> D4
  D1 --> D5
  D4 --> D5
  F4 --> D6
  D1 --> D6
  D3 --> D7
  D5 --> D7
  D6 --> D7
  F1 --> D8
  T1 --> T2
  F4 --> T2
  T1 --> T3
  T3 --> T4
  T2 --> T5
  T3 --> T5
  D2 --> T5
  D6 --> T5
  T1 --> I1
  F3 --> I1
  T1 --> I2
  I1 --> I3
  I3 --> I4
  I2 --> I4
  T2 --> I4
  T3 --> I4
  F4 --> I4
  I4 --> I5
  I4 --> I6
  I2 --> I7
  I1 --> L1
  L1 --> L2
  T2 --> L2
  L1 --> L3
  F4 --> L3
  L1 --> L4
  D4 --> L4
  L2 --> L5
  L3 --> L5
  L4 --> L5
  I4 --> L5
  D2 --> L5
  L1 --> R1
  R1 --> R2
  I3 --> R2
  R1 --> R3
  R1 --> R4
  I3 --> R4
  I2 --> R4
  R1 --> R5
  F4 --> R5
  R2 --> R6
  R3 --> R6
  L5 --> R6
  R4 --> R6
  R4 --> R7
  R5 --> R7
  R6 --> R7
  R7 --> R8
  I7 --> R8
  R6 --> R9
  R1 --> A1
  A1 --> A2
  R6 --> A2
  R5 --> A2
  A1 --> A3
  R6 --> A3
  A2 --> A4
  R1 --> E1
  E1 --> E2
  E1 --> E3
  D7 --> E3
  E1 --> E4
  E3 --> E5
  E4 --> E5
  R7 --> E5
  A2 --> E5
  E5 --> E6
  F6 --> E6
  E5 --> E7
  A2 --> P1
  A3 --> P1
  D6 --> P1
  I5 --> P1
  P1 --> P2
  P1 --> P3
  P1 --> X1
  T5 --> X2
  L5 --> X2
  A2 --> X3
  P1 --> X4
  E7 --> X5
  X2 --> X5
  X3 --> X5
```
