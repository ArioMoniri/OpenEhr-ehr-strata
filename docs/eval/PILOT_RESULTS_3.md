# PILOT run on development questions: synthetic cohort, automatic metrics only, no clinician ratings. Not the evaluation.

This is the second pilot (pilot-3), on development questions, and not the
evaluation. The evaluation protocol is `docs/eval/PROTOCOL.md` (issue #46),
which is not written yet. Nothing here is an evaluation result.

## Run

| | |
|---|---|
| Protocol | `docs/eval/PILOT_PROTOCOL_3.md`, version `pilot-3`, committed in `f9840d252f5f7ec6acb8ba3198474348839d5497` |
| Protocol SHA-256 | `420af639193d3b8f552d9ec31e89f2947c1fb8067805eb3cace4b75c5e6e49c4` |
| Commit run from | `f9840d252f5f7ec6acb8ba3198474348839d5497` (clean tree, checked by the harness) |
| Command | `pytest -m eval_smoke tests/integration/test_pilot_3.py`, run once on 2026-12-15 |
| Cohort | `ci50-v2` (`cohorts/ci50-v2.yaml`, seed 14050), 50 synthetic patients, generator `project-builder`, project template `ehr_strata.project_summary.v0` (ADR-0026) |
| Split | development only; the evaluation split was not run |
| Question templates | `eval/question_templates.yaml` version 2 |
| Questions | 73 development questions, all 73 scored (at least one relevant entry each) |
| Question set SHA-256 | `5c8d8db5b17f3544021a436bcb779da21553e2ab219e3d8a164e914caa033938` |
| Ground truth SHA-256 | `71dc5e9a62b0aed7f9d181097851102f283e9f33f9a493f8938e2edc90385685` |
| Relevance | generator ground truth only (cohort plan and manifest), automatic metrics only |
| Rules | `rules/tier_model.yaml` version 0.4 |
| Embedder | `hashing-v1-256`, the hashing embedder (ADR-0006 pending) |
| Index `as_of` | 2026-12-01T12:00:00+00:00 |
| Tier 2 scope | yes (a `strata_reader_t2` login); `tier2_included` true for all six runs |
| k | 30 (`k_per_tier` 10) |
| Measured duration | 19.2 s from cohort build to the last check (local Docker stack) |

Development questions by type (73): allergies 6, chronic_problems 6,
current_medications 6, current_problems 6, family_history 2,
family_history_condition 2, latest_weight 6, long_term_medications 6,
recent_summary 6, relative_history 3, resolved_problems 6, variant_results 6,
weight_above 6, weight_history 6. The ci50-v2 cohort has no "Problem List"
or "Past History of Illnesses" section, so the `problem_list` and
`past_history` types of version 1 have no question on it.

## Results

Means over the 73 scored questions at k = 30; latency over all 73
questions, in milliseconds. The protocol fixes no confidence interval and no
significance test, so the CI columns are empty in `results.csv`.

| Arm | Ablation | Recall@30 | Precision@30 | nDCG@30 | MRR | CI | Latency p50 (ms) | Latency p95 (ms) |
|---|---|---|---|---|---|---|---|---|
| tiered | none | 0.288 | 0.0137 | 0.272 | 0.301 | none (protocol) | 12.0 | 18.0 |
| tiered | no_links | 0.288 | 0.0137 | 0.272 | 0.301 | none (protocol) | 7.6 | 11.2 |
| tiered | no_time | 0.288 | 0.0137 | 0.297 | 0.329 | none (protocol) | 10.2 | 13.6 |
| tiered | no_tier2 | 0.288 | 0.0137 | 0.272 | 0.301 | none (protocol) | 7.1 | 10.9 |
| flat_vector | none | 0.466 | 0.0205 | 0.451 | 0.473 | none (protocol) | 14.2 | 19.8 |
| flat_aql | none | 0.671 | 0.0297 | 0.635 | 0.623 | none (protocol) | 18.4 | 34.4 |

What the numbers show, without interpretation beyond them:

- The tiered arm is below both baselines on every metric. flat_aql has the
  highest Recall@30, nDCG@30 and MRR; flat_vector is second.
- `no_links` and `no_tier2` give the same Recall, Precision, nDCG and MRR as
  the full tiered arm. `no_time` gives a higher nDCG and MRR with the same
  Recall.
- Every item the tiered arm returned, under every ablation, is a Tier 0
  item: at most 2 items per question, none from Tier 1 or Tier 2, and no
  item for 6 of the 73 questions. flat_vector returned at most 4 items per
  question (Tier 0 and Tier 2, none from Tier 1), flat_aql at most 5 (all
  three tiers), with no item for 24 questions.
- Precision@30 is low for every arm because it divides by 30 and each
  question has one to a few relevant entries.

Recall@30 by question type (descriptive; computed from the stored run files
and the ground truth after the run, with the harness's own metric function):

| Arm / ablation | allergies | chronic_problems | current_medications | current_problems | family_history | family_history_condition | latest_weight | long_term_medications | recent_summary | relative_history | resolved_problems | variant_results | weight_above | weight_history |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tiered / none | 0.00 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 1.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.50 |
| tiered / no_links | 0.00 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 1.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.50 |
| tiered / no_time | 0.00 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 1.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.50 |
| tiered / no_tier2 | 0.00 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 1.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.50 |
| flat_vector / none | 0.00 | 0.00 | 0.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 1.00 | 1.00 | 0.00 | 1.00 | 0.00 | 0.50 |
| flat_aql / none | 0.00 | 1.00 | 1.00 | 0.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 1.00 | 0.00 | 1.00 | 1.00 | 1.00 |

- The tiered arm finds only what is in the recent episode (Tier 0, band
  current), which is where its entry search starts (issue #37). On this
  cohort no edge it follows leads from those items to the chronic history
  (Tier 1) or to the family history and variant results (Tier 2), so every
  Tier 1 and Tier 2 question scores 0 and the ablations that remove links
  or Tier 2 change nothing.
- No arm found an allergy or a resolved problem on this question set.

No setting, rule, template, threshold, weight or question was changed
because of these results, and the pilot was not repeated.

## Side by side with pilot-2

**The cohorts differ.** Pilot-2 ran on ci50 (IPS draft template, filler,
Tier 1 holding allergies only, 50 questions of version 1 templates); pilot-3
runs on ci50-v2 (project template, no filler, Tier 1 holding chronic
problems, allergies and medications, Tier 2 holding family history and
variant results, 73 questions of version 2 templates). The question sets
share no question. The two rows of a cell are not a before and after of
one system on one task and must not be read as a change in performance.

| Arm | Ablation | Recall@30 p2 / p3 | Precision@30 p2 / p3 | nDCG@30 p2 / p3 | MRR p2 / p3 | p50 ms p2 / p3 | p95 ms p2 / p3 |
|---|---|---|---|---|---|---|---|
| tiered | none | 0.420 / 0.288 | 0.0200 / 0.0137 | 0.360 / 0.272 | 0.373 / 0.301 | 8.1 / 12.0 | 12.3 / 18.0 |
| tiered | no_links | 0.420 / 0.288 | 0.0200 / 0.0137 | 0.360 / 0.272 | 0.373 / 0.301 | 6.9 / 7.6 | 8.1 / 11.2 |
| tiered | no_time | 0.420 / 0.288 | 0.0200 / 0.0137 | 0.382 / 0.297 | 0.403 / 0.329 | 8.4 / 10.2 | 11.3 / 13.6 |
| tiered | no_tier2 | 0.420 / 0.288 | 0.0200 / 0.0137 | 0.360 / 0.272 | 0.373 / 0.301 | 7.2 / 7.1 | 8.2 / 10.9 |
| flat_vector | none | 0.500 / 0.466 | 0.0227 / 0.0205 | 0.437 / 0.451 | 0.450 / 0.473 | 9.8 / 14.2 | 12.7 / 19.8 |
| flat_aql | none | 0.520 / 0.671 | 0.0213 / 0.0297 | 0.396 / 0.635 | 0.355 / 0.623 | 15.7 / 18.4 | 27.5 / 34.4 |

In both pilots the tiered arm is below both baselines on Recall@30 and
nDCG@30, and `no_links` and `no_tier2` equal the full tiered arm.

## Limitations

- **The tiered arm cannot reach Tier 1 or Tier 2 on this cohort, by
  construction.** No edge has an end in a `-recent` composition, so none of
  the 50 EHRs has a path from a current Tier 0 entry item into Tier 1 or
  Tier 2:
  - `same_composition` joins only entries of different tiers inside one
    composition, and every entry of `-recent` is Tier 0;
  - the recent, chronic and medication entries are uncoded free text, so
    `shared_code` cannot fire;
  - `same_folder` is off (`episode_parent=None`), and `-recent` is alone in
    its episode (`episode-2`);
  - the cohort has no `rm_links` and no tags.

  So this pilot does not test linked expansion, and `no_links` and
  `no_tier2` are no-ops by construction, not findings about links or
  Tier 2. This is a design gap between the cohort and the retrieval design,
  not a code defect: the code follows ADR-0020 and ADR-0022.
- `long_term_medications` does not discriminate: all 50 medication orders
  in ci50-v2 are recorded with an indefinite duration, so the question
  matches every order.
- `current_medications` cannot test "current". The project template
  records no medication status and no end date, so the question only asks
  what the medication summary lists. The type is to be renamed
  `listed_medications` before any final run (#140). That changes the
  question templates and the question-set hash, so pilot-3 is not re-run
  for it.
- The embedder is the hashing embedder (`hashing-v1-256`), a word-hashing
  stand-in rather than a semantic model, so the vector-based results
  (flat_vector and the dense half of tiered entry) do not reflect semantic
  retrieval (ADR-0006 pending).
- There is no Synthea: no patient comes from Synthea (`synthea_patients: 0`).
- The family history archetype in the project template,
  `openEHR-EHR-EVALUATION.family_history.v2` (2.0.5-alpha), is unpublished:
  it is `in_development` in the CKM mirror (ADR-0026).
- The variant result carries the ClinVar `name` of the catalogue row,
  verbatim, as the value of ELEMENT at0101 ("Variant") of
  `CLUSTER.genomic_variant_result.v1`: a ClinVar display label, not a
  validated or structured HGVS expression. The variant sits in the
  analyte's slot, not the "Test result" slot its archetype names (ADR-0026).
- One synthetic cohort of 50 patients, 73 development questions, automatic
  metrics against generator ground truth, no clinician ratings, no
  confidence interval. Family history types rest on 2 to 3 questions each.
- The question templates were extended (version 2) for this cohort before
  the run.
- There is no `flat_aql_order` arm (#108 is open), as the protocol states.

## Outputs

`results.csv`, the six run files (`runs/pilot/<arm>__<ablation>.json`), the
inputs and `duration_seconds.txt` are in `cohorts/out/pilot-3/` and are not
committed, as the protocol says.
