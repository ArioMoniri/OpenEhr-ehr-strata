# The flattener (`ehr_strata.canonical`)

Turns one openEHR composition, in canonical JSON as EHRbase returns it, into
one `CanonicalRecord` per ENTRY (OBSERVATION, EVALUATION, INSTRUCTION, ACTION,
ADMIN_ENTRY), however deep the entry sits in SECTIONs. It does no I/O:
fetching the composition, its commit time and its folder paths is the
caller's job. Decisions and their evidence are in ADR-0021.

```python
from ehr_strata.canonical import flatten, split_entry_path

version = await client.get_version(ehr_id, version_uid)
result = flatten(version.data, ehr_id=ehr_id, time_committed=version.time_committed)
for record in result.records:
    aql_path, ordinal = split_entry_path(record.provenance.entry_path)
for diagnostic in result.diagnostics:
    log.warning("flattener: %s", diagnostic.problem)   # never log the composition
```

## What a record holds

- `provenance.entry_path`: an AQL path from the composition to the entry,
  `/content[<archetype ID>]/items[<archetype ID>]`, with `[<node id>,'<name>']`
  where siblings share a node id and `#<n>` at the end where the path still
  matches more than one entry (the n-th in document order).
  `SELECT c<aql path> FROM EHR e CONTAINS COMPOSITION c WHERE c/uid/value = $uid`
  returns the entry, or the candidates in document order.
- `record_id`: `sha256(versioned_object_id + entry_path)`, lower-case hex; the
  same for every version of the composition as long as the entry path is the
  same.
- `codes`, `quantities`, `text_items`: the values of the entry's ELEMENTs,
  read by their `_type` (the table in ADR-0021 says what each data value type
  becomes and what is dropped). Numbers stay numbers; nothing is rounded,
  converted or parsed from text.
- `qualifiers`: the keys the tier rules read, from the places listed in
  `src/ehr_strata/canonical/extraction.yaml`.
- `contained_archetypes`: every archetype ID written inside the entry, found by
  a scan of the whole entry (outside `subject`, `links` and `feeder_audit`)
  that does not depend on the structure the walk reads, so that a subtree the
  walk skips still counts for Tier 2.
- `entry_time`: the earliest event time of an observation, the time of an
  action, the onset of a problem/diagnosis (from the extraction map), else the
  composition's start time. A time without UTC offset takes the offset of the
  composition's start time, or UTC; a partial time its earliest instant. The
  original string is kept as a text item.
- `subject_is_relative` and `relationship` from a PARTY_RELATED subject;
  `links` from the entry and the composition.

What decides Tier 2 fails closed: an entry whose subject is not PARTY_SELF,
PARTY_IDENTIFIED or PARTY_RELATED, or whose archetype is unclear (a node code,
or a node id that differs from `archetype_details`), gives no record.

## Diagnostics

Whatever cannot be read is skipped and reported as a `Diagnostic(path,
problem)`; `flatten` does not raise on any JSON input. The problems are listed
in `ehr_strata.canonical.diagnostics.Problem`. Every object in the content
whose `_type` names an ENTRY class gives either a record or an `entry_skipped`
diagnostic, also when it sits in a part of the content that is not read.

A diagnostic holds no data value: nothing from an ELEMENT's value, a subject
or a link. Its path is built from the composition's structure, though, and
can hold node ids, node names and attribute names, that is any JSON key of a
node that was walked, which in damaged input can be any string. Log the
problem; log the path only where the log may hold what the CDR holds.

## Changing what is read from an archetype

Add an entry to `extraction.yaml` (format and rules in the file's header and
ADR-0021). The walker itself names no archetype and no at-code, and a test
keeps it that way.
