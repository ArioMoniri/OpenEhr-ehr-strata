# ADR-0021: The flattener: entry paths, record IDs, data values, times and qualifiers as data

## Problem
The flattener (#16) turns a composition into one `CanonicalRecord` per ENTRY.
The contract (SPEC section 7, ADR-0015) fixes the fields but leaves to this
issue: the form of `entry_path` and how siblings with the same node id are
told apart; how `record_id` is written; what each data value type becomes;
how dates without an offset and partial dates are completed (ADR-0015 rule 1
proposed a rule "to be confirmed in #16"); where the entry time comes from;
how the qualifier keys of ADR-0016 are found without archetype names in code;
how contained archetypes are recognised (ADR-0015 amendment); and what
happens with input that is not what the reference model says.

## Decision

### A pure, generic walker
`ehr_strata.canonical.flatten(composition, *, ehr_id, time_committed,
folder_paths=(), composition_uid=None, extraction=None) -> FlattenResult`.
It does no I/O. The caller fetches the composition (canonical JSON, as
EHRbase returns it), and passes what canonical JSON does not hold: the EHR
ID, the commit time of the version and the folder paths.

The walk follows every attribute whose value is an archetyped node (one with
`archetype_node_id`), whatever its archetype. It knows RM classes, never
archetypes. An ENTRY is a node of `_type` OBSERVATION, EVALUATION,
INSTRUCTION, ACTION or ADMIN_ENTRY in `COMPOSITION.content` or in the `items`
of a SECTION at any depth. Inside an entry the walk descends into HISTORY,
EVENT, POINT_EVENT, INTERVAL_EVENT, the four ITEM_STRUCTUREs, CLUSTER,
ACTIVITY, ISM_TRANSITION and INSTRUCTION_DETAILS, and reads the value of
every ELEMENT. Attributes that are not children (`name`, `subject`, `links`,
`language` and the like) are read where the record needs them and not walked.

EHRbase leaves `_type` out where the RM implies it: the HISTORY of an
observation comes back without it. A node with `archetype_node_id` and no
`_type` is walked; one that also holds a data value in `value` and no `items`
is read as an ELEMENT.

### Diagnostics, not exceptions
`FlattenResult` has the records and a tuple of `Diagnostic(path, problem)`,
with `problem` from a fixed vocabulary (`ehr_strata.canonical.Problem`). A
diagnostic carries no data value: nothing from an ELEMENT's value (text,
codes, numbers, units, times, identifiers), a subject or a link. Its path is
built from the structure of the composition and so can contain what the
input put there: node ids (only those matching the safe node id pattern),
node names in predicates, and attribute names, that is any JSON key of a
node the flattener walked, which in damaged or hostile input can be any
string. The problem can always be logged; the path only where the log may
hold what the CDR holds. The flattener itself logs nothing. Anything it cannot read is skipped and
reported with its path: a node of an unknown RM class or in a place the RM
does not allow (a GENERIC_ENTRY, an ENTRY inside an ENTRY), a node that is not
an object or has no usable node id, a data value of an unknown type or without
what it needs, an unreadable time, a subject that cannot be read, a link without target,
nesting deeper than 64 levels. Every JSON object in the content whose
`_type` names an ENTRY class gives either a record or an `entry_skipped`
diagnostic (invariant I5), including ENTRYs in a part of the content that is
not read (an unknown node, a SECTION too deep, with items that are not a
list or without a usable node id), which an iterative scan finds and
reports; an entry inside an entry is not one of them. A content node whose
`_type` was lost is not an ENTRY and gives `unknown_structure` only. The function does not raise on
any JSON-shaped input; a naive `time_committed` is a caller error and raises
`ValueError`. A property test feeds it random JSON and damaged fixtures and
checks that it never raises and that every record it returns validates
against the contract and survives a JSON round trip.

