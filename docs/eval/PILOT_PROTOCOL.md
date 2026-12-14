# Pilot protocol

Version: pilot-2

This is the protocol of the **pilot run**, decided by the project owner on
2026-12-14. It is **not the evaluation** and not the evaluation protocol:
that is `docs/eval/PROTOCOL.md` (issue #46), which needs the supervisor's
sign-off and the clinician raters, and is not written yet. Nothing in this
file stands in for it, and no pilot result is presented as an evaluation
result (`report_kind` and `report_title("pilot")` in
`ehr_strata.contracts.eval` enforce the label).

This file is committed on its own, before the harness code (issue #49) and
before any run. Every run file and every row of `results.csv` records its
version, the commit that holds it and the SHA-256 of its bytes; the harness
refuses a protocol that is not committed in the run's history.

## What the pilot is
- **Cohort:** `ci50` (`cohorts/ci50.yaml`, 50 synthetic patients, seed
  14050). Synthetic data only; the cohort is generated, never committed.
- **Questions:** the **development split only** of the questions the
  question generator (issue #47, `eval/question_templates.yaml` version 1)
  derives from ci50. Not one evaluation question is run, read or shown. The
  harness refuses a pilot on the evaluation split before any retrieval, and
  the run file and result formats refuse it again.
- **Relevance:** the generator's ground truth only (`relevance_source`
  `ground_truth`). **Automatic metrics only:** no clinician rating, no
  rating sheet, no rater.
- **Label:** every output is `run_kind` `pilot`.

## Arms
- `tiered`: the tiered mode (issue #37), default `TieredConfig`.
- `flat_vector`: the flat vector baseline (issue #35).
- `flat_aql`: the flat AQL baseline over EHRbase (issue #36), tiering at
  the index's `as_of`.
- `flat_aql_order`: the pure AQL order with no question filtering (issue
  #108), **if available**. On the date of this protocol it is not
  implemented (#108 is open), so the pilot runs without it and says so; it
  is added to a later pilot only through a new version of this file.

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
- The scope holds Tier 2 only for a run made with the Tier 2 scope (a
  `strata_reader_t2` login); the harness records `tier2_included` from that
  scope only, never from the ablation, so all six runs share it and are
  reported together. Only a run made without the Tier 2 scope is scored
  with Tier 2 entries removed from the relevant set.
- Embedding: the index's embedder (the hashing embedder while the model
  decision of ADR-0006 is pending); rule file `rules/tier_model.yaml`; no
  clinician overrides.

## Metrics
As `docs/eval/FORMATS.md` (Metric definitions) defines them, at k = 30:
Recall@k, Precision@k, nDCG@k and MRR, means over the questions with at
least one relevant entry, and latency p50 and p95 over every question. No
bootstrap interval and no significance test: with this few questions they
would claim more than a pilot can show.

## No tuning
No tuning. No setting, rule, template, threshold, weight or question is
changed because of a pilot result, and the pilot is not repeated with other
settings to pick the best. The ground truth is read only for scoring, after
every retrieval of the run has returned, never during retrieval. Filler
entries (which only fill the template's mandatory sections) are never
relevant; ground truth that names one is refused.

## Reporting
The results are preliminary. They are reported whatever they show,
including when the tiered arm does not beat a baseline, with the heading
`report_title("pilot")`, the commit, this protocol's version and SHA-256,
the cohort and the question set's hash. Run files and `results.csv` are
not committed.
