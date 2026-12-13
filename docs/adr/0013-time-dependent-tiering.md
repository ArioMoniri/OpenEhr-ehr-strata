# ADR-0013: Time-dependent tiering

## Problem
Tier 0 is defined by recency, so membership depends on when you ask. Two
consequences follow that the first draft of the rules did not address:

1. The tier assigner cannot be a function of the record alone.
2. An old event entry (a lab result from five years ago) is not recent, not
   persistent and not hereditary, so it would belong to no tier, although
   time weighting that favours the earliest events needs it.

## Decision
- `assign(record, rules, as_of, overrides)` is pure; `as_of` is an input.
- Membership is materialised in the index together with the `as_of` it was
  computed for. A `strata retier --as-of` job recomputes membership without
  re-reading the CDR. The index is therefore a function of
  (CDR state, rules version, overrides, as_of, embedding model), and the
  rebuild property test fixes all five.
- Tier 0 has two bands. `current` records are the entry points and are in the
  Tier 0 HNSW index (a partial index). `past` records stay in Tier 0, are
  reachable through edges, structured filters and primacy weighting, and are
  never entry points for semantic search.
- Synthetic cohorts carry a fixed reference instant so golden files are stable.

## Alternatives
- Compute recency at query time over all event entries. Rejected: Tier 0
  would no longer be small, which is the point of entering there.
- Leave old events unassigned. Rejected: they would be reported as errors and
  be unreachable.

## Status
Accepted by the fellow on 2026-12-13. Still to be shown to the supervisor: whether "past episodic" is a band of Tier 0 or a
fourth tier is a modelling question for the supervisor.