### Entry paths
An entry path is an AQL path from the composition to the entry, built from
attribute names and node ids:
`/content[openEHR-EHR-SECTION.adhoc.v1]/items[openEHR-EHR-OBSERVATION.blood_pressure.v2]`.

- **Name predicate only where node ids repeat.** If several siblings in one
  attribute share the node id, each of their steps carries the node's name as
  well, in the short form `[node_id,'name']`.
- **Ordinal only where the path is still ambiguous.** If, after that, the
  whole path matches more than one entry of the composition (siblings with
  the same node id and the same name, or such siblings among the ancestors),
  each of those entries gets `#<n>` appended, its 1-based position among them
  in document order: `.../items[...blood_pressure.v2,'Blood pressure']#2`.
  The part before `#` is the AQL path; `split_entry_path` separates them. A
  path always ends in `]` before the suffix, so the suffix cannot be confused
  with a name.
- **An unnamed node among siblings with its node id** gets no usable step: a
  bare `[node_id]` would match all of them. It is reported as
  `unnamed_repeated_node`. An ENTRY is skipped (`entry_skipped`), and a
  SECTION with the ENTRYs in it; a node inside an entry is not read, though
  archetype IDs in it still count (below). An ordinal was considered and
  rejected: the bare path matches the named siblings too, so the n-th row
  would not be the entry. EHRbase requires a name, so only damaged input has
  this.
- **Quoting.** In a name, `\` is written `\\` and `'` is written `\'`.
- Paths of values inside an entry (`Coded.path`, `Quantity.path`) are written
  the same way, relative to the entry and ending in the attribute of the data
  value (`.../items[at0004]/value`, `.../value/symbol`, `.../value/lower`);
  they carry no ordinal and need not be unique (ADR-0017 keys child rows by
  ordinal).

What EHRbase 2.40.0 accepts, checked on the running server on 2026-12-13 and
pinned by `tests/integration/test_flatten_roundtrip.py` where the design
relies on it:

| AQL path predicate | Answer |
|---|---|
| `content[<archetype ID>]` | every matching entry, one row each, in no guaranteed order (heap order, see the amendment) |
| `content[<archetype ID>,'name']` and `content[<archetype ID> and name/value='name']` | the entries with that name |
| `'it\'s'`, `'a\\b'`, `"it's"` | read as the names `it's`, `a\b`, `it's` |
| `'a\b'` (single backslash) | read as an escape; no match, one row with `null` |
| `content[1]`, `content[0]`, `content[<archetype ID>][1]` | 400, the AQL grammar has no position |
| `content[<archetype ID> and uid/value='...']` | 400 "Not implemented: Path predicate" |

That the rows for one path come back in document order without `ORDER BY`
was observed on a fresh server only, and does not hold: see the amendment of
issue 95. The ordinals do not rely on AQL row order.

So there is no AQL predicate that separates two siblings with the same node id
and the same name, which real templates produce (two blood pressure readings
in one composition are both called "Blood pressure"). The ordinal is the
smallest addition that keeps every path in a composition unique, which
`record_id` needs. A query by the AQL path returns all the candidates; which
of them is the n-th is read from canonical JSON only (amendment of issue 95).

**Known limitations.**
- An ordinal is a position. If a new version reorders entries with the same
  path, or inserts one before them, the ordinals, and so the record IDs, move
  to other entries (ADR-0019 describes the same effect for overrides). A test
  pins this.
- The name predicate appears only when a node id repeats. If version 2 adds
  a second sibling with the same node id, the existing entry's path gains
  `,'name'` and its record ID changes; if a repeated entry is renamed, its path
  changes. In both cases the old record is deleted and a new one written,
  which is correct for a derived index but loses an override keyed on the old
  path.
- The entry's `uid`, where a template sets one, would be stabler than either,
  but EHRbase 2.40.0 cannot query by it in a path.
- The example path in ADR-0019 (`/content[...SECTION.adhoc.v1]/items[0]`) is
  not a form the flattener writes; an override must use the path the
  flattener writes, as shown in the record.

