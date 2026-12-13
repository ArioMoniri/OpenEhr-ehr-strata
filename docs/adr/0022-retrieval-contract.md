# ADR-0022: Retrieval contract: scope as an argument, three tier statuses, provenance and paths in every result, one rule for every mode

## Problem
SPEC section 7 gives `TimeWeighting`, `RetrievalRequest`, `ContextItem`,
`LayeredContext` and `Retriever.retrieve(req, scope)`, and names `Scope` and
`IndexVersion` without defining them. Issues #33 to #40 implement the three
modes against it, #41 to #44 expose it over REST and MCP, and #45 to #49
evaluate the modes against each other, so the contract had to settle, before
any of them: what a scope is, how a result says what happened to a tier, how
an item reached through an edge shows the way it came, what the merged
contracts (ADR-0013 bands, ADR-0017 `TierQuery`, ADR-0020 edges) mean for a
request, and how the two flat baselines and the tiered mode stay comparable.

## Decision

### The models are the spec's, with additions this record names
`ehr_strata.contracts.retrieval` defines the five models and the Protocol of
the spec and imports `StructuredFilter`, `QuantityPredicate`, `Edge`,
`EdgeType`, `Provenance`, `Coded`, `Quantity`, `Tier` and `Band` from the
other contracts; a contract test asserts that they are the same objects. All
models are frozen and refuse unknown fields. Changes against the spec text:

- `Scope(tiers, ehr_ids)` and `IndexVersion(rules_version, as_of,
  embedding_model_id, ingestion_watermark)` are defined (below).
- `ContextItem` gains `band` (below).
- `LayeredContext` gains `searched_tiers` and `not_requested_tiers` beside
  `withheld_tiers` (below), and `mode` is the `RetrievalMode` literal instead
  of `str`.
- `Retriever` gains a `mode` attribute (below).
- `EhrAccessError` (a `PermissionError`), `TierPlan` and `plan_tiers` are
  added.

Nothing in the spec is removed or renamed.

### The scope is an argument, set by the service
`Scope(tiers: frozenset[Tier], ehr_ids: frozenset[UUID])` is what a bearer
token maps to (SPEC section 7, REST). It stays a separate argument of
`retrieve`, as in the spec, and is not a field of `RetrievalRequest`: the
request is the body a client sends, and a field there would let a client
claim Tier 2. The request refuses a `scope` field like any unknown field.

Issue #41 lists "the scope model (tiers and EHR IDs)" among its own
deliverables; it is defined here because the `Retriever` signature cannot be
written without it. #41 imports it.

