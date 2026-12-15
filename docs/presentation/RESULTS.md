# Results for the presentation (as of 15 December 2026)

Slide-ready figures for the openEHR Fellowship presentation. Every number here
is taken from the repository at `main` and can be checked against the linked
files. Nothing is projected or estimated. Data is synthetic throughout.

## 1. What has been built

| Component | Status | Where |
|---|---|---|
| Tier model as data (Tier 0 acute, Tier 1 chronic, Tier 2 hereditary), version 0.4 | done | `rules/tier_model.yaml`, ADR-0016 |
| Ingestion worker from EHRbase (REST + AQL), fail-closed, rebuildable index | done | ADR-0008 |
| Per-tier index on PostgreSQL 18 + pgvector, separate Tier 2 role | done | ADR-0003, ADR-0017 |
| Cross-tier link builder (shared codes, folders, family relationships) | done | ADR-0020 |
| Retrieval: tiered, flat vector, flat AQL, one contract | done | ADR-0022 |
| Synthetic cohort builder, hereditary family generator, deterministic loader | done | ADR-0012, ADR-0025 |
| Question generator, metrics, evaluation harness, pilot protocol | done | ADR-0023, `docs/eval/` |
| CI smoke run of the whole pipeline on 50 patients | done | `.github/workflows/eval-smoke.yml` |

## 2. Engineering evidence

| Check | Result |
|---|---|
| Unit, contract and property tests | about 3,800 passing |
| Integration tests against a real EHRbase 2.40.0 (no mocks) | about 450 passing |
| Type check (`mypy --strict`) | clean |
| Licence check of every dependency | 42 distributions pass, 2 by recorded exceptions |
| Architecture decision records | 26 |
| Merged pull requests, each independently reviewed | 48 |
| Backlog issues closed / open | 40 / 46 |

Every pull request was written test-first and reviewed by a separate agent that
re-ran the tests and used mutation testing (deliberately breaking the code to
check that a test catches it).

## 3. Measured performance

Tiered search, local stack, all tiers in scope:

| Data | Results per tier | Time per search |
|---|---|---|
| Standard test corpus | 10 | 8.9 ms |
| One synthetic patient, 960 records | 10 | 35 ms |
| One synthetic patient, 960 records | 100 | 148 ms |

Other figures:

- **Link building, 1,000 records:** 2.4 s and 10 MB, down from 184 s and 3.4 GB before groups were bounded.
- **Cohort load into EHRbase:**
  - 50 patients in 8.6 s.
  - 500 patients (1,069 compositions) in 29 s.
  - A rebuild writes nothing and gives a byte-identical manifest.
- **Pilot pipeline end to end:** 15.8 s (6 runs × 50 questions).

## 4. Pilot result (preliminary)

One run under the committed protocol `docs/eval/PILOT_PROTOCOL.md` (pilot-2),
on the 50-patient cohort and its 50 **development** questions, k = 30. Not the
evaluation; nothing tuned; run once; reproduced bit-identically by an
independent reviewer.

| System | Recall@30 | nDCG@30 | MRR | p50 latency |
|---|---|---|---|---|
| Flat vector | 0.500 | 0.437 | 0.450 | 9.8 ms |
| Flat AQL | 0.520 | 0.396 | 0.355 | 15.7 ms |
| Tiered, no time weighting | 0.420 | 0.382 | 0.403 | 8.4 ms |
| Tiered (full) | 0.420 | 0.360 | 0.373 | 8.1 ms |
| Tiered, no links | 0.420 | 0.360 | 0.373 | 6.9 ms |
| Tiered, no Tier 2 | 0.420 | 0.360 | 0.373 | 7.2 ms |

**Reading:**

- The tiered mode scores below both baselines in this pilot.
- Turning links or Tier 2 off changes nothing, and turning time weighting off helps a little.
- The tiered mode is the fastest of the three systems.

**Why the pilot cannot yet test the idea:**