### `record_id`
`sha256(versioned_object_id + entry_path)` as 64 lower-case hexadecimal
digits, where `versioned_object_id` is the UUID part of the composition UID in
lower case, without `::system::version`, the two strings joined with no
separator and encoded as UTF-8 (`record_id_for`). It is the encoding
`tests/support/index_examples.py` already assumed. ADR-0015 point 9 said the
contract would check only non-emptiness until this was settled; tightening
that check (`^[0-9a-f]{64}$`) is a contract change and is left to its own
pull request.

### Data values
The flattener reads the `_type` written in the JSON, never the template
(EHRbase stores a DV_QUANTITY where the template wants a DV_TEXT,
`docs/openehr-client.md`). Only the value of an ELEMENT is read; RM
attributes that hold data values (event `time`, `math_function`, `width`,
`ism_transition`, `null_flavour`, `setting`) are not values of the entry.

| Data value | Becomes | Dropped |
|---|---|---|
| DV_QUANTITY | `Quantity(magnitude, units)`, the element's coded name as `code` | precision, accuracy, magnitude status, normal status, normal and other reference ranges |
| DV_COUNT | `Quantity(magnitude, units="")` | normal range |
| DV_PROPORTION, percent (type 2, denominator 100) | `Quantity(numerator, units="%")` | precision |
| DV_PROPORTION, other kinds (ratio 0, unitary 1, fraction 3, integer fraction 4) | text item `"<numerator>/<denominator>"` | the numbers as numbers: a ratio is not divided. A unitary proportion (denominator 1) is a number in all but form; a later decision could keep it as a `Quantity` |
| DV_ORDINAL, DV_SCALE | `Coded` from `symbol`, and `Quantity(value, units="", code=symbol)` | normal range |
| DV_CODED_TEXT | `Coded(terminology, code, display=value)`; each `mappings` target a further `Coded` with `display=None` | match, purpose |
| DV_TEXT | text item `(element name, value)`; mappings as above | formatting, hyperlink, language |
| DV_PARAGRAPH | one text item per DV_TEXT in it | |
| DV_DATE_TIME, DV_DATE, DV_TIME | text item with the value as written | as a number |
| DV_DURATION | text item with the ISO 8601 duration as written | as a number: a month has no fixed length, so it is not converted to seconds |
| DV_BOOLEAN | text item `"true"` or `"false"` | |
| DV_IDENTIFIER | text item with `id` | issuer, assigner, type |
| DV_URI, DV_EHR_URI, DV_PARSABLE | text item with the value | formalism |
| DV_MULTIMEDIA | text item with `uri` if present | inline data, media type, size, alternate text |
| DV_STATE | `Coded` from `value` | `is_terminal` |
| DV_INTERVAL (also `DV_INTERVAL<T>`) | each bound as what its type becomes, at `.../value/lower` and `.../value/upper` | whether bounds are included, unboundedness |

Numbers are never converted from strings, booleans are not numbers, NaN and
the infinities are refused, and an integer is turned into a float only if the
float holds it exactly (up to 2^53); anything else is `malformed_data_value`.
Magnitudes are not rounded to their precision and units are kept verbatim.
DV_QUANTITY without units, DV_ORDINAL without integer value, DV_CODED_TEXT
without terminology or code, a percent with another denominator than 100:
all `malformed_data_value`, as EHRbase itself refuses most of them.

### Dates and times
ADR-0015 rule 1 is confirmed, with two details:
- A value without a UTC offset takes the offset of the composition context's
  `start_time` if that states one, otherwise UTC. A start time without offset
  is itself taken as UTC.
- A partial value names its earliest instant. A value without seconds counts
  as partial. A fraction finer than a microsecond is cut to microseconds.