A request for an EHR outside `scope.ehr_ids` raises `EhrAccessError`, which
the API turns into 403 (#42). An item reached through an edge may belong to
another EHR (a relative, ADR-0012), but only to one in `scope.ehr_ids`;
entry items always belong to the requested EHR.

### Three tier statuses, decided by one function
Every tier is named in exactly one of `searched_tiers`, `withheld_tiers` and
`not_requested_tiers`, each ascending; the model refuses a result that names
a tier twice or not at all. So "not allowed", "not asked for" and "searched,
nothing found" (searched, empty list) are three different results.

`plan_tiers(req, scope)` is the rule, and every mode uses it:

1. a tier not in `scope.tiers` is **withheld**, whatever the request says;
2. otherwise a tier above `req.max_tier`, and Tier 2 under the `no_tier2`
   ablation, is **not requested**;
3. the rest are **searched**.

Withheld wins over not requested: without the scope, Tier 2 is withheld
whether or not the request asked for it, so its status depends on the token
only and says nothing about the data. `withheld_tiers` keeps the spec's
meaning ("tiers the caller's scope did not allow"), which is what #35 and
#42 test (`withheld_tiers == [2]`).

### A withheld tier reveals nothing: no counts
A withheld tier has no items, and the result carries no count, total or
"more available" flag for any tier. The conservative choice: a count of
withheld Tier 2 items would tell a reader without the scope that a family
history or variant exists. More than that, the result must be the same
whether or not Tier 2 holds anything when Tier 2 is withheld: no item,
score, order or edge may depend on it (a score normalised over all tiers
would leak). The model cannot see the data, so the conformance suite checks
this by comparing a retriever's result with that of the same retriever over
the data without Tier 2.

Within the result the model enforces what it can see: an item is listed
under one of its own tiers, only a searched tier holds items, no item names a
withheld tier, and an edge of a hereditary type has an end in Tier 2
(ADR-0020), so with Tier 2 withheld no hereditary edge can appear.

What remains visible, as ADR-0017 already records for the database: that
Tier 2 exists, and that this caller may not read it.

### Provenance and paths are part of every item
`ContextItem.provenance` is required and has no default; neither the item
nor a `LayeredContext` holding it can be built without it (invariant I2),
and every other field of the item is required too, so nothing is filled in
by a default. `Provenance` itself requires the composition UID and the
entry path.

How an item was reached is part of the result:

- `reached_by` holds the edges, each with its evidence, from other items of
  the same result to this one. Every edge ends at the item, no edge starts
  at it, and none appears twice (identity as in the store: everything but
  the weight).
- Every edge starts at an item of the result, and every reached item leads
  back, edge by edge, to an entry item (one with an empty `reached_by`). A
  loop of items that reach only each other is refused. So the chain from an
  entry item to a Tier 2 item is in the result, and #44 can explain it.
- An item appears once in the whole result, in the list of one of its tiers.

Frozen models can still be built without validation through
`model_construct`; no producer may do that, and the suite checks results
through the public fields.

### `ContextItem.tiers` and `band`
`tiers` is the set of tiers the record is in **within the caller's scope**:
never empty, never a withheld tier, Tier 2 only ever alone (ADR-0016). A
record in Tiers 0 and 1 says so even if Tier 1 was not requested; nothing is
hidden that the scope allows. `band` is the record's Tier 0 band, set if and
only if 0 is in `tiers`, because a `past` item reached through an edge is
otherwise indistinguishable from a current one and the spec's `Hit` already
carries the band.

### Bands, `include_past` and the question
The request has no `include_past` and no query-kind field. ADR-0013 says the
past band is reachable "through edges, structured filters and primacy
weighting" and is never an entry point for semantic search. The contract
turns that into one obligation every mode keeps: an entry item is of the
`past` band only if the request has a filter or a primacy weight above
zero. Issue #37's criterion "entry candidates come only from Tier 0, band
current" is stricter and satisfies it.

`question` is natural language. How a mode searches with it, semantically,
lexically or both and fused (ADR-0017 leaves fusion to the retriever, #37
chooses reciprocal rank fusion), is the mode's own decision and is recorded
with the mode. It is never parsed for comparisons: numbers are compared only
through `filters`, which are `StructuredFilter`s with a `QuantityPredicate`
(project rule 5, invariant I3); the request has no other text field.

### Filters select entry items
Every filter matches every **entry** item. Items reached through edges are
context for the entry items and are not filtered: a filter "troponin above
40 ng/L" selects the observation, and the problem it links to is still
shown. In the flat modes every item is an entry item, so every item matches.

### One ranking per result; scores are ranking signals
Within each tier the items are in ranking order: `score` descending, then
`record_id`. The model refuses another order. Scores are comparable between
the items of one result, across its three lists, and nowhere else.
`LayeredContext.ranked()` merges the three lists in that order; the
evaluation (#48, #49) reads every mode through it, so recall@k and nDCG@k
mean the same for a layered and a flat result.

A score is a ranking signal. It is not a probability, a relevance judgement,
a risk or a clinical weight, and no field of the contract states a
diagnosis, a recommendation, a risk or a cause (project rule 4); a contract
test keeps such names out of the models.

### The baselines share the contract and are not disadvantaged by it
The tiered mode (#37) and the two baselines, flat vector (#35) and flat AQL
(#36), implement the same Protocol, get the same request and scope, and are
checked by the same suite:

- `plan_tiers` gives the same tier statuses in every mode;
- a flat mode places each item in the list of its lowest searched tier and
  leaves `reached_by` empty;
- the bound is the same, `k_per_tier` per tier;
- `no_tier2` is an ablation of every mode. `no_links` and `no_time` switch
  off parts only the tiered mode has, and a flat request naming one is
  refused, rather than run unchanged under a label that suggests otherwise;
- `TimeWeighting` is read by the modes that weight time; the flat baselines
  have fixed orders of their own (#35: distance; #36: time descending) and
  record that with the mode.

The contract tests run the suite against a tiered and a flat fake.

### `IndexVersion`
`IndexVersion(rules_version, as_of, embedding_model_id,
ingestion_watermark)`: the rule file version and the instant the tier
memberships were computed for (ADR-0013), the embedding model and the commit
time of the last ingested composition (ADR-0008), as in `public.meta`.
`embedding_model_id` may be `None` only in a `flat_aql` result, which reads
no index; `ingestion_watermark` is `None` for `flat_aql` or before the first
ingestion.

`LayeredContext.as_of` is the reference instant of the time weighting: the
request's `as_of`, or `index_version.as_of` when it gives none. Memberships
are not recomputed at query time; a request's `as_of` moves the time
weighting only. Memberships at another instant are what `strata retier`
(#25) is for.

### The Protocol
`Retriever` is asynchronous, as in the spec: the index store it reads is
async (asyncpg, ADR-0017), and the REST service and the MCP server (#42,
#43) are async too. It has `mode: RetrievalMode` beside `retrieve`: each
retriever implements one mode, the service dispatches on `req.mode`, and a
retriever refuses a request of another mode with `ValueError`, so that no
result, in particular no evaluation row, carries the label of a mode that
did not produce it.

### Request bounds
`question` is non-blank. `k_per_tier` is an integer from 1 to
`K_PER_TIER_MAX` = 100: output is bounded (SPEC section 7, MCP), and 100 is
ten times the default and above every cut-off the evaluation reports.
`max_tier` and the members of a set of tiers must be integers: lax
validation would take `True` or `1.0` as Tier 1. `TimeWeighting` weights are
finite and not negative (both may be zero, issue #34), the half-life is
positive. Instants must carry a UTC offset.

### The conformance suite
`tests/support/retriever_suite.py` holds `RetrieverSuite`, subclassed with
one fixture, `case`: a `RetrieverCase` with the retriever, the same
retriever over the data without Tier 2, the `RetrievalCorpus` its data holds
(records, assignments, texts, edges, index version) and two requests. The
standard corpus and the two fakes are in `tests/support/fake_retriever.py`.
One `check_*` coroutine per obligation:

- the members and the mode;
- the example is not vacuous (items in every tier under the full scope);
- the result's EHR, mode, `as_of` and index version;
- tier statuses for all eight scopes, every `max_tier` and `no_tier2`,
  against an oracle written in the suite, not `plan_tiers`;
- every item is a stored record with a tier, with the record's provenance,
  codes, quantities, entry time and rule trace, its tiers within the scope,
  its band, an EHR in the scope and stored edges only;
- entry items match the filters and are `past` only with a filter or
  primacy;
- the bound `k_per_tier`;
- determinism over repeated calls;
- the result without the Tier 2 scope equals the result over the data
  without Tier 2;
- `EhrAccessError` for an EHR outside the scope, `ValueError` for another
  mode.

The contract tests show that each check catches a retriever built to break
it, from an item without provenance (which cannot be built at all) to Tier 2
items in a result without the scope, a withheld tier reported as not
requested, random tie-breaking and scores that count Tier 2 records.

What the suite cannot check, and the mode issues test themselves:

- that a retriever reads nothing from a withheld tier, beyond the
  comparison on the example (the index store refuses it in any case,
  ADR-0017);
- that `flat_aql` places items by the same tier assignment as the index:
  it reads EHRbase, not the index, so it must run the flattener and `assign`
  with the rule file and `as_of` it reports (#36);
- that scores mean what the mode documents;
- that the band rule holds for requests other than the example.

## Alternatives
- **The scope as a field of the request.** Rejected above: the request is
  client input.
- **One `withheld_tiers` list for both "not allowed" and "not asked".** The
  spec's field alone cannot tell them apart, nor tell either from "nothing
  found", which issue #32 requires.
- **A status map `{tier: status}`.** Equivalent; three tuples keep the
  spec's `withheld_tiers` as it is and serialise as `[2]`, which #42's
  criterion names.
- **Counts per tier, or counts for withheld tiers.** Rejected for Tier 2;
  for searched tiers a count adds nothing the list does not show.
- **Filters on every item.** Would cut off the linked context that is the
  point of the tiered mode, and filter-free context items would then be
  impossible to distinguish from filter matches.
- **`include_past` on the request.** The rule of ADR-0013 can be stated
  without a switch, and a switch would invite semantic entry at the past
  band, which ADR-0013 forbids.
- **Items listed in every tier they are in.** Would count one record several
  times in the evaluation and in the bounded output.
- **A synchronous Protocol.** The store and both servers are async.
- **Allowing every ablation in every mode, as no-ops.** A row "flat vector,
  no_links" would be identical to "flat vector" under another name.

## Consequences
- #33 to #37 implement `Retriever` and subclass `RetrieverSuite` in their
  tests; the index modes can load the standard corpus into a store, #36
  loads equivalent compositions and gives the corpus its flattener reads.
- #36 tiers its results with the flattener and `assign`, so that the Tier 2
  scope holds without the index; its `IndexVersion` names the rule file
  version and `as_of`, with no model and no watermark.
- #37 enters at Tier 0, current band, which satisfies the band rule; its
  fusion and scores are its own ADR.
- #41 imports `Scope` and generates the schemas from these models.
- #42 and #43 map `EhrAccessError` to 403, and set the scope from the
  token, never from the body.
- #44 explains an item from its provenance and its `reached_by` chain.
- #48 and #49 read results through `LayeredContext.ranked()`.

## Status
Proposed.
