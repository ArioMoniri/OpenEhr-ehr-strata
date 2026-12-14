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
  embedding_model_id, fts_config, ingestion_watermark)` are defined (below).
- `ContextItem` gains `band` (below).
- `LayeredContext` gains `searched_tiers` and `not_requested_tiers` beside
  `withheld_tiers` (below), echoes the applied `ablations`, and `mode` is the
  `RetrievalMode` literal instead of `str`.
- `Retriever` gains a `mode` attribute (below).
- `EhrAccessError` (a `PermissionError`), `IndexNotReadyError` (a
  `RuntimeError`), `TierPlan` and `plan_tiers` are added.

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
entry items always belong to the requested EHR. An edge whose other end is
in an EHR outside the scope is never followed and never shown: the result
over all the data must equal the result over the data of the scope's EHRs
alone, so no score, order or count may depend on another EHR either. The
suite checks this for every scope that holds the requested EHR and leaves
at least one EHR out, of one EHR or of several; its corpus has three EHRs
for that.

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
would leak), nor may the budget of `k_per_tier` for Tiers 0 and 1 be spent
on Tier 2 records. The model cannot see the data, so the conformance suite
checks this by comparing a retriever's result with that of the same
retriever over the data without Tier 2, for every scope without Tier 2,
with every EHR and with the requested EHR alone (then over that EHR's data
without Tier 2), every `max_tier`, with and without `no_tier2`, several
`k_per_tier`, and both requests as they are and with primacy, a reference
instant, another half-life, no recency and, for the tiered mode, `no_links`
or `no_time`; its corpus holds a Tier 1 record reachable only through a
Tier 2 record, which must not appear. `index_version` is excepted from the comparison: it is
global metadata of the index (the rule file, the model, the watermark), the
same for every caller, and says nothing about one patient's Tier 2.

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

Pydantic models can still be built without validation through
`model_construct`, and `model_copy(update=...)` changes fields without
validating them. Both models set `revalidate_instances="always"`, so an
item changed that way is validated again when a `LayeredContext` is built
from it; a `LayeredContext` itself changed that way is not. No producer may
use either, and the suite validates every result it receives again,
`LayeredContext.model_validate(result.model_dump())`, and requires the
same result back.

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
current" is stricter and satisfies it. #34 owns the primacy formula; the
contract fixes only that a primacy weight above zero allows a past entry.

`flat_aql` is exempt. ADR-0013 forbids past records as entry points of
semantic search; the AQL baseline does no semantic search, it reads the
patient's compositions in time order, and a past record is a legitimate
answer of that query. Holding it to the rule would remove from the baseline
exactly what it is there to show. The flat vector mode is semantic search
and keeps the rule. So that the exemption does not bias the comparison, the
evaluation (#46) reports the questions whose relevant set holds a record of
the past band separately from the rest.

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
shown. Linked context items are exempt from filters. In the flat modes
every item is an entry item, so every item matches; a flat mode never
follows an edge.

### One ranking per result; scores are ranking signals
Within each tier the items are in ranking order: `score` descending, then
`record_id`. The model refuses another order. Scores are comparable between
the items of one result, across its three lists, and nowhere else.
`LayeredContext.ranked()` merges the three lists in that order; the
evaluation (#48, #49) reads every mode through it, so recall@k and nDCG@k
mean the same for a layered and a flat result. For that, #37 must make the
scores of entry items and of items reached through edges comparable with
each other; how is its own decision. Per-tier metrics count an item in
every tier of `item.tiers`, not only in the list that holds it.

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
- the bound is the same: every mode returns at most `k_per_tier` items in
  each tier's list. Issue #35's "top k" means this per-tier bound, not a
  total. The evaluation compares modes by cutting `ranked()` at the same
  total k for every mode, so a mode that fills three lists has no advantage
  over one that fills fewer;
- `no_tier2` is an ablation of every mode. `no_links` and `no_time` switch
  off parts only the tiered mode has, and a flat request naming one is
  refused, rather than run unchanged under a label that suggests otherwise;
- `TimeWeighting` is read by the modes that weight time; the flat baselines
  have fixed orders of their own (#35: distance; #36: time descending) and
  record that with the mode.

The contract tests run the suite against a tiered, a flat vector and a
flat AQL fake.

### `IndexVersion`
`IndexVersion(rules_version, as_of, embedding_model_id, fts_config,
ingestion_watermark)`: the rule file version and the instant the tier
memberships were computed for (ADR-0013), the embedding model, the text
search configuration and the commit time of the last ingested composition
(ADR-0008), as `IndexMeta` carries them (ADR-0017). Every field is
required. A mode that reads the index names all five; `flat_aql`, which
reads no index, names the rule file version and `as_of` and sets the other
three to `None`, and the model refuses any other combination.

An index that has never been ingested has no version: a retriever over it
raises `IndexNotReadyError` instead of answering, and the API turns that
into 503 (#42). `flat_aql` does not read the index and never raises it.

`flat_aql` assigns tiers itself (#36). It assigns them at the request's
`as_of` if given, otherwise at an instant configured on the retriever, which
the evaluation harness sets equal to the index's `as_of`, so that both
baselines and the tiered mode tier the same records the same way. It never
reads the clock: a result must not depend on when it was asked.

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
one fixture, `case`: a `RetrieverCase` with `build`, a coroutine that makes
the retriever under test over a given `RetrievalCorpus` (records,
assignments, texts, edges, index version), the corpus, and two requests.
The suite builds the retriever over the corpus and over parts of it: without
Tier 2, with some EHRs only, and as an index never ingested. The standard
corpus, of fifteen records in three EHRs, and the three fakes (tiered, flat
vector, flat AQL) are in `tests/support/fake_retriever.py`. One `check_*`
coroutine per obligation:

- the members and the mode;
- the example is not vacuous (items in every tier under the full scope);
- the result's EHR, mode, ablations, `as_of` and index version;
- tier statuses for all eight scopes, every `max_tier` and `no_tier2`,
  against an oracle written in the suite, not `plan_tiers`;
- every item is a stored record with a tier, with the record's text,
  provenance, codes, quantities, entry time and rule trace, its tiers within
  the scope, its band, an EHR in the scope and stored edges only;
- entry items match the filters and are `past` only with a filter or
  primacy (`flat_aql` exempt); a flat mode has entry items only;
- the bound `k_per_tier`;
- determinism over repeated calls;
- the result without the Tier 2 scope equals the result over the data
  without Tier 2, over the grid above, `index_version` aside;
- the result equals the result over the data of the scope's EHRs alone,
  for every scope that holds the requested EHR and leaves another out, with
  and without Tier 2, every `k_per_tier` and every request variant;
- `EhrAccessError` for an EHR outside the scope, `ValueError` for another
  mode, `IndexNotReadyError` over an index never ingested, under several
  scopes.

Every result is validated again before any check reads it.

The contract tests show that each check catches a retriever built to break
it, each pinned to the reason it fails: from an item without provenance
(which cannot be built at all) or stranded by `model_copy`, to Tier 2 items
in a result without the scope, a withheld tier reported as not requested,
random tie-breaking, scores that count Tier 2 records or other EHRs, Tier 2
records that take the budget of Tier 1, leaks only under a Tier 0 scope, a
low `max_tier`, `no_links`, primacy, a reference instant, another
half-life, no recency or a scope of the requested EHR alone, edges followed
into an EHR outside a scope of several, an unready index refused under one
scope only, and changed text, codes, quantities, times, rules, bands and
echoes. A test requires a broken retriever for every
check.

What the suite cannot check, and the mode issues test themselves:

- that a retriever reads nothing from a withheld tier, beyond the
  comparison on the example (the index store refuses it in any case,
  ADR-0017);
- that `flat_aql` places items by the same tier assignment as the index:
  it reads EHRbase, not the index, so it must run the flattener and `assign`
  with the rule file and `as_of` it reports (#36);
- that a retriever never reads the clock, beyond repeated calls agreeing;
- that `model_copy` or `model_construct` was not used on the result itself,
  beyond validating it again;
- that scores mean what the mode documents;
- that the band rule holds for requests other than the example.

### Time weighting (amendment, issue #34)
`ehr_strata.retrieval.scoring` holds the time weighting as pure functions
of their arguments: no clock, no I/O, no randomness. The reference instant
`as_of` is an argument (the result's `as_of`, above), and it and every entry
time must carry a UTC offset (`ensure_aware`, `ValueError` otherwise). The
weights are a `TimeWeighting`; the functions validate it again with the
contract itself (`TimeWeighting.model_validate`), so one built with
`model_construct` around the contract is refused with the contract's own
`ValidationError`, and no other rule is added; each public call validates
it once. Every instant is read as an instant, not as a wall clock: Python
subtracts and compares two datetimes that share one tzinfo object by their
wall clocks, ignoring offset and fold (in `Europe/London` on 27 October
2024, 01:15 with `fold=1` is half an hour after 01:45 with `fold=0`, not
before it). So `as_of`, every entry time and the anchor are first turned
into whole microseconds since the UTC epoch (`t - 1970-01-01T00:00Z`, which
uses `utcoffset()`, fold included, and unlike `astimezone(UTC)` cannot
overflow at the ends of the datetime range); comparisons are on those
integers, and ages and distances are their differences in days, a float.
The same instant written in any offset or zone weighs the same. With `h`
the half-life, `wr` the recency and `wp` the primacy weight:

1. **Entries after `as_of` are clamped:** `t' = min(t, as_of)`. They are
   weighted as if at `as_of`, the newest possible. A request may set `as_of`
   before the index's own (memberships are not recomputed, ADR-0013), so
   such entries occur in an ordinary candidate set. Refusing would fail a
   whole retrieval for one record; a neutral weight would rank an entry
   one day after `as_of` below one a day before it, and break monotonicity
   in entry time. Clamping keeps every weight in `[0, 1]` and the ranking
   monotone; such entries tie with an entry at `as_of`.
