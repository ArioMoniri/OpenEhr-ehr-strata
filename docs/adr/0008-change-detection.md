# ADR-0008: Change detection

## Decision
Poll EHRbase with AQL over VERSION, keep a watermark, and reconcile deletions.

```
SELECT e/ehr_id/value, v/uid/value, v/commit_audit/time_committed/value,
       v/commit_audit/change_type/defining_code/code_string
FROM EHR e CONTAINS VERSION v CONTAINS COMPOSITION c
WHERE v/commit_audit/time_committed/value > $watermark
ORDER BY v/commit_audit/time_committed/value
```

- The worker re-reads from `watermark - overlap` and upserts by versioned
  object ID, so a repeated or late row is harmless.
- **Deletions and reconciliation.** EHRbase AQL sees only latest versions and
  does not read history tables (`ALL_VERSIONS` is rejected), so a deleted
  composition simply stops appearing. A reconciliation pass lists live
  composition UIDs per EHR with AQL and removes index rows whose composition
  is gone. `revision_history` confirms the deletion for the audit log.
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

## Note for the community log
The absence of a standard change feed or event API in openEHR REST is worth a
Discourse thread; every derived index has to solve this.
