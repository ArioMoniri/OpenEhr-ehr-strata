# ADR-0008: Change detection

## Decision
Poll EHRbase with AQL over VERSION, keep a watermark, and reconcile deletions.

```
SELECT e/ehr_id/value AS ehr_id, v/uid/value AS uid,
       v/commit_audit/time_committed AS committed,
       v/commit_audit/change_type/defining_code/code_string AS change_type
FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c
WHERE v/commit_audit/time_committed >= $from
ORDER BY v/commit_audit/time_committed ASC, v/uid/value ASC
```

- `$from` is `watermark - overlap`. The worker upserts by versioned object
  ID, so a repeated or late row is harmless.
- **Commit time is the start of the request, not the commit.** EHRbase takes
  one timestamp per HTTP request, when the request starts, and writes it as
  `time_committed` of everything the request stores. A contribution that
  takes seconds becomes visible with a commit time seconds in the past. A
  reader that asks for `> watermark` loses it: reproduced with a contribution
  of 400 compositions and a single composition committed while it ran; a
  strict `>` reader that had seen the single composition got none of the 400
  afterwards. Hence `>=`, and hence the overlap, which is a configured value
  larger than the longest write transaction.
- **Ties.** All versions of one contribution share one `time_committed`, to
  the microsecond. The order is therefore (commit time, version UID).
- **Paging is by keyset, not by offset.** After a page, the next one is
  asked for with `AND (v/commit_audit/time_committed > $t OR
  (v/commit_audit/time_committed = $t AND v/uid/value > $uid))`, `$t` and
  `$uid` taken from the last row, the same `ORDER BY`, and `fetch`. Rows
  committed while paging cannot shift such pages.
- **Commit times are instants, never strings.** `committed` is a
  DV_DATE_TIME object; the worker parses `committed["value"]` to a datetime.
  EHRbase drops trailing zeros of the fraction, so the strings do not sort.
  Parameters are sent with microseconds and a UTC offset.
- **Deletions and reconciliation.** EHRbase AQL sees only latest versions and
  does not read history tables (`ALL_VERSIONS` is rejected), so a deleted
  composition simply stops appearing. A reconciliation pass lists the live
  version UIDs per EHR with AQL and compares them with the index in both
  directions: a version UID the index does not have is added or refreshed, an
  index row whose composition is gone is removed. A deletion is confirmed
  for the audit log by the revision history (change type code 523) or by the
  version endpoint, which returns the deletion as a version with its commit
  audit.
- **Rebuild.** `strata rebuild` drops the index and re-ingests everything.
  The property test compares its fingerprint with the incremental state.

## Candidates
- **AQL watermark plus reconciliation** (chosen). Uses only the openEHR API.
- **EHRbase plugin** (`CompositionExtensionPoint`, PF4J). Rejected: Java code
  coupled to EHRbase internals, not portable to another CDR.
- **Database triggers or CDC on the EHRbase database.** Rejected: breaks the
  rule that the CDR is read only through REST and AQL.
- **Contribution feed.** There is no list endpoint for contributions.

## Evidence
EHRbase source at tag v2.40.0 (2026-12-08): the AQL feature checks allow
`uid/value`, `commit_audit/time_committed`, `commit_audit/change_type` and
`contribution/id/value` on VERSION. The openEHR REST API has no change feed.

