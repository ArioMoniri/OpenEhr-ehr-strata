# The flattener (`ehr_strata.canonical`)

Turns one openEHR composition, in canonical JSON as EHRbase returns it, into
one `CanonicalRecord` per ENTRY (OBSERVATION, EVALUATION, INSTRUCTION, ACTION,
ADMIN_ENTRY), however deep the entry sits in SECTIONs. It does no I/O:
fetching the composition, its commit time and its folder paths is the
caller's job. Decisions and their evidence are in ADR-0021.

```python
from ehr_strata.canonical import fetch_entry, flatten, resolve_entry

version = await client.get_version(ehr_id, version_uid)
result = flatten(version.data, ehr_id=ehr_id, time_committed=version.time_committed)
for record in result.records:
    entry = resolve_entry(version.data, record.provenance.entry_path)  # this entry
for diagnostic in result.diagnostics:
    log.warning("flattener: %s", diagnostic.problem)   # never log the composition
```

Later, from a stored record's provenance alone (after checking the record's
tier against the caller's scope, see below):

```python
entry = await fetch_entry(client, stored_record.provenance)
```

## What a record holds

- `provenance.entry_path`: an AQL path from the composition to the entry,
  `/content[<archetype ID>]/items[<archetype ID>]`, with `[<node id>,'<name>']`
  where siblings share a node id and `#<n>` at the end where the path still
  matches more than one entry: the n-th of them **in canonical JSON document
  order**. Read an entry back with `resolve_entry` (or `fetch_entry`), never
  by AQL row position. `SELECT c<aql path> FROM EHR e CONTAINS COMPOSITION c
  WHERE c/uid/value = $uid`, with the part before `#` (`split_entry_path`),
  returns the entry for a path without `#<n>`, and otherwise the entries that
  share the path **in no guaranteed order**: EHRbase 2.40.0 returns repeated
  siblings in PostgreSQL heap order, which after deletes or updates on the
  server is not document order (ADR-0021, amendment of issue 95).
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

## Reading an entry back

`resolve_entry(composition, entry_path)` returns the ENTRY node at a path the
flattener assigned, in the composition's canonical JSON (as `GET` or
`SELECT c` returns it). It lists entries with the flattener's own
enumeration, so it accepts exactly the paths the flattener assigns in that
composition: those of its records and those of entries it reports as
`entry_skipped` in diagnostics. It fails closed: `MalformedEntryPathError` for a path in another form,
`AmbiguousEntryPathError` for a shared path without its `#<n>`,
`EntryNotFoundError` for a path that selects nothing (an ordinal beyond the
entries that share the path, or one where only one entry has it; an ordinal
has at most 18 digits, a longer one is malformed), and
`NotACompositionError`. All are `EntryPathError`, a `ValueError`, with a fixed
text; the path is in the error's `entry_path` attribute. `parse_entry_path`
splits a path into its steps and ordinal; `entry_nodes` lists every entry the
flattener finds with its path. `fetch_entry(client, provenance)` reads the
composition version that `provenance.composition_uid` names through the REST
API and resolves the path in it. An ordinal is a position: in a later version
that reorders entries it names whatever entry stands there now.

**No tier filtering.** `resolve_entry`, `fetch_entry` and `entry_nodes`
return the raw entry from the CDR. They do not look at tiers, and they also
return entries the flattener made no record of, including those it refused
so that Tier 2 fails closed (a subject or entry archetype it cannot read).
Only components allowed to read that EHR's CDR content may call them; a
retrieval surface must check the record's tier and the caller's scope before
it reads an entry back.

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
