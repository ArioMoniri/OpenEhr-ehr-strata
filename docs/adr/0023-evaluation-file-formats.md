# ADR-0023: Evaluation file formats: split and content hash on question sets, ground truth by generator ID, run files with provenance and protocol, pilot versus final, "not rated" as a status

## Problem
Issue #45 asks for the formats of the question file, the ground-truth file,
the ratings CSV and `results.csv` before the protocol (#46), the question
generator (#47), the metrics (#48), the harness (#49), the CI smoke run
(#50) and the report generator (#51) are built. The formats have to keep
provenance (project rule 2), make tuning on evaluation questions visible,
keep a pilot run from passing for the evaluation, never let a missing
rating read as a value, and keep Tier 2 removable for a reader without the
Tier 2 scope (project rule 6). Issue #108 adds a fourth arm, the flat AQL
mode's pure AQL order with no question filtering.

## Decision
The models are pydantic v2 (frozen, `extra="forbid"`, so their JSON Schema
has `additionalProperties: false`) in `ehr_strata.contracts.eval`; the
layout of each file is in `docs/eval/FORMATS.md`.

- **Question sets** (`QuestionSet`, JSON) carry `split`
  (`development` | `evaluation`), the `cohort` (synthetic only: recipe,
  seed, size) and `content_sha256`, the SHA-256 of the canonical JSON of the
  split, cohort and every question in order. Text is stored in NFC and
  `as_of` in UTC before hashing; question order is significant. A set whose
  hash does not match is refused. Questions name the patient by generator ID.
  `for_rating` (the 30-question rating subset) is allowed in the evaluation
  split only. `check_disjoint_splits` refuses a patient in both splits.
- **Ground truth** (`GroundTruth`, JSON) names entries by composition
  generator ID and entry path with a grade 1 to 3 (absent means 0), never by
  UID. It carries the cohort, the question set's hash and its own
  `content_sha256`, which every results row repeats as `ground_truth_sha256`.
  `resolve_ground_truth` turns it into (composition UID, entry path) through
  the loader's manifest (#13), the only source of UIDs, and refuses an unknown
  generator ID, another question set, another cohort, or an entry outside the
  EHR of the question's patient.
- **Run files** (`RunFile`, JSON, one per arm and ablation) state
  `run_kind`, `arm`, `ablation`, the protocol (`ProtocolRef`: version,
  commit, SHA-256 of the file), the clean 40-hex commit, the question set
  hash and split, the cohort, the total k (at most 300) and the
  `IndexVersion`. Each question stores `ranked()` cut at k (ADR-0022), each
  item with rank, record ID (64 hex, ADR-0021), EHR ID, composition UID,
  entry path, tiers, band, score, `is_entry` and a `tier2` mark. Each
  question's mode, ablations and index version must be the run's.
  `check_run_against` checks a run against its question set. `without_tier2()`
  drops Tier 2 items, closes up the ranks, keeps k and sets `tier2_included`
  false.
- **Arms**: `tiered`, `flat_vector`, `flat_aql`, `flat_aql_order`
  (`ARM_MODE` maps the last to the `flat_aql` retrieval mode). Ablations are
  one per run: `none`, `no_links`, `no_time` (tiered arm only, as in
  ADR-0022) and `no_tier2` (every arm; a `no_tier2` run holds no Tier 2 item;
  `tier2_included` records the scope, see the amendment for issue #49).
- **Pilot versus final**: a pilot is on the development split and a final
  run on the evaluation split, in run files and results rows alike.
  Preliminary results are seen before the protocol is signed off, so they
  must not expose a single evaluation question. `report_kind` takes a
  required `claim` and the question sets, and refuses: an empty or mixed set
  of rows (run kind, commit, protocol version and SHA-256, cohort kind and
  size, Tier 2 inclusion, question set, ground truth, rules version, index
  `as_of`), rows that do not
  match their question set, a claim other than the rows' kind, a pilot with
  ratings, a final report without a rated item, and ratings of questions
  outside the evaluation question set. `report_title("pilot")` starts with
  "PILOT" and says the run was on development questions.
- **Ratings CSV**: `rater_id` (a code `R1`..), `rater_role` (physician,
  nurse, pharmacist, other_clinician), `question_id`, `item_id` (record ID),
  `blinded_label` (one capital letter, so never an arm name), `status`
  (`rated` | `not_rated`) and `relevance` 0 to 3, empty if and only if not
  rated. The key from label to arm is a separate `BlindingKey` file.
- **`results.csv`**: one row per run kind, question set, arm, ablation, k,
  Tier 2 inclusion and relevance source (`ground_truth` | `ratings`, the
  latter in final runs only), with cohort size, question count, scored
  question count, commit, protocol, question set and ground truth hashes,
  rules version, embedding model (empty for the flat AQL arms only), index
  `as_of`, recall@k, precision@k, nDCG@k, MRR, latency p50 and p95, and
  optional bootstrap intervals with their seed and number of resamples.
  Readers check the header exactly and parse integers and booleans strictly.

### Metric definitions
Standard definitions, stated in full in `docs/eval/FORMATS.md`: relevant
means grade ≥ 1, and an entry absent from the ground truth has grade 0
(ratings: mean over raters, rounded half up); recall@k over the question's
relevant items; precision@k over k; nDCG@k with gain `2^grade − 1`,
discount `1/log2(rank + 1)` and the ideal DCG from all judged entries in
descending grade, cut at k; MRR with 0 when no relevant item is in the top
k. After `without_tier2` k is unchanged and Tier 2 entries leave the
relevant set. Questions with no relevant item are excluded from the means
and counted in `scored_question_count`. Latency percentiles use linear
interpolation (Hyndman and Fan type 7). Bootstrap intervals are percentile
intervals over questions, 10,000 resamples unless the protocol says
otherwise, seeded, two-sided 95 %.

## Consequences
- #46 fixes the protocol version and file; its hash and commit are in every
  run, so the report generator (#51) can check that the protocol commit
  predates the results.
- The retrieval contract has no switch for the pure AQL order yet (#108);
  the ADR-0022 amendment for it must produce `flat_aql` results that the
  `flat_aql_order` arm can store, or this contract changes by ADR.
- The manifest's own format is #13's; only `ManifestEntry` (EHR ID,
  composition UID) is fixed here.
- Format changes bump `format_version` and need an ADR.

## Amendment (issue #49, 2026-12-14): `no_tier2` is scored like the full system

**Problem.** Under the decision above, a `no_tier2` run had
`tier2_included` false. Its row could not be reported with the other rows of
the same run, because `report_kind` refuses rows that differ in Tier 2
inclusion. It was also scored with the Tier 2 entries removed from the
relevant set. So the ablation was measured on a smaller set than the full
system and was not comparable with it: missing Tier 2 made it look better,
not worse.

**Decision (orchestrator, approving this §7 change).**
- `tier2_included` records the caller's scope only: whether the run was
  made with the Tier 2 scope. The ablation does not change it. Every
  combination of one run shares it, and the ablation is in the `ablation`
  column.
- A `no_tier2` run is scored on the same relevant set as the full system.
  A relevant Tier 2 entry it does not return counts as a miss.
- `RunFile` refuses a `no_tier2` run that holds a Tier 2 item. It no
  longer refuses `tier2_included` true under `no_tier2`, and neither does
  `ResultRow`.
- `tier2_included` false still means the run was made, or viewed through
  `without_tier2`, for a reader without the Tier 2 scope. Such a run is
  scored with Tier 2 entries removed from the relevant set and the ideal
  ranking, as before.

The contract test that `ResultRow(ablation="no_tier2", tier2_included=True)`
is refused is replaced by its opposite. This is a deliberate change of the
specification, recorded here; it does not weaken the test.

## Amendment (issue #143, 2026-12-15): a pilot protocol is merged before its run

**Problem.** The pilot-3 test required the commit adding
`docs/eval/PILOT_PROTOCOL_3.md` to be a strict ancestor of the commit adding
`docs/eval/PILOT_RESULTS_3.md`. Pull requests are squash-merged, and #139
carried both, so on `main` both files arrive in one commit (d8d9e9e) and the
test failed. The order was real but lived only in the commits of #139:
protocol f9840d2, then results 8cab12e.

**Decision (coordinator).**
1. From pilot-4 on, a pilot protocol is merged to `main` in its own pull
   request before the run pull request is opened. On `main` the commit that
   adds a protocol is then a strict ancestor of the commit that adds its
   results, and `tests/unit/eval/test_pilot3_protocol.py` checks exactly that
   for every `PILOT_RESULTS*.md`. Pilot-2 (#131 before #132) already meets it.
2. Pilot-3 alone records its evidence in `docs/eval/PILOT_PROVENANCE_3.json`:
   the source pull request (#139), the protocol commit and the run commit.
   The test fetches `refs/pull/139/head` from `origin` (a read-only fetch of
   a public ref; no token needed) and checks that the protocol blob at the
   recorded commit equals the protocol on `main`, that the protocol commit
   is a strict ancestor of the run commit, that the run commit added the
   results and is in the pull request, and that the squash commit on `main`
   names #139. If the ref cannot be fetched the test fails; it does not
   pass. No other pilot may use a manifest.
3. The unit-test job keeps `fetch-depth: 0`.

The previous test is replaced by these; the guarantee is the same or
stronger and stays verifiable from the public repository.
