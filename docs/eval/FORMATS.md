# Evaluation file formats

The models are in `ehr_strata.contracts.eval`; the decisions in ADR-0023.
JSON Schemas come from `Model.model_json_schema()`. Every format has
`format_version` `"1"` where it is a JSON file.

| File | Model | Written by |
|---|---|---|
| `questions/<split>.json` | `QuestionSet` | question generator (#47) |
| `ground_truth/<split>.json` | `GroundTruth` | question generator (#47) |
| `runs/<run_kind>/<arm>__<ablation>.json` | `RunFile` | harness (#49) |
| `results.csv` | `ResultRow` per row | harness (#49) |
| `ratings.csv` | `RatingRow` per row | clinician raters (#46, #51) |
| `blinding_key.json` | `BlindingKey` | harness, kept from the raters |

## Question set
`split` is `development` or `evaluation`; tuning uses only the development
set. `content_sha256` is the SHA-256 of
`{"split": ..., "questions": [...]}` as JSON with sorted keys and no spaces;
a set whose hash does not match is refused. Each question: `question_id`,
`question_type`, `patient_generator_id`, `text`, `as_of` (with offset),
`filters` (`StructuredFilter`s; numbers stay numbers) and `for_rating`
(evaluation split only). No patient is in both splits
(`check_disjoint_splits`).

## Ground truth
`question_set_sha256` and `judgements`: `question_id`, `generator_id` (the
composition's), `entry_path`, `grade` 1 (partly relevant) to 3 (essential).
An entry with no judgement is not relevant. UIDs come only from the manifest
(`resolve_ground_truth`). The ground truth is derived from the generator,
never from a retrieval run, and the harness reads it only for scoring.

## Run file
Header: `run_kind` (`pilot` | `final`), `arm` (`tiered`, `flat_vector`,
`flat_aql`, `flat_aql_order`), `ablation` (`none`, `no_links`, `no_time`,
`no_tier2`; the first two in the tiered arm only), `protocol` (version,
commit, sha256), `commit` (40 hex, clean tree), `question_set_sha256`,
`split`, `cohort` (`kind` `synthetic`, recipe, seed, size), `k`,
`index_version`, `tier2_included`. A final run is on the evaluation split.

Per question: `question_id`, `mode`, `ablations`, `index_version`,
`latency_ms`, `items` = `LayeredContext.ranked()` cut at `k`. Each item:
`rank`, `record_id`, `ehr_id`, `composition_uid`, `entry_path`, `tiers`,
`band`, `score` (a ranking signal; for the flat AQL arms a time),
`is_entry`, `tier2`. `RunFile.without_tier2()` gives the view for a reader
without the Tier 2 scope.

## Pilot runs
A pilot is a run on a synthetic cohort with automatic metrics only. Its
report is headed with `report_title("pilot")` ("PILOT run: ... Not the
evaluation."). `report_kind` refuses to present pilot rows as final, to mix
pilot and final rows, to attach ratings to a pilot, and to make a final
report without clinician ratings.

## Ratings CSV
Columns, in this order:
`rater_id,rater_role,question_id,item_id,blinded_label,status,relevance`.
`rater_id` is a code (`R1`, `R2`, ...), never a name; `rater_role` is
`physician`, `nurse`, `pharmacist` or `other_clinician`. `blinded_label` is
one capital letter; which arm it stands for is in the blinding key only.
`status` is `rated` or `not_rated`; `relevance` is 0 (not relevant) to 3
(essential) when rated and empty when not. An empty cell is never a rating.

## results.csv
Columns, in this order: `run_kind, cohort_kind, cohort_size,
question_count, split, mode, ablation, commit, protocol_version,
protocol_sha256, question_set_sha256, rules_version, embedding_model_id,
index_as_of, tier2_included, k, recall_at_k, precision_at_k, ndcg_at_k, mrr,
latency_ms_p50, latency_ms_p95, bootstrap_seed`, then `_ci_low` and
`_ci_high` for each of the four metrics. Empty cells are absent values;
booleans are `true`/`false`. One row per run kind, question set, mode,
ablation and k.