2. **Recency** `r = 2 ** (-(as_of - t') / h)`: exponential decay, 1 at
   `as_of`, one half one half-life before it. An age of many half-lives
   gives 0.0, and a half-life so small that the quotient is infinite gives
   0.0, not an error.
3. **Primacy** `p = 2 ** (-(t' - t0) / h)`, where `t0` is the earliest
   clamped time among the dated entries of the **candidate set**: 1 for the
   earliest entry, one half one half-life after it. Primacy is relative to
   the set, because "the earliest entry" is a property of a set; any
   absolute form (such as `1 - r`) saturates, so that two old entries tie
   at 1 and the earliest no longer scores highest. The set is an explicit
   argument (`time_factors(entry_times, as_of, weighting)`), the function is
   pure over it, and its result does not depend on the order of the set.
   A weight therefore depends only on the entry times the caller passes:
   a retriever passes the candidates the caller's scope allows and nothing
   else, so that no weight depends on a withheld tier or another EHR
   (project rule 6, the comparisons of the conformance suite). The anchor
   is the minimum, not a span: adding an entry dated no earlier than `t0`,
   or an undated one, changes no other entry's weight; only an entry
   earlier than every other moves the anchor, and then it multiplies every
   other primacy by one constant, `2 ** (-(t0_old - t0_new) / h)`: with
   primacy only the order is kept, but with both weights above zero the
   order can change, since recency is not scaled with it. A min-max
   normalisation was rejected because any later record would change every
   weight. Primacy uses the request's `half_life_days`, the same half-life
   as recency; the contract describes that field as the half-life of the
   recency decay only, and its wording is tracked separately.

   **What the candidate set is.** A retriever passes one set per searched
   tier: the tier's candidates within the caller's scope, after the
   filters, before the `k_per_tier` cut-off and so independent of `k`;
   never the candidates of several tiers at once, unless `index.merge_tier2`
   merges Tier 2 into a shared index (project rule 6). A Tier 2 entry, or
   one of a withheld tier or of another EHR, must not move the primacy
   anchor of Tiers 0 and 1: the result without the Tier 2 scope must not
   depend on Tier 2 (above). A set taken after the cut-off would make every
   score depend on `k`, and a set of all tiers would make the scores of
   one tier depend on the others. The functions cannot see where a set came
   from; this is an obligation on the caller, which #37 meets.