- The original string is kept. For an ELEMENT it is always a text item. When
  the entry time or the composition start is an RM attribute that had to be
  completed, the record gets a text item `("entry_time", <string>)` or
  `("composition_start", <string>)`. EHRbase's own example compositions have
  start and event times without offset (`2022-02-03T04:05:06.0`), so this is
  the normal case, not an edge case.

### Entry time
SPEC section 6: observation event time, evaluation onset, instruction or
action time, else composition start.
- OBSERVATION: the earliest event `time`; without events, the HISTORY
  `origin`.
- ACTION: its `time`.
- EVALUATION: no RM attribute holds an onset. The archetype says where it is,
  so the extraction map lists it: `EVALUATION.problem_diagnosis.v1`
  `/data[at0001]/items[at0077]` (Date/time of onset). Other evaluations fall
  back.
- INSTRUCTION and ADMIN_ENTRY: the RM gives an INSTRUCTION no time of its
  own (`expiry_time` is when it lapses, activity `timing` is a DV_PARSABLE
  schedule), and an ADMIN_ENTRY none at all. They fall back.
- The fallback is the composition's start time, or no entry time.

### Qualifiers and other archetype-specific reading: data
`src/ehr_strata/canonical/extraction.yaml` (shipped in the package) lists
every place the flattener reads by archetype:

- `qualifiers`: key, archetype, path, value. An entry gets the key when it
  contains an ELEMENT at `path` below a node of `archetype`, the entry itself
  or a cluster at any depth. The path is relative to that archetype root,
  with node ids only. `code` keeps the at-code of a DV_CODED_TEXT in
  terminology `local`; `text` keeps the value of a DV_DATE_TIME, DV_DATE or
  DV_TEXT as written. Anything else at the path gives no key, and a key is
  never empty (ADR-0016). A DV_TEXT course label (the archetype allows free
  text there) therefore sets no `course_label`; its text is still a text item.
- `entry_time`: archetype and path, as above.

The shipped file holds the five keys of ADR-0016 (`course_label`, `active`,
`episodicity`, `diagnostic_status` from `CLUSTER.problem_qualifier.v2`
at0077, at0003, at0001, at0004; `resolution_date` from
`EVALUATION.problem_diagnosis.v1` at0030) and the onset of
`problem_diagnosis`. Archetype IDs are matched exactly: a specialisation or
another version is not read until it is added. A loader validates the file
(format 1, closed keys, well-formed archetype IDs and node-id paths, no element
listed twice) and reports every problem at once; it reads YAML with the safe
loader of the rule file. A test checks that the walker's modules contain no
archetype ID and no at-code, and that every qualifier the rule file reads is
in the map.

When one entry has two different values for a key (two qualifier clusters),
the first in document order is kept and `conflicting_qualifier` is reported.

### Contained archetypes, and failing closed for Tier 2
Rule 6 depends on three things the flattener reads: the entry's archetype
(family history), the archetypes inside it (a genomic variant cluster), and
the subject (a relative). Damaged input must never turn a hereditary entry
into a Tier 0 or Tier 1 record, so each of the three fails closed.

- **Contained archetypes** are collected by a scan of the whole entry that
  does not depend on the structure the walk understands. It visits every
  JSON value below the entry, iteratively and without a depth limit, except
  under `subject`, `links` and `feeder_audit`, and takes every
  `archetype_node_id` that is not an at-code or id-code and every
  `archetype_details/archetype_id/value`. A cluster the walk skips (an
  unknown or non-string `_type`, no node id, under a wrapper of unknown type,
  deeper than 64 levels, an unnamed repeated sibling) still counts. An ID
  with white space around it is trimmed and reported as
  `untrimmed_archetype_id`. The scan visits at most 100 000 values
  (`MAX_ENTRY_NODES`); an entry beyond that is skipped (`too_large`). Both
  IDs of a node are written when both are present. ADR-0015 proposed
  `archetype_details` alone; the union is used because a composition built
  by hand or by a FLAT conversion may carry only one of the two. What the
  scan cannot see is a cluster whose every archetype marker is gone, which
  is indistinguishable from an unarchetyped one; and an ID in other letter
  case, which is a different string to the rules.
