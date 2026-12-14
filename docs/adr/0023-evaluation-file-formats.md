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
  (`development` | `evaluation`) and `content_sha256`, the SHA-256 of the
  canonical JSON of the split and every question. A set whose hash does not
  match is refused, so an edited or relabelled set cannot keep the hash a
  run names. Questions name the patient by generator ID. `for_rating` (the
  30-question rating subset) is allowed in the evaluation split only.
  `check_disjoint_splits` refuses a patient in both splits.
- **Ground truth** (`GroundTruth`, JSON) names entries by composition
  generator ID and entry path with a grade 1 to 3, never by UID, and names
  the question set's hash. `resolve_ground_truth` turns it into
  (composition UID, entry path) through the loader's manifest (#13), the only
  source of UIDs; an unknown generator ID or another question set is refused.
- **Run files** (`RunFile`, JSON, one per arm and ablation) state
  `run_kind`, `arm`, `ablation`, the protocol (`ProtocolRef`: version,
  commit, SHA-256 of the file), the clean 40-hex commit, the question set
  hash and split, the cohort (recipe, seed, size; `kind` can only be
  `synthetic`), the total k and the `IndexVersion`. Each question stores
  `ranked()` cut at k (ADR-0022), each item with rank, record ID, EHR ID,
  composition UID, entry path, tiers, band, score, `is_entry` and a `tier2`
  mark. Each question's mode, ablations and index version must be the run's.
  `without_tier2()` drops Tier 2 items, closes up the ranks and sets
  `tier2_included` false.
- **Arms**: `tiered`, `flat_vector`, `flat_aql`, `flat_aql_order`
  (`ARM_MODE` maps the last to the `flat_aql` retrieval mode). Ablations are
  one per run: `none`, `no_links`, `no_time` (tiered arm only, as in
  ADR-0022) and `no_tier2` (every arm; then `tier2_included` is false).
- **Pilot versus final**: `run_kind` is in every run file and results row. A
  final run or row must be on the evaluation split. `report_kind` refuses an
  empty or mixed set of rows, a pilot claimed as final, a pilot with ratings
  and a final report without at least one rated item; `report_title("pilot")`
  starts with "PILOT".
- **Ratings CSV**: `rater_id` (a code `R1`..), `rater_role` (physician,
  nurse, pharmacist, other_clinician), `question_id`, `item_id` (record ID),
  `blinded_label` (one capital letter, so never an arm name), `status`
  (`rated` | `not_rated`) and `relevance` 0 to 3, empty if and only if not
  rated. The key from label to arm is a separate `BlindingKey` file.
- **`results.csv`**: one row per run kind, question set, arm, ablation and
  k, with cohort size, question count, commit, protocol, question set hash,
  rules version, embedding model (empty for the flat AQL arms only), index
  `as_of`, `tier2_included`, recall@k, precision@k, nDCG@k, MRR, latency p50
  and p95, and optional bootstrap intervals with their seed. Readers check
  the header exactly.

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