4. **Undated entries** get `r = p = NEUTRAL_WEIGHT = 0.5`: what a dated
   entry has one half-life from the anchor, the middle of the range of
   either weight. So an undated entry ranks with dated entries about one
   half-life before `as_of` (recency) or after the earliest entry
   (primacy): below fresher or earlier ones and above older or later ones,
   neither on top by accident nor buried. The value does not depend on the
   set. Undated entries do not count towards `t0`.

   **Known behaviour that needs a clinical opinion.** At the defaults
   (`recency=1`, `primacy=0`) an undated entry, with `f = 0.75`, outranks
   every dated entry older than one half-life. With primacy much larger
   than recency an undated entry can outrank the newest dated one: an entry
   at `as_of`, far from the earliest, has `f` near `(1 + wr) / (1 + wr +
   wp)`, the undated one `(1 + (wr + wp) / 2) / (1 + wr + wp)`, which is
   larger once `wp > wr`. And beyond about 53 half-lives at the default
   weights the decay is below the rounding of `1 + wr * r` (`2 ** -53`), so
   all such entries tie with one another. These are consequences of the
   formulas, not of a clinical judgement; whether undated entries should
   rank differently, or the half-life default differ, is a question for
   the clinical reviewer, and the evaluation (#46) can report it.
5. **The time factor** `f = (1 + wr * r + wp * p) / (1 + wr + wp)`, in
   `(0, 1]`. Both weights act at once as a weighted mean of `1`, `r` and
   `p`; the constant 1 keeps the weights meaningful in size and not only in
   ratio: with recency only an entry at `as_of` keeps its relevance and an
   entry infinitely old keeps `1 / (1 + wr)` of it (one half at the default
   `recency=1`). With both weights zero `f` is exactly 1 for every entry,
   dated or not, so the time term is constant and reorders nothing, and a
   retriever may use this for the `no_time` ablation. The three
   coefficients are divided by `max(1, wr, wp)` before summing, which
   leaves the quotient unchanged and keeps it finite for every finite
   weight. No factor exceeds 1: each product is at most its coefficient,
   and the numerator is summed in the same order as the total, so rounding
   cannot carry it above; no clamp is applied.
6. **The score** is `relevance * f`: **multiplicative**. The relevance is
   a finite ranking signal of at least zero (a fused rank score, a
   similarity mapped to `[0, 1]`); a negative, non-finite or boolean
   relevance is refused with `ValueError`. Multiplication is scale-free:
   it does not depend on the units of the relevance, as an additive time
   term would (a term in `[0, 1]` would swamp a reciprocal rank fusion
   score near 0.016 and vanish beside a BM25 score of 20). The score is
   finite and at most the relevance, so no overflow; with recency only, of
   two entries of equal relevance the newer never scores below the older;
   with primacy only the earliest scores highest; with both zero the
   scores are the relevances. A negative relevance is refused rather than
   handled because multiplying it would reverse the time order.

All of this is a ranking signal: it orders items for reading and says
nothing about what an entry means clinically (project rule 4). The unit
tests and the property tests (`tests/property/test_scoring_properties.py`:
monotone in time with recency only, earliest highest with primacy only,
constant with both zero, finite and bounded for every finite input,
invariant under the order of the set, under the offset or zone an instant
is written in, under clamping, and under adding a later-dated entry) pin
the formulas; each
property test was checked against implementations broken on purpose.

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
  scope holds without the index, at `req.as_of` or its configured instant;
  its `IndexVersion` names the rule file version and that instant, with no
  model, configuration or watermark.
- #37 enters at Tier 0, current band, which satisfies the band rule; its
  fusion and scores, comparable between entry and expansion, are its own
  ADR. #34 owns the primacy formula; it is recorded above ("Time weighting"),
  and #37 passes each candidate set it weights, within the scope, explicitly.
- #41 imports `Scope` and generates the schemas from these models.
- #42 and #43 map `EhrAccessError` to 403 and `IndexNotReadyError` to 503,
  and set the scope from the token, never from the body.
- #44 explains an item from its provenance and its `reached_by` chain.
- #48 and #49 read results through `LayeredContext.ranked()`, cut at the
  same total k for every mode, and count per-tier metrics by `item.tiers`;
  #46 reports past-band questions separately.

## Status
Proposed.

## Amendment (issue #33): how filters reach the index

- **One translation, the store's.** `PostgresIndexStore.search_sql` already
  translates `StructuredFilter`s into SQL over the `records`, `codes` and
  `quantities` tables of one tier schema (#22): schema names from the
  store's fixed tuple, every value a bound parameter, magnitudes cast to
  `float8`, units compared with `=`. `ehr_strata.retrieval.filters` does not
  translate again, so there is one meaning in SQL to keep in step with
  `matches`, not two. Retrievers build every index query that carries a
  request's filters with `filters.filtered_query` and run it with
  `IndexStore.search`. Filters are passed to the store, not composed into
  SQL by the retrievers: the store also owns the tier scope check and the
  Tier 0 band literal, which a composed statement would have to repeat.
- **What the tests pin on the real database.** The store's results equal
  `matches_all` over the stored records for a grid of 4,464 filters in
  Tier 0 (with and without the past band) and Tier 1, and for every pair of
  44 one-condition filters: a predicate holds for one quantity (the code or
  name of one row and the units and magnitude of another never match
  together), magnitudes as doubles (`"10" < "9.5"` as text
  does not matter, `0.1 + 0.2 = 0.3` is false, `-0.0 = 0.0` is true, `5e-324`
  and `1e308` compare), `between` with both bounds included, units as exact
  strings under the database's collation (case, spaces, the micro sign
  against Greek mu and NFC against NFD are different units; nothing is
  converted), codes by terminology and code, `time_from` inclusive and
  `time_to` exclusive as instants whatever the offset, with the sessions in
  a zone with summer time and entries on both sides of its end (so a
  comparison through the text form of an instant would fail), no record without an
  entry time under a time filter, and no restriction from an empty filter
  or an empty tuple.
- **Hostile strings are data.** For each compared field (code,
  archetype, quantity name, quantity code, units) the statement is
  byte-identical for a benign and a hostile value, the value is among the
  arguments, a hostile value selects exactly the record stored with that
  value through the store's own write path, and the catalogue, row counts
  and `fingerprint()` are unchanged afterwards.
- **NUL and lone surrogates are refused.** PostgreSQL text cannot hold
  NUL, and a string with a lone surrogate cannot be encoded as UTF-8: no
  stored value is either. Sent to the database, such a filter value is an
  error (`CharacterNotInRepertoireError` for NUL, an `asyncpg.DataError`
  for a surrogate), not an empty result. Pydantic refuses lone surrogates
  only in some fields: the constrained strings (`Coded.terminology` and
  `code`, `archetype_node_id`, `QuantityPredicate.name`) refuse them,
  `QuantityPredicate.units`, a plain `str`, accepts them. `check_filters`
  therefore checks every compared string, as `compared_fields` lists them
  (the same list `compared_strings` reads), and raises `FilterValueError`,
  a `ValueError` naming the filter and the field, before any query is
  built; the API answers it as invalid input (#42). `display` and `path`
  of a filter's code are not compared and not checked.
- **The store does not check.** `PostgresIndexStore` still accepts NUL and
  lone surrogates from a caller that builds a `TierQuery` without
  `filtered_query`, and answers with the database's error. That, and a
  negative `tier` that selects a schema by Python negative indexing, is
  the store's side, issue #94; this record does not change the store.
- **Contradictory filters are not refused.** Within one filter the
  contract refuses what can never match (an empty time range, an inverted
  `between`, NaN or infinite bounds). Filters of a tuple that contradict
  each other (two archetypes, disjoint ranges) are a valid request that
  selects nothing; refusing them would make retrieval stricter than
  `RetrievalRequest`, which is a contract change.
- **Tier 2 cannot influence a lower tier through a filter.** The statement
  for a tier names that tier's three tables only. With records in Tier 2
  that match every filter, results in Tiers 0 and 1 are unchanged, for a
  writer and for a reader whose role has no privilege on any `tier2` table
  (which would refuse a statement that touched one).

## Amendment (issue #35): the flat vector mode

`ehr_strata.retrieval.flat_vector.FlatVectorRetriever` implements
`flat_vector` and passes the whole conformance suite twice: over the
in-memory reference store (unit tests) and over PostgreSQL with pgvector
(integration tests), where the suite's `build` loads every corpus it asks
for into a database of its own through the store's write path (`upsert`,
`replace_edges`, `update_meta`, as a member of `strata_writer`) and the
retriever reads it as `strata_reader` and `strata_reader_t2`. The standard
corpus names a placeholder model; the tests give it the embedder's
`model_id` (`support.vector_corpus.corpus_for`), since the retriever refuses
any other. What it settled:

- **One store per role.** The retriever takes `reader`, a store without the
  Tier 2 scope, for Tiers 0 and 1 and for look-ups, and an optional
  `tier2_reader` with the scope, used for nothing but searching Tier 2 for a
  caller whose scope has it. Each must have the scope its role says, or the
  constructor raises `ValueError`. A request that searches Tier 2 (the
  scope has it, `max_tier` is 2 and there is no `no_tier2`) on a retriever
  without a `tier2_reader` raises `TierAccessError`, never a result without
  Tier 2; a request that leaves Tier 2 out needs no `tier2_reader`. So a
  caller without the scope causes no Tier 2 read at all, and the database
  would refuse one (ADR-0017). Tier 2 is searched in its own tables and
  never copied anywhere; `index.merge_tier2` is not implemented (it would
  need a migration of its own, ADR-0017).
- **Per-tier lists, merged by distance.** The question is embedded once.
  Each searched tier, ascending, is searched with that vector and the
  request's filters (`filters.filtered_query`) for the requested EHR only.
  A tier's list is its `k_per_tier` nearest records after leaving out the
  records listed under a lower tier, so a record of Tiers 0 and 1 found in
  Tier 0 does not take the budget of Tier 1; the store is asked for twice as
  many hits until the list is full or the tier has no more. A record of
  Tiers 0 and 1 that is not among Tier 0's nearest `k_per_tier` but is among
  Tier 1's is listed under Tier 1: "the lowest searched tier" of the
  baselines section above is the lowest tier in whose search the record
  ranked within the budget.
- **The score is the negative cosine distance, exactly.** Negation is exact
  in floating point, so `ranked()` is the merge of the per-tier searches by
  distance with ties broken by record ID, as the store breaks them; a
  similarity such as `1 - distance` rounds and could reorder near ties. The
  score is negative or zero; it is a ranking signal only.
- **The past band enters only with a filter or primacy.** The condition is
  that of the contract's reference fake (`FakeTieredRetriever.past_allowed`,
  read by `is_entry_candidate`): the request has a filter, or a primacy
  weight above zero without `no_time`. Tier 0's own vector search never
  sees the past band (`TierQuery` refuses `include_past` with a vector), so
  a record that is only in Tier 0's past band is never returned by this
  mode, even where the fake would return it. A Tier 1 record that is `past`
  in Tier 0 is found by Tier 1's search; with a filter or primacy it is
  kept, listed under Tier 1 with `tiers` {0, 1} and band `past`; without
  either it is left out whenever Tier 0 is in the scope, as the contract
  requires. The consequence: a chronic Tier 1 record that is `past` in
  Tier 0 cannot be returned by `flat_vector` under a scope with Tier 0 and
  no filter or primacy. With Tier 0 outside the scope such a record is a
  Tier 1 record like any other, as the scope shows it.
