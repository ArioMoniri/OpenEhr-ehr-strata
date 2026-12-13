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
