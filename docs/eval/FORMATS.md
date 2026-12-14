# Evaluation file formats

The models are in `ehr_strata.contracts.eval` (a submodule import:
`from ehr_strata.contracts import eval`); the decisions are in ADR-0023.
JSON Schemas come from `Model.model_json_schema()`. Every JSON file has
`format_version` `"1"`.

| File | Model | Written by |
|---|---|---|
| `questions/<split>.json` | `QuestionSet` | question generator (#47) |
| `ground_truth/<split>.json` | `GroundTruth` | question generator (#47) |
| `runs/<run_kind>/<arm>__<ablation>.json` | `RunFile` | harness (#49) |
| `results.csv` | `ResultRow` per row | harness (#49) |
| `ratings.csv` | `RatingRow` per row | clinician raters (#46, #51) |
| `blinding_key.json` | `BlindingKey` | harness, kept from the raters |

## Pilot and final runs
A **pilot** runs on the **development** split only: synthetic cohort,
automatic metrics, no clinician ratings. Preliminary results are seen before
the protocol is signed off, so they must not expose a single evaluation
question. A **final** run is on the **evaluation** split only. Both rules are
enforced in `RunFile` and `ResultRow`. A pilot report is headed with
`report_title("pilot")` ("PILOT run on development questions: ... Not the
evaluation."). `report_kind(rows, claim=..., question_sets=..., ratings=...)`
requires the claim, refuses to present one kind as the other, refuses rows
that differ in run kind, commit, protocol version or SHA-256, cohort kind or
size, Tier 2 inclusion, question set, ground truth, rules version or index
`as_of`, checks the rows against
their question set (split, question count, cohort), refuses ratings on a
pilot, and for a final report needs a rated item and refuses a rating of a
question outside the evaluation question set.

## Question set
`split` (`development` | `evaluation`), `cohort` (`kind` `synthetic`,
`recipe`, `seed`, `size`), `questions`, `content_sha256`. The hash is the
SHA-256 of `{"split", "cohort", "questions"}` as JSON with sorted keys, no
spaces and UTF-8. Question text is stored in Unicode NFC and `as_of` in UTC
before hashing, so neither changes the hash; the **order of the questions is
significant**. A set whose hash does not match is refused. Each question:
`question_id`, `question_type`, `patient_generator_id`, `text`, `as_of`,
`filters` (`StructuredFilter`s; numbers stay numbers) and `for_rating`
(evaluation split only). No patient is in both splits
(`check_disjoint_splits`).

## Ground truth
`cohort`, `question_set_sha256`, `judgements` and `content_sha256` (over the
other three). A judgement: `question_id`, `generator_id` (the
composition's), `entry_path`, `grade` 1 (partly relevant) to 3 (essential).
An entry with no judgement has grade 0. UIDs come only from the manifest:
`resolve_ground_truth(truth, questions, manifest)` checks the question set
hash, that the ground truth, question set and manifest name the same cohort,
and that each judged composition is in the EHR of the question's patient. The
ground truth is derived from the generator, never from a retrieval run, and
the harness reads it only for scoring.

## Run file
Header: `run_kind`, `arm` (`tiered`, `flat_vector`, `flat_aql`,
`flat_aql_order`), `ablation` (`none`, `no_links`, `no_time`, `no_tier2`;
the middle two in the tiered arm only), `protocol` (version, commit,
sha256), `commit` (40 hex, clean tree), `question_set_sha256`, `split`,
`cohort`, `k` (at most 300), `index_version`, `tier2_included`.
`tier2_included` records the caller's scope (whether the run was made with
the Tier 2 scope), never the ablation. A `no_tier2` run holds no Tier 2
item and is scored on the same relevant set as the full system: a relevant
Tier 2 entry it does not return is a miss (ADR-0023, amendment for #49).
`check_run_against(run, questions)` checks hash, split, cohort and that
every question of the run is in the set.

Per question: `question_id`, `mode`, `ablations`, `index_version`,
`latency_ms`, `items` = `LayeredContext.ranked()` cut at `k`. Each item:
`rank`, `record_id` (64 hex, ADR-0021), `ehr_id`, `composition_uid`,
`entry_path` (starts with `/`), `tiers`, `band`, `score` (a ranking signal;
for the flat AQL arms a time), `is_entry`, `tier2`. `RunFile.without_tier2()`
gives the view for a reader without the Tier 2 scope: Tier 2 items are
dropped, ranks are closed up, `k` stays the same.

## Ratings CSV
Columns, in this order:
`rater_id,rater_role,question_id,item_id,blinded_label,status,relevance`.
`rater_id` is a code (`R1`, `R2`, ...), never a name; `rater_role` is
`physician`, `nurse`, `pharmacist` or `other_clinician`. `item_id` is the
item's `record_id`. `blinded_label` is one capital letter; which arm it
stands for is in the blinding key only. `status` is `rated` or `not_rated`;
`relevance` is 0 (not relevant) to 3 (essential) when rated and empty when
not. An empty cell is never a rating. Integers are plain decimal digits.

## results.csv
Columns, in this order: `run_kind, cohort_kind, cohort_size,
question_count, scored_question_count, split, mode, ablation, commit,
protocol_version, protocol_sha256, question_set_sha256, ground_truth_sha256,
relevance_source, rules_version, embedding_model_id, index_as_of,
tier2_included, k, recall_at_k, precision_at_k, ndcg_at_k, mrr,
latency_ms_p50, latency_ms_p95, bootstrap_seed, bootstrap_resamples`, then
`_ci_low` and `_ci_high` for each of the four metrics. Empty cells are
absent values; booleans are exactly `true`/`false`; integers are plain
decimal digits. `relevance_source` is `ground_truth` or `ratings` (final
runs only). One row per run kind, question set, mode, ablation, k, Tier 2
inclusion and relevance source.

## Metric definitions
- **Grades.** Ground truth: the judgement's grade, 0 for an entry with no
  judgement. Ratings: the mean of the rated relevance values over raters,
  rounded half up to an integer; an item no rater rated has grade 0.
- **Relevant** means grade ≥ 1.
- **Cut-off.** Every metric reads the first `k` items of the stored list. After
  `without_tier2`, `k` is unchanged and the list may be shorter; Tier 2
  entries are then also removed from the relevant set and the ideal ranking.
  Whether a judged entry is in Tier 2 is read from the index's tier
  assignment (the stored record's tiers at the run's `index_version`), also
  for entries the run never retrieved; the generator manifest records no
  tiers.
- **Recall@k** = relevant items in the top k / relevant items of the question.
- **Precision@k** = relevant items in the top k / k (k, not the list length).
- **nDCG@k.** Gain `2^grade − 1`, discount `1 / log2(rank + 1)`. DCG@k sums
  over the top k. The ideal DCG@k is the DCG of all judged entries of the
  question in descending grade order, cut at k. nDCG@k = DCG@k / ideal DCG@k.
- **MRR** = mean over questions of 1 / rank of the first relevant item in the
  top k, 0 if there is none.
- **Questions with no relevant item** are left out of all four means and are
  not scored; `scored_question_count` gives how many were scored. They
  are still run, timed and stored.
- **Latency percentiles** over every question's `latency_ms`, by linear
  interpolation between order statistics (Hyndman and Fan type 7, the
  default of NumPy's `percentile`).
- **Bootstrap.** Percentile bootstrap with the question as the unit,
  `bootstrap_resamples` resamples (10,000 unless the protocol says
  otherwise), seeded by `bootstrap_seed`; the interval is two-sided 95 %
  (the 2.5th and 97.5th percentiles, type 7).