- **Tiers of an item.** Tier 2 records are in Tier 2 only (ADR-0016). A
  record found in Tier 0 or 1 is looked up in the other of the two
  (`get_record` on `reader`) only when both are in the scope, so no tier
  outside the scope is read; once per record and retrieval. The look-ups of
  one page of hits run concurrently (`asyncio.gather`), each on a
  connection of its own from the store's pool (asyncpg's pool is safe for
  concurrent acquires and queues beyond its size); the results are kept by
  record ID, so the order they arrive in changes nothing. **The cost:** one
  `get_record` round trip per hit of Tiers 0 and 1 not yet listed, when both
  are in the scope; for the standard request (k 10, all tiers) 8 look-ups.
  Measured on the local stack, 200 retrievals each, pool of 4: 12.3 to
  17.7 ms per retrieval sequentially, 9.5 to 12.1 ms concurrently; the same
  request under a scope of Tiers 0 and 2 (no look-ups) takes 3 to 4 ms. The
  flat vector mode's latency in the evaluation therefore includes these
  look-ups; a batched look-up in the store would remove most of the cost.
- **No time weighting.** The order is the distance and nothing else; the
  request's `time` is not read. `no_time` and `no_links` cannot reach the
  mode (`RetrievalRequest` refuses them for a flat request), `no_tier2`
  acts through `plan_tiers`, and the result echoes the request's
  ablations.
