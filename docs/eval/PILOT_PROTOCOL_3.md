# Pilot protocol 3

Version: pilot-3

This is the protocol of the **second pilot run**, on the cohort built on
the project template (ADR-0026), issue #138. It is **not the evaluation**
and not the evaluation protocol: that is `docs/eval/PROTOCOL.md` (issue
#46), which needs the supervisor's sign-off and the clinician raters, and is
not written yet. No pilot result is presented as an evaluation result
(`report_kind` and `report_title("pilot")` in `ehr_strata.contracts.eval`
enforce the label).

`docs/eval/PILOT_PROTOCOL.md` (pilot-2) is unchanged and still fixes the
first pilot and `make eval-smoke` on ci50. This file is a new version for a
new cohort. It is committed on its own, before any pilot-3 run. Every run
file and every row of `results.csv` records its version, the commit that
holds it and the SHA-256 of its bytes; the harness refuses a protocol that
is not committed in the run's history (`harness.PILOT_3_PROTOCOL`,
`harness.PILOT_3_PROTOCOL_VERSION`).

## What changes from pilot-2
Only the cohort and the question templates:
- **Cohort:** `ci50-v2` (`cohorts/ci50-v2.yaml`, 50 synthetic patients,
  seed 14050, generator `project-builder`) instead of ci50. Tier 1 holds
  chronic problems, allergies and medications; Tier 2 holds family history
  and variant results; there is no filler. Synthetic data only; the cohort
  is generated, never committed.
- **Questions:** `eval/question_templates.yaml` **version 2**. It keeps the
  ten types of version 1 and adds six that the project template's content
  supports: `chronic_problems`, `resolved_problems`, `current_medications`
  (what the medication summary lists; the template records no medication
  status), `long_term_medications` (orders with an indefinite duration),
  `family_history_condition` and `variant_results`. The templates were
  changed before this protocol and before any run; no final run exists.

Everything else is as pilot-2.

## What the pilot is
- **Split:** the **development split only** of the questions the question
  generator derives from ci50-v2. Not one evaluation question is run, read
  or shown. The harness refuses a pilot on the evaluation split before any
  retrieval, and the run file and result formats refuse it again.
- **Relevance:** the generator's ground truth only (`relevance_source`
  `ground_truth`), derived from the cohort plan and the loader's manifest.
  **Automatic metrics only:** no clinician rating, no rater.
- **Label:** every output is `run_kind` `pilot`.

## Arms
- `tiered`: the tiered mode (issue #37), default `TieredConfig`.
- `flat_vector`: the flat vector baseline (issue #35).
- `flat_aql`: the flat AQL baseline over EHRbase (issue #36), tiering at
  the index's `as_of`.
- `flat_aql_order`: not implemented (#108 is open), so, as in pilot-2, the
  pilot runs without it and says so.

## Ablations
Of the tiered arm, one at a time:
- `no_links`: no edge is followed.
- `no_time`: no time weighting.
- `no_tier2`: Tier 2 is not searched. The run is scored on the same
  relevant set as the full system: a relevant Tier 2 entry it does not
  return counts as a miss (ADR-0023, amendment of 2026-12-14).

So the pilot is six runs: `tiered` with `none`, `no_links`, `no_time` and
`no_tier2`; `flat_vector` with `none`; `flat_aql` with `none`.

## Retrieval settings
- k = 30: `ranked()` is cut at 30 for every arm, `k_per_tier` 10.
- Every question is asked of its own patient's EHR at the question's
  `as_of` (the cohort's reference instant), with the question's structured
  filters unchanged (numbers stay numbers), the default time weighting and
  `max_tier` 2.
- All six runs are made with the Tier 2 scope (a login in
  `strata_reader_t2`); `tier2_included` is true for all of them.
- **Embedding: the hashing embedder** (`hashing-v1-256`), a word-hashing
  stand-in, not a semantic model, while the model decision of ADR-0006 is
  pending. Rule file `rules/tier_model.yaml`; no clinician overrides.

## Metrics
As `docs/eval/FORMATS.md` (Metric definitions) defines them, at k = 30:
Recall@k, Precision@k, nDCG@k and MRR, means over the questions with at
least one relevant entry, and latency p50 and p95 over every question. No
bootstrap interval and no significance test.

## How it is run
Once, from a clean committed tree, against the local compose stack:
`tests/integration/test_pilot_3.py` (marker `eval_smoke`), which builds
ci50-v2, generates its questions, ingests it with the link builder and calls
`run_harness` with this file and version.

## No tuning
No tuning. No setting, rule, template, threshold, weight or question is
changed because of a pilot result, and the pilot is not repeated with other
settings to pick the best. The ground truth is read only for scoring, after
every retrieval of the run has returned.

## Reporting
The results are preliminary. They are reported whatever they show,
including when the tiered arm does not beat a baseline, in
`docs/eval/PILOT_RESULTS_3.md` with the heading `report_title("pilot")`, the
commit, this protocol's version and SHA-256, the cohort, the question set's
hash and the question counts per type, beside the pilot-2 results with the
statement that the cohorts differ. Run files and `results.csv` are not
committed.