Amended 2026-12-13 (issue #4 findings, verified against EHRbase 2.40.0). The
query used `v/commit_audit/time_committed/value`, a strict `>` and no
tie-breaker; the points on commit time, ties, keyset paging and two-way
reconciliation are new.

- The feature check allows `commit_audit/time_committed` in WHERE and ORDER
  BY but not `commit_audit/time_committed/value`: that form is answered with
  400 "Not implemented". In SELECT both forms work. A path in ORDER BY must
  also be in SELECT.
- One timestamp per request: `TimeProviderRequestScoped` in the EHRbase
  sources at tag v2.40.0 is request-scoped and reads the clock once when it
  is created. Observed: a contribution of 400 compositions got a commit time
  0.65 s earlier than a composition that was committed, and read, while the
  contribution was still running.
- Pinned by `test_change_detection_facts`,
  `test_aql_can_filter_on_commit_time_but_not_on_its_value_path` and
  `test_a_version_can_be_read_with_its_commit_audit` in
  `tests/integration/test_openehr_client.py`. The lost-row case needs a
  long-running write and is not in the suite; it belongs to the ingestion
  issue.

## Note for the community log
The absence of a standard change feed or event API in openEHR REST is worth a
Discourse thread; every derived index has to solve this.

## Amendment (issue #23): the ingestion worker

`ehr_strata.ingest.changes` holds the two AQL reads and
`ehr_strata.ingest.worker.run_cycle` the cycle. Settled here:

- **The queries.** The change query is the one above, unchanged
  (`CHANGE_QUERY`), with keyset pages (`CHANGE_QUERY_AFTER`) that keep the
  `>= $from` bound. The live listing for reconciliation is
  `SELECT e/ehr_id/value, v/uid/value, v/commit_audit/time_committed FROM EHR e
  CONTAINS VERSION v CONTAINS COMPOSITION c ORDER BY v/uid/value`, paged by
  keyset on `v/uid/value > $after_uid`, so a composition created or deleted
  while paging cannot push another one out of the list (an offset page
  could, and the worker would then delete a live composition from the index).
- **One cycle.** Read what the index holds (`iter_records`), the change
  window and the live listing, in that order. A composition is read from
  EHRbase (by the live version UID, with the live commit time as
  `time_committed`) when it is in the window or when the index holds it at
  another version than the live one; it is removed when the index holds it
  and it is not live. Its records are flattened, assigned, serialised and
  embedded; each record is upserted unless the stored record, text, tiers,
  band, rule trace and `as_of` are already the same; records of entries the
  version no longer has are upserted with no tiers, which removes them
  (`IndexStore.upsert`), or the composition is deleted when none is left.
  The comparison, not the version UID, decides whether to write, so a cycle
  that crashed half way through a composition is finished by the next one.
- **Idempotence.** A second cycle without a change in EHRbase reads the
  overlap again, fetches and compares those compositions, and writes nothing:
  no record, no `meta`. Rows are not touched (their `xmin` stays), and the
  fingerprint is unchanged.
- **The watermark** becomes the newest commit time read, never earlier than
  it was unless a composition failed, and is written after every other write
  of the cycle. A crash before it leaves the old
  watermark, so the next cycle reads the same window and completes the work.
  The store has no transaction that spans several upserts and `meta`; this
  ordering, with idempotent writes and the rule in the next bullet, gives
  this guarantee instead: after a crash the index can be stale (a composition
  at an earlier version, or at two versions) or lack a composition that was
  being withdrawn, but every such composition is inside the next cycle's
  window, so none is forgotten.
- **A crash never exposes a record beyond its new tiers (rule 6).** Within one
  composition, the narrowing writes come first: removals (records of entries
  the new version no longer has or the flattener now skips) and upserts that
  take a record out of a tier it is stored in (including a move into Tier 2).
  Each `upsert` and `delete_composition` is one transaction. With exactly one
  narrowing write, it is made before every other write of the composition;
  with more than one, the composition is withdrawn first (one
  `delete_composition`) and then written whole from the fetched version, with
  the stored vectors reused. The guarantee: from the first write of an update
  on, a crash at any point leaves no record in a tier that the new version's
  assignment excludes, so a reader without the Tier 2 scope never sees an
  old copy of an entry the new version puts in Tier 2. The states a crash can
  still leave, none of them exposing: the index exactly as before the cycle
  (the crash came before or during the first write; it is behind EHRbase as
  between any two cycles); some records at the new version and others still
  at the old one, each in tiers the new version also gives it (stale text or
  band, not a wider tier); or, after a withdraw-first, the composition in
  part or absent. Each is inside the next window, which completes it. The
  cost of withdraw-first is that the composition is briefly absent for
  readers while it is rewritten.
- **The watermark goes back before a write behind it.** Before any write
  (upsert, removal or withdraw) for a composition whose live commit time is
  earlier than the watermark now in `meta`, `meta` is first updated with the
  watermark set to that commit time. Compositions are visited in order of
  commit time, so a cycle makes at most one such extra `meta` write (after it,
  every later composition has a commit time at or after the new value), and
  in the usual case (only new commits, after the watermark) none. The case
  this closes: X is indexed at version 1; version 2 is live but was committed
  before the window start (the index holds X at another version, so it is
  read); its fetch fails, so X is withdrawn and the watermark is to go back to
  the commit time of version 2; a later upsert of the same cycle crashes. With
  the watermark written only at the end, the index would hold nothing of X and
  a watermark past it: X would be gone for good. With `meta` written first, a
  crash at any point leaves one of: the old watermark and the old copy (stale
  but recoverable, the withdraw had not started); the moved-back watermark and
  the old copy; or the moved-back watermark and no copy (empty but
  recoverable). Moving the watermark back alone is always safe: it only makes
  the next window longer, and a longer window is compared, not written.
- **Only new texts are embedded.** The comparison with the stored record and
  text comes before the embedder: a record whose text is stored keeps its
  vector (one model per index, so the vector depends on the text alone). An
  idle cycle embeds nothing, and a window held open by a failure embeds only
  the failing composition again.
- **A page must advance.** Each page's (commit time, UID) keys, or UIDs in the
  live listing, must strictly follow the previous ones; otherwise the read
  stops with `ProtocolError` instead of paging forever.
- **Failures fail closed (rule 6).** When processing a new version of a
  composition fails at any step (the fetch, which leaves its content unknown;
  flattening, assignment or embedding raising; the store refusing an upsert
  with a `ValueError`), all records of that composition are withdrawn from
  every tier in the same cycle: those of an earlier version and those already
  written from this one. The composition stays withdrawn until a version of it
  is processed completely.
  The one exception, where the stored records are kept: the cycle wrote
  nothing for the composition, **and** the index holds at least one record of
  it and every stored record is at the live version UID, **and** the live
  version was committed strictly before the watermark that was in `meta` when
  the cycle started, **and** every stored record, assigned again with this
  cycle's rules, `as_of` and overrides, has the tiers, band, rule trace and
  `as_of` that are stored. The third condition is what shows that the stored
  set is complete for that version: records of a version are only written
  while the watermark in `meta` is at or before its commit time (see "The
  watermark goes back before a write behind it"), and the watermark passes
  that time only at the end of a cycle that processed the version completely (a failure holds it at the
  commit time). A set that a crash left in part therefore has a watermark at
  or before its commit time and is withdrawn on failure, as is a stale copy
  after a failed update (another version UID), and a copy whose stored tiers
  no longer match the overrides (an entry moved to Tier 2). This is
  conservative: the newest composition, with a commit time equal to the
  watermark, is withdrawn on a failure even when complete. While a failing
  composition holds the watermark, the same goes for every composition
  committed after the hold: an outage of the CDR in a held window withdraws
  all of them, and the next successful cycle writes and embeds them again
  (in a review run, 360 of 360 records withdrawn and re-embedded, against 39
  of 40 compositions kept in an outage without a hold). This is kept on
  purpose: it fails closed. A composition the store always refuses (a
  `ValueError`, for example text with a NUL character, which the store
  refuses since #97) holds the window open in the same way until it is
  corrected in the CDR. If
  `delete_composition` itself raises during a withdraw, the cycle aborts, the
  stale copy stays readable until the store works again, and the watermark is
  not written, so the next cycle retries. It is logged with its version UID
  and a reason code (the exception's class name) only, and the cycle goes on. It is kept for
  retry: the watermark is held at its commit time (moved back if the
  composition was refreshed from outside the window), so every following
  cycle reads it again and lists it in `CycleReport.failed` until it
  succeeds. A composition that always fails therefore keeps the window open
  behind it; the rows behind it are compared, not written. The case this
  closes: version 1 has an entry in Tier 0, version 2 makes it about a
  relative (Tier 2) and fails; a reader without the Tier 2 scope must not go
  on reading the version 1 copy.
- **Partial compositions.** Entries the flattener skips (`entry_skipped`) are
  deterministic: reading again gives the same. Such a composition is stored
  with exactly the records the flattener built; a record from an earlier
  version at a skipped entry is removed (the flattener skips an entry exactly
  when it cannot tell whether it is hereditary, so the old record must not
  stay in Tier 0 or 1). It is logged at WARNING with its version UID and the
  problem codes, listed in `CycleReport.partial`, and does not hold the
  watermark. A record without text (the embedder contract) is treated the same
  way.
- **The index state is checked first.** `run_cycle` takes `as_of`
  explicitly. The first cycle on an index records `rules_version` and `as_of`
  in `meta`, before any record is written. A later cycle with another model
  or dimension, rules version or `as_of` raises `IngestStateError` and writes
  nothing: one index holds one of each, and moving `as_of` or the rules is
  retier's job (ADR-0013).
- **Logs** hold version UIDs (and the versioned object ID of a deleted
  composition), counts, flattener problem codes and exception class names as
  reason codes. Never an EHR ID, a diagnostic path, a value or the text of an
  exception.
  Whoever wires the worker into a service must also silence the HTTP
  libraries of the client, which log EHR IDs: the logger `httpx2` at
  `WARNING` (at `INFO` it writes every URL) and the `httpcore2` loggers above
  `DEBUG` (response headers), as `docs/openehr-client.md` says; `strata`
  (`ehr_strata.cli`) sets `httpx2`.
- **Overlap** defaults to five minutes (`DEFAULT_OVERLAP`). A contribution of
  400 compositions took about 3 s on the Compose stack. The race of the first
  amendment was observed there: with a cycle run while such a contribution
  was being written, the cycle saw a later commit and moved the watermark past
  the contribution's commit time before any of it was visible, and only the
  overlap brought it back. An earlier test that raced a cycle against the
  contribution depended on timing and failed 5 times in 5 when run alone on a
  stack holding about 2,700 compositions. It is replaced by
  `test_a_contribution_that_becomes_visible_behind_the_watermark_is_found_in_the_overlap`,
  which sets up the state the race leaves: the contribution is committed, the
  watermark is set by hand to its commit time plus less than the overlap, and
  one cycle finds all 400. With the watermark set to its commit time plus more
  than the overlap, the same cycle finds none: that is the known limit. A
  write request that takes longer than the overlap is missed, and only a
  rebuild finds it, so the overlap must stay longer than the longest write.
- **Seam for links (#31).** `run_cycle(folder_paths=...)` takes an async
  function from an EHR ID to the folder paths of its compositions (by
  versioned object ID), asked once per EHR with a composition to read, and
  passes them to the flattener. `CycleReport.touched_ehrs` names the EHRs
  whose records changed, which are the ones whose edges need
  `replace_edges`. No edges are built here. A change of the directory alone
  does not make a composition change; picking that up is for #31.
- **No CLI command.** The spec assigns none to this issue; `strata
  rebuild` is "drop, init, `run_cycle`", and the integration test
  `test_a_rebuild_from_ehrbase_gives_the_fingerprint_of_incremental_ingestion`
  checks that it gives the fingerprint of incremental ingestion.

Departures from the decision above and known costs:

- **Reconciliation is one way plus version checks.** A live composition that
  the index holds at another version is refreshed; one the index does not hold
  at all is not, because the index cannot tell a composition with no indexable
  records (all unassigned, or no entries) from one that was missed, and
  fetching all of those on every cycle would cost a read per such composition
  per cycle. A failed composition is held in the window (and, from a
  withdraw on, the watermark in `meta` is at or before its commit time), so
  every cycle reads it again until it succeeds, unless the watermark is moved
  past it by hand. What only a rebuild (drop, init, `run_cycle`) brings back:
  - anything older than a watermark that was set by hand;
  - after a change of the flattener or the serialiser code: compositions with
    no indexed record, and the skipped entries of partial compositions (their
    version is unchanged, so no cycle reads them again);
  - after a rules change: records the old rules left unassigned. They were
    never stored, so retier, which works from the index alone, cannot add
    them.

  `meta` records no flattener or serialiser version yet, so nothing detects
  the second case; that is a follow-up.
- **Every cycle reads the whole index and the whole live listing.**
  `iter_records` returns full records and vectors; for a large index a store
  method that lists only (versioned object ID, version UID) per composition
  would be cheaper. That is a contract addition for a later ADR.

## Amendment (issue #31): edges in the cycle

`run_cycle(edges=...)` takes an async hook (`EdgeHook`), given a set of EHR
IDs and the object IDs of the compositions the cycle found no longer live,
that writes their edges; `ehr_strata.links.builder.run_linked_cycle` passes the
link builder (ADR-0020 amendment for #31). Settled here:

- **Order.** Records first, then edges, then the watermark. The hook is
  awaited once per cycle, after every record write and withdrawal and
  before the watermark is computed and written, with the EHRs of the change
  window and every EHR whose records the cycle wrote or deleted
  (`CycleReport.linked_ehrs`). An EHR whose composition failed is in that
  set, so its edges are recomputed from what is left of it. (The first
  version also handed over every EHR the cycle read; every composition read
  is in the window or was read for a version other than the stored one, which
  is then written or withdrawn, so that set added nothing and was dropped.)
- **Deletions after the edges, whatever the hook does.** With a hook,
  compositions that are no longer live are removed from the index after the
  hook has run, in a `finally`: whether the hook returned or raised. The hook
  leaves their records out. After the hook, because removing a record can
  create edges (a group back within the link builder's bound, ADR-0020
  amendment for #31) and a deleted composition is in no later change window,
  so the hook must see its EHR before it goes. Whatever the hook does,
  because a deletion narrows the index and must not wait for the edges: a
  hook that keeps failing (a source bug, an ITEM_TAG read that fails, Tier 2
  refused) would otherwise keep a deleted record searchable indefinitely
  while new records are still written. What each failure leaves:
  - *The hook raises.* The removals are made, the hook's error is raised
    (if a removal fails as well, the removal's error is raised with the
    hook's as its context; neither is dropped), and the watermark is not
    written. The deleted EHR's edges are at worst missing (the edges a group
    regains), never wider, until the EHR is handed over again or rebuilt.
    The link builder keeps the EHRs of an update that raised and recomputes
    them in its next update, so in a running worker the next cycle repairs
    them; after a restart, a rebuild or the EHR's next change does.
  - *The process is killed between the hook and the removals.* The
    composition is still in the index, with the edges of the hook's
    run, if it completed, or the earlier ones. The next cycle finds it as
    indexed but not live, hands its EHR over and removes it.

  Without a hook the order is unchanged. Tested in
  `tests/unit/ingest/test_worker.py` (a hook raising on every cycle; a
  removal failing after the hook) and `tests/unit/links/test_builder.py` (a
  deletion alone hands its EHR over; a failed edge write after it is
  repaired by the next cycle).
- **The guarantee across a crash (rule 1 and rule 6).** An edge row of
  tiers (a, b) exists only while its source record is stored in tier a and
  its destination in tier b: the store's trigger removes the rows of a record
  when it leaves a tier, in the same transaction (ADR-0017). So at every
  point of a cycle no edge leads to or from a record in a tier its stored
  version is not in, a withdrawn or deleted record has no edge, and while a
  failing composition holds the watermark no edge points at its withdrawn
  records. A crash between the record writes and the edge writes leaves
  edges that are stale (the evidence of the earlier version, or rows missing
  for a tier a record newly joined), never wider. The watermark is not
  written then, so the next cycle reads the same window, hands the same
  EHRs over, and writes the edges a clean ingestion writes. Tested at every
  write position on the fakes (`tests/unit/links/test_builder.py`), by a
  property test over sequences with crashes
  (`tests/property/test_link_rebuild_properties.py`), and on the stack
  (`tests/integration/test_link_builder.py`) twice: with `replace_edges`
  made to fail by a patch, and with the server ending the connection inside
  `replace_edges` (a trigger on the edge tables calls
  `pg_terminate_backend` on its own backend at the first row inserted).
- **Directory-only changes are not detected.** The seam above left them to
  #31. EHRbase 2.40.0 answers `CONTAINS FOLDER` in AQL with 400 ("Not
  implemented: CONTAINS FOLDER is an experimental feature and currently
  disabled"), so no change query sees directory versions; a rebuild repairs
  them. Still open.
- **Logging.** `run_linked_cycle` raises `httpx2` to `WARNING` and
  `httpcore2` to `INFO` when they are lower, the setting the bullet on the
  client's loggers asks of whoever wires the worker. These are process-wide
  levels, set on every linked cycle and never lowered; it is kept in the
  cycle rather than at the entry points so that no caller of the worker can
  forget it.