- **The index's embedder.** `public.meta` is read on every call: an index
  without a rules version, `as_of` or watermark raises `IndexNotReadyError`;
  then the embedder's `model_id` and `dim` must be the meta's, and those of
  the `tier2_reader`'s meta too when Tier 2 is searched, or
  `EmbedderMismatchError` (a `RuntimeError`: a configuration error, not a
  bad request) is raised before anything is searched. `index_version` is
  the meta's; the result's `as_of` is the request's or the meta's.
- **Known limit.** The refetch with a larger `k` assumes that the store
  returns a prefix of one order for every `k`. That holds for an exact scan,
  which is what the tests' small indexes get; under an approximate HNSW
  scan on a large index with selective filters, pgvector may return fewer
  or other neighbours. The store's behaviour there is its own (ADR-0017).

## Amendment (issue #36): the flat AQL mode

`ehr_strata.retrieval.flat_aql.FlatAqlRetriever` implements `flat_aql`: what
a client could do against the CDR alone. It reads EHRbase through AQL over
the openEHR REST API and nothing else. Importing it loads nothing of the
index (no `ehr_strata.index` module) and no database driver (no `asyncpg`,
no `psycopg`): a unit test imports it in a fresh interpreter and reads
`sys.modules`. It does load the `ehr_strata.embed` package, because the
item text is that package's `serialise`, and the package's `__init__`
imports the embedder backends (`hashing`, `model2vec_backend`,
`registry`) without loading a model library; no embedder is built or
called. With the index database stopped it gives the same result
(integration test). It never
raises `IndexNotReadyError` and is exempt from the past-band rule, as
above. It passes the whole conformance suite twice: in memory over the
standard corpus, and on EHRbase 2.40.0 over compositions committed there.
What it settled:

- **Two queries, chosen by the filters.** The library
  (`ehr_strata.retrieval.aql_library`, one `.aql` file per query) has
  `compositions_of_ehr` (every composition of `$ehr_id`) and
  `compositions_with_entry` (those with an `ENTRY` whose
  `archetype_node_id` is `$archetype_id`, `SELECT DISTINCT`). Each row is
  the EHR ID (`e/ehr_id/value`), the version UID, the version's commit time
  and the composition itself (`SELECT c`), ordered by commit time and UID
  so that paging is consistent. A request with no archetype filter uses the first; with one
  archetype (in one filter or several) the second; with two different
  archetypes nothing is read, since no entry has two. The queries read RM
  attributes only (`e/ehr_id/value`, `c/uid/value`,
  `v/commit_audit/time_committed`, `en/archetype_node_id`, `c`), never a
  path inside an archetype: a code, a quantity or an entry time sits at a
  different element in each archetype, and the entry time is the
  flattener's reading of several RM attributes (ADR-0021), so none of them
  is one AQL path. Every value is a parameter. Issue #36 asks for "a
  library of AQL queries selected by the request's structured filters";
  the archetype is the one filter AQL can express for every archetype.
