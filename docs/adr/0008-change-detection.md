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
  ordering, with idempotent writes, gives the same guarantee for change
  detection: nothing is lost, and a composition can be at two versions in the
  index until the next cycle.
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
  is processed completely. It is logged with its version UID and a reason code
  (the exception's class name) only, and the cycle goes on. It is kept for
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
  400 compositions took about 3 s on the Compose stack;
  `test_a_long_contribution_that_becomes_visible_behind_the_watermark_is_not_lost`
  reproduces the lost-row case of the first amendment: the first cycle
  advances the watermark past the commit time of a contribution that is not
  yet visible, and the next cycle still finds all 400.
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
  per cycle. A failed composition is withdrawn but held in the window, so it
  is not missed. What only a rebuild (drop, init, `run_cycle`) brings back:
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