- **The entry's archetype**: an entry whose `archetype_node_id` is a node
  code, or differs from `archetype_details/archetype_id/value` when that
  attribute is present, is skipped (`inconsistent_entry_archetype`).
- **The subject**: see below.

A property test damages hereditary fixtures at random (keys deleted, renamed
or given junk values, strings padded, nodes wrapped in unknown nodes or
nested past the depth limit) and checks, through the shipped tier rules,
that every record is Tier 2 only while a hereditary marker survives, and
that an entry without a record is reported as `entry_skipped`. EHRbase was seen to keep `archetype_details` on entries; for
clusters it could not be checked here, because the only template on the
server has no slot (a cluster there is refused, 422 "not in template").

### Subject, links, composition facts
- `subject_is_relative` is true when `subject._type` is `PARTY_RELATED`;
  `relationship` is its `relationship` as a `Coded` (path
  `/subject/relationship`). PARTY_SELF and PARTY_IDENTIFIED are not
  relatives. A subject that is missing, not an object, or without a `_type`
  among those three (`party_related` in lower case included) may be a
  relative, so the entry gives no record: `unknown_subject`, then
  `entry_skipped`. The RM requires a subject and EHRbase refuses an entry
  without one (422 "Attribute subject of class OBSERVATION does not match
  existence 1..1", seen on 2026-12-13), so only a damaged document has this.
  A PARTY_RELATED subject without a readable `relationship` is still a
  relative. A PARTY_RELATED subject needs a
  name or an identifier to be accepted by EHRbase; the round-trip test stores
  one and reads it back.
- `links`: the entry's LINKs, then the composition's. A link without target
  is reported and skipped.
- `composition_category` from the code of `category` in terminology
  `openehr`: 431 persistent, 433 event, 451 episodic. The text is not used.
  Without a category, a valid UID or a template ID no record can be built;
  each entry is reported as `entry_skipped`.
- `name` is the entry's name, or its archetype ID if it has none.

## Contract gaps (not changed here)
- SPEC section 5 says RM `other_participations` are kept. `CanonicalRecord`
  has no field for them; they are not read.
- The careflow step and state of an ACTION (`ism_transition`) have no field.
  They are RM attributes, not ELEMENT values; as codes they would join every
  action in the same state by a `shared_code` edge.
- Everything in the "Dropped" column above.

## Alternatives
- **A positional index in the path** (`items[0]`, the form of the ADR-0019
  example). Not AQL for EHRbase 2.40.0 (400), so the path would not resolve.
- **Always a name predicate on entries.** Paths would not change when a
  sibling is added, but would change with every renamed entry, and would be
  longer everywhere. Rejected in favour of the rule above, as asked by the
  issue.
- **The entry `uid` as predicate.** Not implemented by EHRbase 2.40.0, and
  not set by every builder.
- **Raise on malformed input.** One damaged entry would stop a rebuild of a
  whole EHR; the diagnostics keep it visible instead.
- **Walk by the template (web template) instead of by `_type`.** It would
  miss exactly the wrong-type values EHRbase lets through, and it would need
  I/O.
- **Qualifier sources in code, keyed on archetype names.** Rejected: rules
  and their inputs are data.

## Evidence
- EHRbase 2.40.0 from the Compose stack, 2026-12-13: the predicate table
  above, the example composition of `minimal_observation.en.v1`
  (HISTORY without `_type`, times without offset), the refusal of a cluster
  outside the template, and that an AQL query by entry path returns the
  entry equal to the one in the fetched composition (narrowed by the
  amendment of issue 95: for a path without `#<n>`).
- openEHR CKM mirror, commit `1801d13` (2026-12-10): every archetype ID,
  node id and at-code in `extraction.yaml` and in the unit fixtures
  (`CLUSTER.problem_qualifier.v2`, `EVALUATION.problem_diagnosis.v1`,
  `OBSERVATION.blood_pressure.v2`, `OBSERVATION.laboratory_test_result.v1`,
  `CLUSTER.laboratory_test_analyte.v1`, `CLUSTER.genomic_variant_result.v1`,
  `INSTRUCTION.medication_order.v3`, `ACTION.medication.v1`,
  `ADMIN_ENTRY.translation_requirements.v1`, `EVALUATION.family_history.v2`,
  `OBSERVATION.glasgow_coma_scale.v1`, `SECTION.adhoc.v1`,
  `COMPOSITION.encounter.v1`, `COMPOSITION.health_summary.v1`).
- openEHR `specifications-RM`, commit `86bdc8c` (2026-11-06),
  `docs/UML/classes/org.openehr.rm.data_types.proportion_kind.adoc`:
  pk_ratio 0, pk_unitary 1, pk_percent 2, pk_fraction 3, pk_integer_fraction 4; and
  `...dv_proportion.adoc`: `type = pk_percent implies denominator = 100`.
- openEHR `specifications-TERM`, commit `fa5f6e7` (2026-11-01),
  `computable/XML/en/openehr_terminology.xml`: composition category 431, 433,
  451; subject relationship 10 mother; instruction state 529 scheduled;
  setting 238 other care; null flavour 253 unknown.

## Consequences
- The ingestion worker fetches each composition, its commit time and its
  folder paths, calls `flatten`, and passes the diagnostics to the unassigned
  report.
- Once the project's templates are on the server (#5), the round trip must be
  repeated with them: entries in SECTIONs, clusters in slots
  (`contained_archetypes`, `archetype_details` kept or not), the problem
  qualifier keys, INSTRUCTION, EVALUATION, ACTION and ADMIN_ENTRY entries,
  and repeated entries with the same name inside a section. Until then those
  are tested on hand-built fixtures only; on the server only OBSERVATIONs in
  `content` are.
- A new archetype-specific reading is a line in `extraction.yaml`, not code.


## Amendment of 2026-12-13: `#<n>` is a position in canonical JSON, not an AQL row (#95)

### Problem
The decision above read the ordinal as "the n-th row" of an AQL query by the
AQL part of the path, on the observation that EHRbase 2.40.0 returned those
rows in document order. That observation was made on a server where nothing
had been deleted or updated. It does not hold in general.

EHRbase 2.40.0 stores each node of a composition as a row of `ehr.comp_data`
(`vo_id`, `num` in document order, `parent_num`, `entity_concept`,
`entity_name`, `entity_idx`, `data`, ...). The SQL it generates for
`SELECT c/content[<archetype ID>,'<name>'] ... WHERE c/uid/value = $uid` has
no `ORDER BY`; the plan reads the index `comp_data_path_idx (vo_id,
parent_num, entity_concept)`, on which repeated siblings tie, so their rows
come back in heap (`ctid`) order. A composition whose rows were partly
written into space freed by earlier deletes or updates (once VACUUM has
recorded it in the free space map) comes back out of document order.
Canonical JSON from `GET` (and `SELECT c`) is rebuilt in `num` order and is
in document order.

### Decision
1. **`#<n>` is defined and resolved only against canonical JSON document
   order**: the n-th entry, in the order of the composition's canonical JSON,
   among the entries that share the AQL part of the path. Never the n-th AQL
   row. The path format and the record contract do not change; the flattener
   already counted in canonical JSON.
2. **One supported way to read an entry back**:
   `ehr_strata.canonical.resolve_entry(composition, entry_path)` on the
   composition in canonical JSON, or `fetch_entry(client, provenance)`, which
   fetches the version `composition_uid` names through the REST API and
   resolves in it. The resolver enumerates entries with the flattener's own
   enumeration (`_enumerate` in `flatten.py`, which `flatten` uses too), so
   a path it accepts is one the flattener assigns, to a record or to an
   entry it reports as `entry_skipped`, and the two cannot drift. It fails
   closed, with named errors (`EntryPathError` and its subclasses, all
   `ValueError`):
   - `MalformedEntryPathError`: not in the form the flattener writes
     (`/content[...]` then `/items[...]` steps, safe node ids, names in single
     quotes with `\\` and `\'` as the only escapes, `#` and a positive integer
     of at most 18 digits without leading zeros, so that it fits in 64 bits
     and never meets Python's limit on integer strings; nothing trimmed);
   - `AmbiguousEntryPathError`: a path without `#<n>` that several entries
     share;
   - `EntryNotFoundError`: no entry has the path, the ordinal is beyond the
     entries that share it, or the path carries an ordinal where one entry
     alone has it; also a path in another form than the flattener's that AQL
     would match (a name predicate where none is needed);
   - `NotACompositionError`: the document is not a COMPOSITION.

   It never returns "the nearest" entry. Error texts are fixed phrases; the
   path is an attribute.

   **No tier filtering.** The resolver returns the raw entry from the CDR.
   It does not look at tiers and also returns entries the flattener made no
   record of, including those refused so that Tier 2 fails closed (a subject
   or an entry archetype that cannot be read). This is a decision, pinned by
   a unit test: the resolver reads CDR content, and the tier decision belongs
   to the record. Only components allowed to read that EHR's CDR content may
   call it; a retrieval surface must check the record's tier and the caller's
   scope before reading an entry back. A mode that returns only entries with
   a record is not part of this amendment.
3. **What AQL is held to.** The claim that a record's path "reads back
   through AQL" is narrowed:
   - a path **without `#<n>`** selects exactly one row, the entry;
   - for a path **with `#<n>`**, the AQL part selects exactly the set of
     entries that share it, the entry among them, **in no guaranteed order**.
     Which row is the entry cannot be told from AQL; resolve it in canonical
     JSON. The round-trip test checks the set as a multiset and the entry by
     the resolver.

   No AQL feature of EHRbase 2.40.0 gives document order for repeated
   siblings (checked on the Compose stack, 2026-12-13):
   - the grammar has no position predicate (`content[1]` and
     `content[X][1]` are 400, decision above);
   - no RM attribute holds a sibling's position; ordering by name, event
     time or `o/uid/value` keeps the heap order of the ties;
   - `ORDER BY o` on a `CONTAINS` variable is 400 ("identified path for type
     OBSERVATION is missing");
   - `ORDER BY c/content[<archetype ID>,'<name>']` is accepted and sorts by
     the aggregated internal rows of each entry, first by their `entity_idx`
     string (`c0.`, `c1.`, ...) in byte order. That is document order for up
     to ten entries in `content` and not beyond: with twelve it gives
     positions 1, 2, 11, 12, 3, ..., 10 (pinned by
     `test_aql_order_by_an_entry_path_is_not_document_order`). The order of
     the rows inside the aggregate is itself unspecified, and the behaviour
     is not openEHR AQL but an artefact of EHRbase's SQL; it is not used;
   - `LIMIT 1 OFFSET <n-1>` takes the n-th row of the heap order.

   `SELECT c` (the whole composition) does come back in document order,
   equal to `GET`; resolving in it is the same as resolving in `GET`'s answer.
4. **Out-of-order case in the integration suite: documented, not
   reproduced.** Where a row lands depends on the free space map, which only
   VACUUM fills (autovacuum, server-wide, on its own schedule); neither the
   REST API nor AQL can trigger it or show where a row lies, and the tests
   read EHRbase through the API only. A test that waited for it would be
   flaky in the other direction. The deterministic `ORDER BY` case is pinned
   instead, and the round-trip test no longer depends on row order.

### Evidence
- The review of #23 (recorded in issue 95): after creating and deleting
  mixed-size compositions and a VACUUM, 1 of 100 and 1 of 300 fresh 8-entry
  compositions returned `c/content[OBS,'Minimal']` rows out of order, the
  same wrong order on every query; GET was in document order; in the
  database, 2 of 4,979 compositions had sibling groups out of heap order.
- Reproduced for issue 95 on a fresh Compose stack (EHRbase 2.40.0,
  PostgreSQL 16.16), with `minimal_observation.en.v1` and synthetic markers,
  without a manual VACUUM (autovacuum ran once): 200 compositions of 1 to 20
  entries of up to 3,000 characters, half deleted, then 100 fresh
  compositions with eight `Minimal` siblings; twice. 4 of 100 and 4 of 100
  returned rows out of document order (for example positions 8, 1, 2, ..., 7
  and 1, 2, 3, 8, 4, ..., 7), stable over repeated queries; GET and
  `SELECT c` were in order for all 200. Further runs that waited for
  autovacuum before writing gave 0 of 150, 0 of 150 and 1 of 150: the rate
  depends on how the free space is laid out. A one-off diagnostic query on
  the database (not used by any test) showed the mechanism for the first
  case: seven entry rows on page 703/704 in `num` order and the eighth
  (`num` 37, `entity_idx` `c7.`) at `ctid (308,18)`; and 43 of 390
  compositions with repeated siblings had a group whose heap order differed
  from `num` order. The generated SQL was read from the PostgreSQL log with
  `log_min_duration_statement = 0`, set for the diagnostic and reset.

### Consequences
- Anything that reads an entry back by its path (retrieval provenance,
  overrides, relative links, LINK and tag targets, the flat AQL baseline of
  #36) must use `resolve_entry`/`fetch_entry` or compare paths as the
  flattener writes them; it must not pick an AQL row by position.
- A flat AQL baseline can carry the composition UID from the query, but not a
  `#<n>` from its row order: it has to fetch the composition (or `SELECT c`)
  and take the path from the flattener, or report the AQL part of the path
  with no ordinal and say that it names a set.
- The ordinal stays a position, with the known limitations above.
- Re-check on every EHRbase upgrade whether the generated SQL orders rows;
  `test_aql_order_by_an_entry_path_is_not_document_order` fails if the
  `ORDER BY` behaviour changes.

## Amendment of 2026-12-14: sibling-dependent paths are an accepted residual (#105)

### Problem
Found in the review of #36 (PR #104). Because a step carries a name
predicate, and an entry a `#<n>` ordinal, only when a sibling of the same
node id exists, the path of a visible entry depends on its siblings. On
EHRbase 2.40.0 a caller scoped to Tiers {0, 1} got
`/content[...minimal.v1]` for the patient's own entry when the composition
had no other entry of that archetype, and
`/content[...minimal.v1,'SYNTHETIC alpha self']` when a relative's (Tier 2)
entry of the same archetype sat beside it; the items were otherwise
identical. The same holds for ordinals (an ordinal at all, or a gap in
them). So the `entry_path` and `record_id` of a Tier 0 or Tier 1 record can
tell a reader without the Tier 2 scope that the composition holds another
entry of that archetype which they cannot see, and an ordinal how many such
hidden entries precede it. They reveal no content.

### Decision
Decided by the project owner on 2026-12-14: accepted and documented as a
residual. Paths stay as defined above; record IDs, overrides (ADR-0019 keys)
and link targets do not change. The exposure is stated in SPEC section 8
(roles and tier access) and must be listed in the threat notes of the
evaluation protocol (#46). The alternative, always writing the name
predicate and ordinal so that a path does not depend on its siblings, would
change every record ID and is revisited only if a deployment needs it.

### Consequences
- Invariant I4 holds for content: no Tier 2 value is readable without the
  Tier 2 scope. It does not hide that a same-archetype sibling exists.
- No SPEC section 7 contract changes.

## Status
Proposed.