- **Archetype values EHRbase refuses are not sent.** EHRbase 2.40.0 checks
  `$archetype_id` before it runs the query and answers 400 for a value it
  does not take as an `archetype_node_id` (`foo`, `a b`, `xé`,
  `OBSERVATION.minimal.v1`, `x' OR '1'='1`, ...), which made the mode
  raise. It takes a value that starts with `at` or `id`, whatever follows,
  and `openEHR-EHR-<type>.<rest>` whose `<type>`, up to the first dot, is an
  RM type it knows, whatever `<rest>` is; that rule was measured by sending
  every class of the openEHR RM and many other values
  (`docs/openehr-client.md`). `aql_library.accepts_archetype_id` is that
  rule, with the known types as data (`RM_TYPES`), and for a value it
  refuses `select_query` returns nothing: no query, no candidate, an empty
  result, no error. The integration test sends the measured lists, every
  type of `RM_TYPES` and every refused type to EHRbase itself, and checks
  that the retriever queries exactly the accepted ones. What remains: a
  value EHRbase takes that the rule refuses would be wrongly answered
  empty, which can only be a type outside the measured set; and if an
  entry stored in EHRbase had a node id that AQL refuses, the filter would
  match it in the index modes and not here. Neither was seen.
- **Filters are applied to the flattened records.** `matches_all` (the
  contract's `matches`) on every record, after `check_filters` refused
  unstorable values before any query: codes by terminology and code,
  quantities by name or code, exact units and magnitudes compared as
  floats (project rule 5), times as instants. Nothing is compared as text;
  no comparison is pushed into AQL, because the element a quantity predicate
  names has no generic AQL path.
- **UID and EHR checked against the row, path from the composition the row
  returned.** The composition of each row is flattened with the row's UID
  and commit time. The flattener takes the UID the composition holds
  itself (`uid`; the one it is given only when the composition holds
  none), and the mode requires every record's composition UID to equal the
  row's `c/uid/value`: otherwise the composition gives no item, with a
  warning. The EHR is checked per row: the row's own `e/ehr_id/value`
  must be the requested EHR, or the row gives nothing. (The flattener is
  given the requested EHR, so a check on the records' provenance could not
  tell; the first version had that check.) The extra column was verified
  on EHRbase 2.40.0 with `DISTINCT`, `ORDER BY` and paging. The flattener
  walks the canonical JSON in document order, so the entry path, `#<n>`
  included, is the flattener's, never an AQL row position (ADR-0021,
  amendment). `SELECT c` returns the same JSON as `GET` of the version, in
  document order (pinned on EHRbase). A row without a readable EHR ID, UID,
  commit time or composition, and an entry the flattener skips (it fails
  closed for Tier 2), give no item. A composition repeated by paging is
  read once. The directory is not read: records carry no folder paths,
  which neither the rules nor the text read. No `LINK`, edge or other EHR
  is followed.
- **Tiers by the configured rules and overrides.** `RuleTiering(rules,
  overrides)` runs `ehr_strata.tiers.assign` at the request's `as_of`, else
  at the instant the retriever is configured with, never the clock; the
  result's `index_version` names the rule file's `version` and that
  instant.