- The embedder is a word-hashing stand-in, not a semantic model (ADR-0006 pending).
- The only template that EHRbase accepts clinical data against is the 2020 IPS draft. It gives Tier 1 only allergies and Tier 2 only 8 records.
- That template has no medications, no chronic-problem markers and no genetic variant results.
- It also forces placeholder entries into every record.
- There is no Synthea data yet, and no AQL-ordered baseline.

## 4b. Pilot 3 (preliminary): richer cohort, design gap found

One run under `docs/eval/PILOT_PROTOCOL_3.md` (pilot-3) on `ci50-v2`, a
50-patient cohort on a template generated from current CKM archetypes
(ADR-0026): Tier 0 384, Tier 1 184, Tier 2 24 records, no filler, genetic
variant results in each carrier's own EHR. 73 development questions over 14
types, k = 30. Reproduced exactly by an independent reviewer.

| System | Recall@30 | nDCG@30 | MRR | p50 latency |
|---|---|---|---|---|
| Flat AQL | 0.671 | 0.635 | 0.623 | 18.4 ms |
| Flat vector | 0.466 | 0.451 | 0.473 | 14.2 ms |
| Tiered, no time weighting | 0.288 | 0.297 | 0.329 | 10.2 ms |
| Tiered (full) | 0.288 | 0.272 | 0.301 | 12.0 ms |
| Tiered, no links | 0.288 | 0.272 | 0.301 | 7.6 ms |
| Tiered, no Tier 2 | 0.288 | 0.272 | 0.301 | 7.1 ms |

**What it shows.** The tiered mode returned no Tier 1 or Tier 2 record. It
enters at the patient's current acute records, and no link type in ADR-0020
joins those to the same patient's chronic history or genetic records
(different compositions, no shared codes, same-folder links off). The reviewer
found a path into Tier 1 or 2 in 0 of 50 patients. This is a gap in the link
design, not a code defect, and it is why the link and Tier 2 ablations change
nothing in either pilot.

**What it means for the talk.** The pipeline works end to end and the
evaluation is honest enough to expose a design gap. The tiered hypothesis is
not yet tested: the next step is a patient-level link from current acute
records to their own Tier 1 and Tier 2 records, recorded in a decision record
and tested as pilot-4 before any claim.

## 5. Findings worth presenting

- **AQL ordering.** EHRbase 2.40.0 sorts `ORDER BY` on entry paths as text, so 12 siblings come back 1, 2, 11, 12, 3. Without ORDER BY it returns rows in storage order.
- **CKM category.** CKM composition archetypes fix the category to `event`, so a tier model cannot rely on "persistent" compositions. Tier 1 has to come from entry archetypes and qualifiers.
- **Supplied UIDs.** EHRbase accepts a supplied composition UID only with the server's own system ID. That is enough for deterministic, re-runnable synthetic loads.
- **The 2020 IPS draft on CKM.**
  - It uses 11 archetypes that CKM has since superseded or withdrawn.
  - It states no licence.
  - Its two section templates cannot hold clinical content on EHRbase.
- **Template generation from CKM.** A valid OPT 1.4 can be generated reproducibly in code from the pinned CKM mirror and EHRbase accepts it (ADR-0026). CKM has no published `family_history` archetype, and `genomic_variant_result.v1` does not fit the slot its own text names.
- **Leakage through entry paths.** The ordinal in an entry path can reveal how many same-archetype Tier 2 entries come before a visible one. This is accepted as a residual and documented (ADR-0021).

## 6. Next steps before the evaluation

1. Patient-level link from current acute records to the same patient's Tier 1 and Tier 2 records; decision record, then pilot-4 on the same development questions.
2. The semantic embedding model in place of the hashing stand-in (needs the GPU).
3. Rename `current_medications` (#140); add an AQL-ordered baseline (#108); Synthea patients (#10).
4. Supervisor sign-off of the full evaluation protocol and the clinician rating sheet (#46), then the evaluation on held-out questions.
