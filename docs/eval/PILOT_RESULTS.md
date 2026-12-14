# PILOT run on development questions: synthetic cohort, automatic metrics only, no clinician ratings. Not the evaluation.

This is a pilot on development questions and not the evaluation. The
evaluation protocol is `docs/eval/PROTOCOL.md` (issue #46), which is not
written yet. Nothing here is an evaluation result.

## Run

| | |
|---|---|
| Protocol | `docs/eval/PILOT_PROTOCOL.md`, version `pilot-2`, committed in `e19fc6e40bc3337d6ceb93646234f5f8d1ffa33c` |
| Protocol SHA-256 | `84fe42abf75e11986990413b34b90acbd735c20516b33b970be0d0c848968460` |
| Commit run from | `46e1b6d8dd2f4bb7ba01a3847d797146f9616303` (clean tree, checked by the harness) |
| Command | `make eval-smoke` (`tests/integration/test_eval_smoke.py`), run once on 2026-12-14 |
| Cohort | `ci50` (`cohorts/ci50.yaml`, seed 14050), 50 synthetic patients, generator `ips-builder` |
| Split | development only; the evaluation split was not run |
| Questions | 50 development questions, all 50 scored (at least one relevant entry each) |
| Question set SHA-256 | `18f35cd69d416034f52f2f5b6b6f1ee9da479b308338166d58e44db58b888ab6` |
| Ground truth SHA-256 | `35917f130c0a86e31b18d748a01338e6342268d0b4a7079ddf35438a912194b1` |
| Relevance | generator ground truth only, automatic metrics only |
| Rules | `rules/tier_model.yaml` version 0.4 |
| Embedder | `hashing-v1-256` (the hashing embedder; ADR-0006 pending) |
| Index `as_of` | 2026-12-01T12:00:00+00:00 |
| Tier 2 scope | yes (`strata_reader_t2` login); `tier2_included` true for all six runs |
| k | 30 (`k_per_tier` 10) |
| Measured duration | 15.8 s from cohort build to the last check (local Docker stack) |

Development questions by type: allergies 6, current_problems 6,
family_history 2, latest_weight 6, past_history 6, problem_list 6,
recent_summary 6, relative_history 2, weight_above 4, weight_history 6.

## Results

Means over the 50 scored questions at k = 30; latency over all 50
questions, in milliseconds. The protocol fixes no confidence interval and no
significance test, so the CI columns are empty in `results.csv` for every
run.

| Arm | Ablation | Recall@30 | Precision@30 | nDCG@30 | MRR | CI | Latency p50 (ms) | Latency p95 (ms) |
|---|---|---|---|---|---|---|---|---|
| tiered | none | 0.420 | 0.0200 | 0.360 | 0.373 | none (protocol) | 8.1 | 12.3 |
| tiered | no_links | 0.420 | 0.0200 | 0.360 | 0.373 | none (protocol) | 6.9 | 8.1 |
| tiered | no_time | 0.420 | 0.0200 | 0.382 | 0.403 | none (protocol) | 8.4 | 11.3 |
| tiered | no_tier2 | 0.420 | 0.0200 | 0.360 | 0.373 | none (protocol) | 7.2 | 8.2 |
| flat_vector | none | 0.500 | 0.0227 | 0.437 | 0.450 | none (protocol) | 9.8 | 12.7 |
| flat_aql | none | 0.520 | 0.0213 | 0.396 | 0.355 | none (protocol) | 15.7 | 27.5 |

What the numbers show, without interpretation beyond them:

- The tiered arm is below both baselines on Recall@30 and nDCG@30, and below
  flat_vector on MRR. flat_aql has the highest Recall@30; flat_vector has the
  highest nDCG@30 and MRR.
- `no_links` and `no_tier2` give the same Recall, Precision, nDCG and MRR as
  the full tiered arm on these 50 questions. `no_time` gives a higher nDCG
  and MRR than the full tiered arm, with the same Recall.
- Fifty questions, no interval: differences of this size may not hold on
  another question set.

No setting, rule, template, threshold, weight or question was changed
because of these results, and the pilot was not repeated.

## Limitations

- Tier 1 holds allergies only.
- Tier 2 has 8 records.
- There is no Synthea: no patient comes from Synthea (`synthea_patients: 0`).
- The variants are not in the EHR.
- The IPS draft template is in use (ADR-0024).
- There is no `flat_aql_order` arm (#108 is open), as the protocol states.
- Filler is present: entries that only fill the template's mandatory
  sections are in the cohort; they are never relevant.
- The embedder is the hashing embedder (`hashing-v1-256`), a word-hashing
  stand-in rather than a semantic model, so the vector-based results
  (flat_vector and the dense half of tiered entry) do not reflect semantic
  retrieval (ADR-0006 pending).
- One synthetic cohort of 50 patients, 50 development questions, automatic
  metrics against generator ground truth, no clinician ratings.

## Outputs

`results.csv`, the six run files (`runs/pilot/<arm>__<ablation>.json`), the
inputs and `duration_seconds.txt` are not committed, as the protocol says.