- **An override that cannot be applied withholds its composition.** If
  flattening or tiering any record of a composition raises a `ValueError`
  (an override that cannot be applied: `OverrideConflictError`, it would
  take a record out of Tier 2; `OverrideMismatchError`), the whole
  composition gives no item, its sibling records included, for every
  caller alike. ADR-0019 says such an override is "neither applied nor
  dropped silently", and the ingestion worker withdraws all records of the
  composition from every tier on the same errors (ADR-0008, amendment for
  issue #23); the first version of this mode dropped only the one record,
  silently, so the two disagreed on the siblings. The mode logs one warning
  on the `ehr_strata.retrieval` logger naming the version UID and the class
  of the error only, never its text, which can quote content (the worker
  logs the class name for the same reason), and no error reaches the
  caller: raising would hand a caller without the Tier 2 scope an error
  caused by a Tier 2 entry. Since the drop comes before the scope is
  applied, what a caller is returned does not depend on Tier 2.
- **Tier 2.** The CDR has no tiers, so the mode reads every composition of
  the EHR the query selects, Tier 2 entries included, for every caller: it
  cannot know which entries are hereditary before flattening them. This is
  the difference from the index modes, which never read Tier 2 without the
  scope (ADR-0017), and it is inherent in the baseline. A record whose
  tiers within the scope hold no searched tier is dropped right after
  tiering, before its text is made or any filter or the question is
  matched against it; it takes no budget and moves no score. The unit and
  integration tests pin this with a `text` function that records what it
  is given: it is never called for such a record. An item's text is its
  own record's serialised text, so no content of another entry reaches it.
  One thing of a sibling does: the entry path, and so the record ID, depends
  on whether the composition holds another entry of the same archetype,
  a Tier 2 sibling included. With none, the path is
  `/content[<archetype>]`; with one, the name predicate
  (`/content[<archetype>,'<name>']`) or, when names are equal, `#<n>`,
  the position among them in document order (ADR-0021 path scheme). A
  caller without the Tier 2 scope can so tell from an item's path that a
  same-archetype sibling exists, though not whether it is Tier 2, and its
  `#<n>` counts the Tier 2 siblings before it. The index has the same
  record IDs, so this is a property of the path scheme, not of this mode;
  it is left to a separate issue. The integration test pins the rest for a
  composition holding an entry about the patient and one about a relative.
- **The question selects; time orders.** An entry is listed only if its
  text shares a word with the question. Words are the lower-cased runs of
  `a-z` and `0-9`, the index's own split (`index.store`); there is no
  stemming and no stop word list, and one shared word is enough. The text
  is `ehr_strata.embed.serialise`, the text the index holds, so the mode
  searches what the others search and nothing more. The order is the
  entry time, newest first: the score is the entry time in seconds since
  the Unix epoch (whole microseconds, then divided, so exact and the same
  for any offset), `-1e12` for an undated record (below every dated one),
  ties broken by record ID. `ranked()` is then one time order across the
  three tiers. A question of common words selects more entries than a
  question of rare ones and then shows the newest of them; that is the
  baseline as a CDR client would build it without a text index, and
  the evaluation (#46) should read its scores as times, not relevance.
- **What the comparison with the index modes has to allow for.** The word
  match is not the index's lexical search. Dates and numbers are words of
  the serialised text (an entry time, a magnitude such as `52`), so a
  question that holds a number or a year selects every entry whose text
  holds it, whatever it means there. The index's lexical search splits the
  words the same way but then reads them with the index's text search
  configuration (`fts_config`, `english` by default), with stemming and
  stop words, and requires all of the question's remaining words
  (`plainto_tsquery`); this mode has no stemming and no stop words and
  requires one word, so "pressures" does not match "pressure" here, and
  "the" or "of" match nearly every entry. All of this makes the question's
  selection of this mode differ from the index's for reasons that are not
  the index. The evaluation should therefore also report this
  mode's pure AQL order, with no question filtering (every entry the query
  and the filters select, newest first), next to the order with it.
- **Tier lists.** Each searched tier, ascending, lists the newest
  `k_per_tier` of the selected records it holds within the scope that a
  lower tier did not list, as in the flat vector mode: a record of Tiers 0
  and 1 beyond Tier 0's budget is listed under Tier 1. An item's `tiers` are
  the record's tiers within the scope.
- **The suite on EHRbase.** The suite's corpus is records with tiers, so the
  integration test builds it from what EHRbase stores: compositions of the
  EHRbase test template (the CKM templates of the repository have SECTION
  roots and accept no content, `test_templates.py`), read back by version
  through REST, flattened and tiered with the shipped rule file and a
  synthetic override file; the overrides give Tier 1, Tiers 0 and 1 and the
  past band, which the rule file gives no entry of an archetype it does not
  know. Numbers are `DV_QUANTITY` values in the template's `DV_TEXT`
  element, which EHRbase stores (`docs/openehr-client.md`). The suite's
  sub-corpora (without Tier 2, some EHRs only) are read through a view that
  runs each query on EHRbase and keeps the rows of the sub-corpus's
  compositions; every Tier 2 entry of that corpus is in a composition of its
  own so that each sub-corpus is a set of whole compositions, and the build
  checks that the view holds exactly the sub-corpus.
- **Known limits.** Every composition of the EHR (or of the archetype) is
  read and flattened on every request, a whole composition per row: the
  cost grows with the record, which is what the baseline measures. Offset
  paging over an EHR that is being written to can skip or repeat a
  composition; repeats are read once, a skipped one is missing from that
  result.

## Amendment (issue #37): the tiered mode

`ehr_strata.retrieval.tiered.TieredRetriever` implements `tiered` and
passes the whole conformance suite four times: over the in-memory reference
store and over PostgreSQL with pgvector (read as `strata_reader` and
`strata_reader_t2`), each with relative edges closed and open. Its settings
are data, `TieredConfig` (defaults in brackets). What it settled:

- **One store per role**, as in the flat vector mode: `reader` without the
  Tier 2 scope searches Tier 0, expands into Tier 1 and looks records up;
  `tier2_reader`, with it, does nothing but expand into Tier 2 for a caller
  whose scope has Tier 2. A request that searches Tier 2 on a retriever
  without one raises `TierAccessError` before anything is searched. A caller
  without the scope causes no call on `tier2_reader` and no Tier 2 read on
  `reader` (unit test over every scope without Tier 2), so no item, edge,
  count, score or time of the result can depend on Tier 2.
- **Entry: Tier 0, band `current`, two searches fused.** Only when Tier 0 is
  searched. Tier 0 is searched for the requested EHR twice through
  `filters.filtered_query`, by the question's vector and by its text, each
  for `entry_depth` [100] records; the store's queries never see the past
  band. The filters are hard conditions of both searches; they are the
  structured signal, and numbers are compared by the store only (project
  rule 5). The two lists are fused into a relevance by reciprocal rank
  fusion, `sum w / (60 + rank)`, ties sharing a rank (`fusion`); `weighted`
  fusion, `w_d * (1 - distance / 2) + w_l * rank / (1 + rank)`, is the
  alternative behind `FusionConfig`. RRF is the default because it reads
  ranks only and needs no calibration between a cosine distance and a
  `ts_rank_cd`. Without Tier 0 in the scope (or below `max_tier`) there is
  no entry and so no item at all: a caller scoped to Tier 1 alone gets an
  empty, searched Tier 1. That is "enter at Tier 0" taken literally; the
  evaluation should not give the tiered mode such a scope.
- **The entry candidate set does not depend on `k_per_tier`**: its size is
  `entry_depth`, fixed by configuration, at least `K_PER_TIER_MAX`. The time
  weighting of Tier 0 is over that set, after the filters, before the cut.
- **Expansion**, unless `no_links`: Tier 1, then Tier 2, each only if
  searched, each through `IndexStore.neighbours`, **one batched call per
  hop and tier** for every source at once. Sources are the items listed so
  far (lower tiers), then the previous hop's candidates, for at most
  `max_hops` [2] hops within the tier; per source record, edge type and hop
  at most `fan_out` [20] edges, heaviest first, then by destination; at most
  `max_expanded` [200] candidates per tier. An edge into a record already
  listed, or from a record to itself, is not followed. Tier 1 is complete
  before Tier 2 starts and never reads Tier 2, so Tier 1 is the same with
  and without the Tier 2 scope and with and without `no_tier2`; a Tier 1
  record that only a Tier 2 record links to is never reached (the suite's
  trap, record 11). Tier 0 is not expanded into: a record that is only in
  the past band of Tier 0 is never returned by this mode, although ADR-0013
  calls the past band "reachable through edges"; a Tier 1 record that is
  `past` in Tier 0 is reached through Tier 1 and shown with tiers {0, 1}
  and band `past` (unit test), which answers the tiered half of #102.
- **How an expanded item is scored, so that `ranked()` can merge the
  lists.** Every score in a result is `relevance * time factor`, with the
  relevance in the units of the fused entry relevance. An entry item's
  relevance is its fused value. A candidate first reached at a hop has the
  relevance `max over the edges of that hop that reach it of (source
  relevance * w * link_decay)`, where `w` is the edge weight clipped to
  `[0, 1]` (`Edge` refuses a non-finite weight) and `link_decay` [0.5] is in `(0, 1]`. The
  source's relevance is its own before time weighting, so time is applied
  once per item, never compounded along a path. Edges are combined by the
  maximum: one relation between two records counts once however many edges
  or sources carry it (ADR-0020, "Direction"), and a record linked to many
  entries is not pushed above them by the number of links. Each expanded
  tier is then time weighted within its own candidate set, like Tier 0. So
  an item reached from an entry has at most half the entry's relevance and
  ranks below it unless its own time factor is more than twice the entry's
  (possible with primacy, or with an old entry and a recent linked item);
  `ranked()` interleaves the lists on one scale. The item's own similarity
  to the question is not used: reading it would need a vector search per
  expanded tier, and would let an item rank by what it says rather than by
  how it is linked to what was found, which is the point of the mode. The
  decay, the clip and the maximum are choices for the evaluation to test
  (#46), not clinical weights (project rule 4).
- **The time weighting candidate set of an expanded tier** is that tier's
  candidates as above, within the scope, before the tier's own `k_per_tier`
  cut, never several tiers at once. It cannot be independent of `k` as the
  "Time weighting" amendment asks: its sources are the items the lower
  tiers listed, which `k_per_tier` cuts, and starting from uncut candidates
  would reach items whose `reached_by` leads to no item of the result,
  which the contract refuses. The amendment's rule holds for Tier 0 and is
  read for Tiers 1 and 2 as "independent of the tier's own cut".
- **Selection keeps every path.** A tier's candidates are taken in score
  order, then record ID, up to `k_per_tier`, each only once an edge from an
  item already listed reaches it; `reached_by` is every such edge, ordered
  by source, type, source name and evidence. No edge in a result starts at
  a later item, so the paths form no loop, and every reached item leads
  back to an entry item.
- **Other EHRs.** An edge whose destination belongs to an EHR other than the
  requested one is dropped before fan-out, bound or score, so no budget or
  score depends on it, with one exception: `patient_to_relative`. It is
  **closed by default** (`follow_relative_edges` false: the edge type is not
  even asked of the store); when opened, it is followed only into an EHR in
  `scope.ehr_ids`, and nothing is followed from the relative's record. So
  other cross-EHR edges, which the link builder refuses anyway (ADR-0020,
  amendment for #31), are never followed even inside the scope.
- **What a Tier 2 caller sees of a relative.** With the edge open and the
  relative's EHR in the scope, the destination is the relative's own Tier 2
  record (ADR-0012: in practice a variant result), shown like any item: its
  text, codes and quantities, and its provenance, which names the
  relative's EHR ID, composition UID and entry path, with the edge and its
  evidence (relationship code, `relative_link` ID, disclosure flag) in
  `reached_by`. Withholding the EHR ID is not possible: `Provenance` is
  required and is the stored record's (invariant I2), and the suite checks
  it. It is also not needed: the scope names that EHR, so the token has
  been granted the relative's record explicitly, and the edge exists only
  where the relative link allows disclosure (ADR-0012, closed by default
  there too). A token for the proband alone never reaches the relative.
- **Ablations, each a faithful arm.** `no_links` returns exactly the entry
  items of the full run (Tiers 1 and 2 searched and empty). `no_time`
  weights every set with both weights zero, so scores are relevances; the
  result equals the request with `recency = primacy = 0` but for the echo
  (unit test). `no_tier2` leaves Tier 2 not requested; Tiers 0 and 1 equal
  the full run's and the Tier 2 store is not called (unit test).
- **Tiers and band of an item.** A record listed under Tier 0 or 1 is looked
  up in the other of the two with `get_record` on `reader` when both are in
  the scope, concurrently, once per listed item (not per candidate), so the
  look-ups move no score.
- **Cost, measured on the local stack** (PostgreSQL 18 with pgvector, pool
  of 4, 64-dimensional hashing embedder, relative edges open, scope of
  every tier and EHR). Standard corpus, k 10 and 100: 7 items, 13 store
  calls (meta 2, search 2, neighbours 4, get_record 5), 8.9 and 9.5 ms per
  retrieval. A synthetic EHR of 960 records (600 in Tier 0, 300 in Tier 1,
  60 in Tier 2) in groups of 12 linked by shared codes: k 10 gives 10/10/10
  items with 28 calls (get_record 20), 35 ms; k 100 gives 100/100/52 items
  with 208 calls (get_record 200), 148 ms. The `neighbours` calls are
  bounded by `2 * max_hops` whatever `k`; the per-item `get_record` look-ups
  dominate, and a batched `get_records` (#103) would make them one call.
  The per-EHR vector search has the HNSW recall question of #103 too.
- **The group bound of #31.** Groups over `max_group_size` give no
  `shared_code`, `same_folder`, `same_composition` or `item_tag` edges, so
  their members are reachable only through other edges (an RM LINK, a
  hereditary edge or a smaller group): for a patient with a long record a
  common code links nothing, and the mode's recall depends on
  `max_group_size` (#86). The evaluation should report it with the value.
- **Open matters this mode does not settle.** #102 (flat modes and the
  past band) affects the fairness of the baseline comparison; #105 (entry
  paths that reveal a same-archetype sibling) applies to the record IDs
  this mode returns as to every mode; #108 concerns the AQL baseline only.
