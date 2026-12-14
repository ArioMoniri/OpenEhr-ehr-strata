# ADR-0020: Link source contract: pure sources over given records, both directions for symmetric edges, hereditary edges in Tier 2, nothing of Tier 2 in other edges

## Problem
SPEC section 7 gives `LinkSource` a `name` and one method,
`propose(records, assignments) -> Iterable[Edge]`, and says nothing more.
Issues #28, #29 and #30 implement nine edge types against it and #31 runs
them all during ingestion, so five things had to be settled first: what a
source may read, what it is given, what an edge it returns must satisfy,
which way an edge points, and how Tier 2 stays apart (project rule 6).
`Edge` and `EdgeType` were already defined in `contracts/index.py` with #20
(ADR-0017), which also showed that `Edge` rejects an empty `source` and an
empty `evidence` map.

## Decision

### The Protocol is the spec's, unchanged
`LinkSource` in `ehr_strata.contracts.links` has exactly `name: str` and a
synchronous `propose(records: Sequence[CanonicalRecord], assignments:
Mapping[str, TierAssignment]) -> Iterable[Edge]`. `Edge` and `EdgeType` are
imported from the index contract, not defined again. `Edge` is not changed:
what issue #27 asks of it (a source, non-empty evidence) it already enforces,
and the contract test pins that.

### Sources are pure; data from EHRbase is given at construction
`propose` is a function of its arguments and of what the source was
constructed with. It does no I/O apart from logging, and changes neither
argument. A source that needs more than the records gets it when it is
built: the variant catalogue (#30), a list of codes too common to link (#28),
the ITEM_TAGs of the compositions (#29), read beforehand by the caller
through the openEHR client. The tag source is built once per batch of
records, with the tags of that batch's compositions; with tags disabled it is
built with none and proposes nothing. Configuration given at construction is
under the same Tier 2 rule as evidence (below): a list of common codes
computed from cohort frequencies, for example, must not count Tier 2
records.

The canonical record already carries what most sources read: `codes`,
`links` (RM LINK, for `rm_link`), `folder_paths` (for `same_folder`),
`provenance.composition_uid` (for `same_composition`), `subject_is_relative`
and `relationship` (for the hereditary edges). FOLDERs need no client call:
the flattener fills `folder_paths` from the directory, so #29 needs the
client only for ITEM_TAGs. ADR-0017 stores the whole record in every row, so
every edge except `item_tag` can be recomputed from the index without the
CDR; `item_tag` edges need the tags read again.

### What a source is given
- The records the caller chooses to link together, with distinct record IDs,
  and exactly one assignment per record, keyed by `record_id`. The records
  may come from several EHRs: a family is several EHRs (ADR-0012), and an
  edge may cross them (ADR-0017). Which records are given together is the
  caller's choice (#31); limiting what a reader may follow is the
  retriever's.
- The assignments, because two sources link only across tiers
  (`shared_code`, `same_composition`) and every source must know which
  records are stored at all.
- **Assumption: a record in Tier 2 is in Tier 2 only.** The tier engine
  refuses a rule file in which a Tier 2 record could reach another tier
  (ADR-0016), and an override pins Tier 2 only alone (ADR-0019). The
  statement "edges with an end in Tier 2 go to `tier2.edges`" rests on it: a
  record in {0, 2} would give its edges a (0, 0) row in `public.edges`. The
  suite's `LinkExample` refuses such an assignment.
- An RM LINK whose target is not among the given records yields no edge;
  #28 logs each target it drops, so a link that points outside the batch is
  visible rather than lost silently.

### What every edge satisfies
- `edge.source == name`.
- Both ends are records that were given and are assigned to at least one
  tier. So every edge leads, through its ends' provenance, to two
  composition UIDs and entry paths (project rule 2, invariant I2), and the
  store, which refuses an edge to a record it holds in no tier, can place it.
- No edge from a record to itself; no edge proposed twice (identity is
  everything but the weight, as in the store); every evidence key and value
  is non-blank. Evidence names where the relation comes from (a code, a
  LINK's meaning and type, a folder path, a tag, a catalogue row), never a
  cause (#30).
- The same input gives the same edges, whatever the order of the records and
  of the mapping. The order of the returned edges means nothing.

### Direction
`neighbours` follows an edge from source to destination only. The four types
that state a relation without a direction, `shared_code`,
`same_composition`, `same_folder` and `item_tag`, are proposed in both
directions with the same evidence and weight; the contract lists them as
`SYMMETRIC_EDGE_TYPES`. The other five, `DIRECTED_EDGE_TYPES`, are proposed
in the direction their name gives; `rm_link` goes from the record that
carries the LINK to its target. The two constants partition `EdgeType`, and
a contract test says so, so a new edge type cannot be added without deciding
which it is.

Both directions mean double counting downstream: when both ends of a
symmetric edge are seeds of a retrieval, `neighbours` returns the edge
twice, and several sources may link one pair (a shared code and the same
composition). Retriever scoring (#33, #37) counts one relation between two
records once, however many edges carry it.

### Tier 2
Evidence and weight come from the edge's two ends and the source's
configuration only. The conformance suite checks the consequence that can be
checked from outside: the edges with no end in Tier 2 are the same whether
or not the Tier 2 records are given. Those are the edges stored in
`public.edges`, which a reader without the Tier 2 scope can read, so nothing
of a Tier 2 record reaches them (invariant I4). Edges with an end in Tier 2
are recognised by that end's assignment; the store keeps them in
`tier2.edges` (ADR-0017).

**Hereditary edges have an end in Tier 2.** `HEREDITARY_EDGE_TYPES` is all
four hereditary types, and every edge of one of them must have an end
assigned to Tier 2:

- `patient_to_relative`: ADR-0012 says these edges exist only in the Tier 2
  index. The store puts an edge there only when an end is in Tier 2, so the
  source must link the Tier 2 side (the family history entry, or the
  relative's Tier 2 record), never two records outside Tier 2.
- `condition_to_family_history`: the destination is a family history entry,
  which SPEC section 6 puts in Tier 2.
- `condition_to_variant` and `drug_to_variant`: the destination is a genomic
  variant result (a pharmacogenomic one for the drug), which SPEC section 6
  puts in Tier 2.

So a hereditary edge between, say, a Tier 0 and a Tier 1 record is a bug in
the source, not an edge to store in `public.edges`; the suite checks this. The contract adds no Tier 2 flag to `Edge`: the
store places edges by the tiers of their ends at the time they are written,
and a flag could disagree with those.

### The conformance suite
`tests/support/link_source_suite.py` holds `LinkSourceSuite`, to be
subclassed with two fixtures (`source`, `example`) as
`IndexStoreSuite` is, and one `check_*` function per obligation. It checks
the members, that the example is not vacuous, every property of an edge
listed above, both directions of symmetric types, that hereditary edges have
an end in Tier 2, an empty input, repeated calls, five shuffles and the
reversal of the input, then the same orders of the mapping alone (so a
source that pairs records with assignments by position fails), that the
input is not changed, that unassigned copies of every record (each in a
composition of its own) get no edge, and the Tier 2 property.

The Tier 2 check needs an example with a Tier 2 record and, unless the
source proposes only hereditary edges, an edge with no end in Tier 2; it
fails otherwise, because comparing an input with itself proves nothing. A
hereditary source has no edge outside Tier 2 by the rule above; for it the
check says that no edge remains once the Tier 2 records are left out.

The contract test runs the suite against a fake shared-code source and
against sources that each break one rule, and each is caught by the check
meant for it.

What the suite cannot check, and #28 to #30 must test themselves:
- that `propose` does no I/O;
- that evidence and weight come only from the two ends and the source's
  configuration;
- that names are distinct between sources (#31 can check the set it runs);
- that directed types are proposed one way only: two records may
  legitimately link to each other, so a reverse edge is not a fault in
  itself;
- that evidence states where a relation comes from, never a cause;
- the Tier 2 property beyond the example given;
- that configuration given at construction (such as a common-code list from
  cohort frequencies) is not derived from Tier 2 records.

A gotcha for implementers: `edge.model_copy(update={"evidence": ...})` skips
the validator that freezes the evidence map, so the copy holds a plain,
mutable `dict`. Build a new `Edge(...)` instead.

## Alternatives
- **An async `propose` that may query EHRbase.** Would let the folder and tag
  sources read the CDR themselves. Rejected: it changes the spec's signature,
  makes every source depend on a running CDR in its unit tests, and makes
  determinism depend on the CDR's state at call time. Reading the data first
  costs the caller one call per EHR.
- **`propose` per composition or per EHR.** Per composition cannot see
  `shared_code` or `same_folder`; per EHR cannot see `patient_to_relative`,
  whose ends are in two EHRs. A sequence of records the caller chooses covers
  both.
- **Letting the builder drop edges to unassigned records.** Every source
  already reads the assignments, and an edge dropped later hides a bug in
  the source, the reason ADR-0017 refuses dangling edges in the store.
- **One edge per symmetric relation, followed both ways by the store.**
  Would change `neighbours`, a contract of ADR-0017, and the store would
  need to know which types are symmetric.
- **A tier field on `Edge`.** Rejected above: the store derives it.
- **Tightening `Edge` to refuse blank evidence keys and values.** A change of
  the index contract and of what the store accepts; the obligation is put on
  the sources, where the suite checks it, instead.

## Consequences
- #28, #29 and #30 subclass `LinkSourceSuite` in their unit tests with an
  example that has records in Tier 2 and in several tiers.
- #29 reads ITEM_TAGs through the openEHR client before it builds the tag
  source, once per batch; FOLDER membership comes from `folder_paths`, and
  its integration test uses the directory API to check that path end to end.
- #28 logs RM LINK targets it drops because they are not among the given
  records.
- #31 chooses which records are proposed together (an EHR, or a family for
  the hereditary sources), deduplicates the edges of all sources and calls
  `replace_edges(ehr_id, ...)`. For an edge whose ends are in two EHRs it
  decides which EHR's call carries it, and uses the same rule on every
  rebuild.
- Retrieval (#33, #37) counts one relation between two records once.
- The golden `expected_edges.yaml` files (#9) list both directions of every
  symmetric edge.
- `ehr_strata.contracts` exports `LinkSource`, `SYMMETRIC_EDGE_TYPES`,
  `DIRECTED_EDGE_TYPES` and `HEREDITARY_EDGE_TYPES`.

## Amendment of 2026-12-13: conventions of the context sources (#29)

Issue #29 implements `same_composition`, `same_folder` and `item_tag`
(`ehr_strata.links.context`, `.folder`, `.item_tag`). Nothing before it
fixed the following; they are now part of this contract, and #13 (loader)
and #31 (link builder wiring) must follow them.

**Folder paths.** `CanonicalRecord.folder_paths` holds, for the
composition, the path of every FOLDER of its EHR's directory whose `items`
reference it: the names of the nested folders below the root joined by `/`,
the form `OpenEhrClient.get_directory(path=)` takes. The root is not listed;
a composition filed only in the root has no folder path. Sorted, distinct.
EHRbase 2.40.0 accepts a folder name that holds `/` (a root folder named
`episodes/e2` beside `episodes` > `e2`, checked on the stack), which would
give two unrelated folders one path; such a folder is left out together with
its sub-folders, and a warning without names says how many were.
`ehr_strata.links.folder.folder_paths_by_composition` computes the paths
from a directory read through the client; #31 passes its result to the
flattener as `folder_paths`. Two sibling folders cannot share a name:
EHRbase 2.40.0 refuses a duplicate sibling name with 400 ("Duplicate folder
name") on create and on update of the directory, below the root and in it,
and also in a CONTRIBUTION that carries the directory (checked on the stack;
`tests/integration/test_folder_links.py` pins create and update). Names that
differ only in case or by a trailing space are accepted and give different
paths. So, apart from names with `/`, a folder path names one folder.

**Episode folders.** An episode FOLDER is a direct sub-folder of the folder
path given as `episode_parent` when `SameFolderSource` is built
(configuration, no default; `""` makes the root's sub-folders the
episodes). A composition filed in an episode folder or in any folder below
it belongs to that episode. Neither the root nor `episode_parent` itself is
an episode. #13 files event compositions into such folders (SPEC section 5)
and #31 passes the same `episode_parent`. Only compositions of one EHR are
linked, whatever their tiers; entries of one composition are left to
`same_composition`.

**"Only across tiers".** For `same_composition` (and `shared_code`, #28),
two entries are linked only when their two sets of tiers differ: `{0, 1}`
and `{1}` are linked, two entries in `{0, 1}` are not. This is the rule of
the contract's fake source in `tests/support/fake_link_source.py`.

**Public evidence.** Folder names and tag keys and values are copied
verbatim into the evidence of edges, and an edge with no end in Tier 2 is
stored in `public.edges`, which a reader without the Tier 2 scope can read.
So folder names and tags must not encode hereditary information (a
relative, a variant, a family history). A tag on the composition (no
`target_path`) belongs to the composition, not to a tier: it applies to
every entry of the composition, Tier 2 entries and others alike, and links
the others in public edges.

**Tag target paths.** `target_path` is compared as a literal string with
the record's `entry_path`: the tag applies to the entry whose path equals it
or is followed in it by `/`. EHRbase 2.40.0 stores the path verbatim (a
trailing space is kept) and checks only its syntax, not that it exists in
the composition (checked on the stack: `/context` and paths below the entry
are stored; `/`, `not a path` and any path with the flattener's `#<n>`
ordinal are refused with 422). So a tag cannot address an entry whose
flattener path carries `#<n>` (a repeated entry, ADR-0021); such entries
are reached only by a composition-level tag. This is a known limit, left for
a follow-up issue.

**Size of a group.** Each source links every pair in a group (a
composition, an episode, a tag), so the edges grow with the square of the
group. Measured on the review: 1,000 entries in one folder give 999,000
edges and about 1.4 GB at the peak in Python; 3,000 would give about 9
million and some 12 GB. This is a known limit, left for a follow-up issue
(a cap per group, or one edge to a group node, are the candidates); #31
must not give a source a batch with groups of that size until then.

## Amendment of 2026-12-13: conventions of the RM LINK and shared-code sources (#28)

Issue #28 implements `rm_link` and `shared_code`
(`ehr_strata.links.rm_link`, `.shared_code`). These conventions are now part
of this contract; #9, #12 and #13 (generators and loader) and #31 (wiring)
must follow them.

**LINK targets.** Three forms of the EHR URIs of the openEHR Architecture
Overview (BASE, section 11.3) are read, and nothing else: the two absolute
forms `ehr:/<ehr_id>/compositions/<locator><path>` and
`ehr://<system_id>/<ehr_id>/compositions/<locator><path>`, and the relative
form `ehr:compositions/<locator><path>` (section 11.3.1.4, "relative to the
current EHR"), which resolves in the carrier's EHR. `<locator>` is the
versioned object ID or an `OBJECT_VERSION_ID`; `<path>` starts at the first
literal `/` after it. The scheme is read in lower case only: `EHR:` gives no
edge. The target resolves to the record of that EHR and versioned object
whose `entry_path` equals the path or is followed in it by `/` (the rule of
tag target paths above). System ID and version are not compared: the index
holds one version per composition, as an override names an entry for every
version (ADR-0019). UUIDs are compared as UUIDs. The `ehr://<ehr_id>/<composition uid>` form some
of the client's integration tests send is not one of these forms (the
Architecture Overview reads its first segment as a system ID) and gives no
edge.

**Percent-encoding.** EHRbase 2.40.0 parses `DV_EHR_URI.value` as a URI: it
refuses an absolute target whose path holds `[`, `]` or a space, which every
flattener entry path does, and any target with a space, with 400; it stores
a percent-encoded path verbatim (checked on the stack and pinned by
`tests/integration/test_rm_link_targets.py`, so an upgrade that changes it is
noticed). The Architecture Overview asks for RFC 3986 encoding of URIs meant
for machines. So the source percent-decodes the path exactly once, as UTF-8,
before comparing it: a malformed escape (a `%` without two hexadecimal
digits, or bytes that are not UTF-8) gives no edge, and a double-encoded
path is not decoded twice. EHR ID and locator are not decoded.
**Generators (#9, #12, #13) write a LINK in one of these forms, with the
flattener's entry path percent-encoded** (for example
`urllib.parse.quote(entry_path, safe="/")`); it then decodes to the entry path
exactly.

**What gives no `rm_link` edge**, each logged with the carrier's record ID,
the link's position and a reason, never its meaning or type: a blank
meaning or type; a target not in one of the forms above or with a malformed
escape; a target in another EHR
than the carrier's; a target that names a whole composition, a section, the
context or no given record; a path that names two given records; a target
that is unassigned or is the carrier itself. A LINK given twice gives one
edge. The flattener puts a composition's LINKs on every entry of it without
marking them, so a composition-level LINK gives an edge from each entry of
the composition (but the target) to the target. Evidence is `{"meaning",
"type", "target"}`, copied verbatim; meaning text is public for edges with no
end in Tier 2, so LINK meanings must not encode hereditary information.

**Shared codes.** Codes are `CanonicalRecord.codes` only (not quantity
codes), matched on terminology and code exactly; one edge per shared code
and direction, evidence `{"terminology", "code"}`. Codes of terminology
`local` (archetype at-codes, which are local to their archetype) are ignored
by default (`ignored_terminologies`). The common-code stop list is given as
`common_codes`, `(terminology, code)` pairs; the default
(`DEFAULT_COMMON_CODES`) is empty because no list has been sourced, and #31
passes the configured one. A bare string for either setting, or a common code that is
not a pair of strings (a tuple, or a list as YAML gives it), is refused with
`TypeError` at construction. Only entries of one EHR are linked.

**Size of a group.** A code shared by `n` entries of one EHR in different
tier sets gives up to `n * (n - 1)` edges, the growth recorded above for
the context sources. The stop list is the only bound until issue #86.

## Amendment of 2026-12-13: the link builder (#31)

Issue #31 wires the sources into ingestion (`ehr_strata.links.builder`).
Settled here:

**What runs.** `LinkBuilder` runs `rm_link`, `shared_code`,
`same_composition`, `same_folder` (only with `episode_parent` set),
`item_tag` (only with a tag reader that has tags enabled),
`hereditary_family_history`, `hereditary_condition_variant` and
`hereditary_relative`. Their settings are data, `LinkConfig`
(`episode_parent`, `common_codes` default empty, `ignored_terminologies`
default `("local",)`, `condition_map`, `edge_warning`); unknown keys are
refused. Relative links are closed by default: without relative links given,
no `patient_to_relative` edge exists. Folder paths reach the flattener
through the worker's `folder_paths` hook (`LinkBuilder.folder_paths`, one
directory read per EHR).

**Which records are given together, and which EHR carries an edge.** A
source is given the records of one EHR, as the index stores them, with the
stored tiers as assignments; `hereditary_relative` is given every Tier 2
record. An edge is carried by the EHR of its source record (`Edge.src_record_id`),
on every cycle and every rebuild. Only `patient_to_relative` crosses EHRs,
and its source is the proband's entry, so the proband carries it.

**What a cycle recomputes.** The worker hands over the EHRs of its change
window and every EHR whose records it wrote or deleted in the cycle
(ADR-0008 amendment for #31). For each, the builder reads its records, runs
the sources and compares the rows that would be stored, tier pair by tier
pair, with the stored rows (`IndexStore.iter_edges`, ADR-0017 amendment for
#31); it calls `replace_edges` only when they differ, so an idle cycle writes
no edge. Every source but `hereditary_relative` links records of one EHR
only, so recomputing the EHR covers every edge a change can make. For
`patient_to_relative` the builder reads every Tier 2 record each cycle,
computes these edges and compares them with the stored ones; a proband whose
rows differ is recomputed. So a relative's new Tier 2 record or a changed or
withdrawn relative link reaches the index in the next cycle.

**Deletions come after the edges.** Removing a record can now create edges:
a group that falls back within the bound (below) gives its edges again. So
when the worker has an edge hook it removes compositions that are no longer
live after the hook has run, and hands their object IDs to the builder,
which leaves their records out. The removal runs whether the hook returned
or raised (ADR-0008 amendment for #31): a deletion never waits for the
edges. Since a deleted composition is in no later change window, the builder
keeps the EHRs of an update that raised and recomputes them in its next
update. (Found by the property test: with deletions first, a crash between
them and the edge write left the regained edges missing for good.)

**The bound on group size.** `same_composition`, `same_folder`,
`shared_code` and `item_tag` link every pair of a group (same composition,
same folder, same item tag, same shared code, per EHR), so a group of `n`
gives up to `n(n - 1)` rows. Each is built with `LinkConfig.max_group_size`:
a required positive int, default 64. **The value is provisional until #86**,
which owns the choice. The rule, a pure function of the EHR's records and the
configuration, so that incremental cycles and a rebuild agree:

* a group with at most `max_group_size` members gives all its edges;
* a group over the bound whose members outside Tier 2 are within it gives
  only the edges between those members;
* a group whose members outside Tier 2 are over the bound gives no edge.

The middle case departs from "an oversized group gives no edge": counting a
Tier 2 member towards a group's edges with no end in Tier 2 would let a
Tier 2 record make `public.edges` rows vanish or reappear, and so make a
public row depend on Tier 2 (project rule 6). Counted outside Tier 2, the
public rows of a group never depend on its Tier 2 members. An oversized group
is skipped with linear work: no pair of it is formed. The groups held back
are counted per source (`LinkReport.limited`) and logged at WARNING with
counts only, never an ID, a code or a folder name. The sources take the
bound as a keyword argument and report it through a `limited()` method; the
`LinkSource` protocol is unchanged.

**Counts are for the Tier 2 scope.** `LinkReport.limited`, `rows`,
`largest`, `edges_by_source` and `refused`, and the counts in the builder's
WARNING lines (groups held back, rows over `edge_warning`, refused edges),
are computed over every record, Tier 2 included: a Tier 2 record changes
whether a group is held back and how many rows an EHR has. They therefore
disclose something about Tier 2 and are for operators holding the Tier 2
scope. The worker runs with it (a `strata_writer` login); these figures and
its logs must not be shown to a caller without that scope.

**Cost.** Per cycle, whatever changed: one read of every Tier 2 record of
the whole index and of every stored `patient_to_relative` row. This is
global, and grows with the index's Tier 2, not with the change. Per EHR
handed over: one read of its records and of its edge rows, the sources'
work, bounded by `max_group_size²` pairs per group and linear in the members
otherwise, and at most one `replace_edges`. Measured on one EHR whose
records come two to a composition, all in one folder and all with one code,
half of them in Tier 1 (the review's harness on the in-memory store), first
cycle:

| records | before: rows, time, peak memory | after (bound 64): rows, time, peak memory |
|---|---|---|
| 200 | 59,800, 7 s, 135 MB | 200, 0.4 s, 2 MB |
| 400 | 239,600, 30 s, 537 MB | 400, 0.7 s, 4 MB |
| 1,000 | 1,499,000, 184 s, 3.4 GB | 1,000, 2.4 s, 10 MB |

After the change the folder and the code are groups over the bound and give
no edge; the rows left are `same_composition`'s, two per composition. An idle
cycle afterwards takes at most 0.4 s and writes nothing.

**What only a rebuild repairs.** None of these gaps widens a tier: each
leaves edges missing or stale, and every edge row is still stored in the
tiers of its two records.

* A change of the directory alone. EHRbase 2.40.0 refuses `CONTAINS FOLDER`
  in AQL ("Not implemented: CONTAINS FOLDER is an experimental feature and
  currently disabled", pinned by an integration test and in
  `docs/openehr-client.md`), so no change query sees directory versions.
  Folder paths are part of the stored records, so a `same_folder` edge stays
  after a composition leaves its folder until an index rebuild from EHRbase
  or a new version of the composition; `LinkBuilder.rebuild` does not repair
  it. The ADR-0008 amendment for #23 left directory-only changes to #31;
  they are not detected, and this stays open.
* A change of an ITEM_TAG, including a removed one.
* A change of `LinkConfig` (`max_group_size` included) or of the catalogue.
* Tiers changed outside the worker (retier, #25), for example a record moved
  from Tier 1 to Tiers 0 and 1, which lacks the rows of its new tier.

`LinkBuilder.rebuild` recomputes every EHR in the index and repairs the last
three.

**Evidence carries link IDs.** The evidence of a `patient_to_relative` edge
holds the relative link's ID under the key `relative_link` (the
`RelativeLink.link_id`), stored in `tier2.edges`. Link IDs
must therefore not encode an identity.

**Checks.** Each proposed edge is checked before it is written. An edge that
breaks this contract is a bug in the source: the builder raises
`LinkSourceError`, the cycle fails and its watermark is held. These are the
wrong source name, an edge from a record to itself, an end that was not given
(this covers an end in no tier, since every stored record is in at least
one), two EHRs joined by an edge other than `patient_to_relative`, a
hereditary edge with no end in Tier 2, and an edge proposed twice by one
source. A self edge and a duplicate are raised rather than dropped because
no correct source proposes them, and dropping them would hide the bug. Two
checks refuse the edge, count it per (source, reason), log the count at
WARNING and report it (`LinkReport.refused`):

* blank evidence: `shared_code` proposes it for a code that is only white
  space, which the flattener keeps. This is a gap in the data, and the fix
  belongs in the flattener or in `shared_code`.
* a hereditary edge with an end in Tier 2 and also in another tier. The
  worker never writes such a record; the check is defence in depth, so that
  a hereditary row cannot reach `public.edges`.

**Size, measured.** Rows per EHR are counted; the largest is reported
(`LinkReport.largest`), and an EHR with more than `edge_warning` (10,000)
rows is logged at WARNING with the count only. On the test data, the golden
patients of `tests/golden/link_edges.yaml` give 18 rows for 3 EHRs and
7 records (largest EHR 16 rows: shared_code 6, same_composition 4,
same_folder 4, item_tag 2, rm_link 1, patient_to_relative 1). The unit
scenario gives 16 rows for 2 EHRs and 6 records (shared_code 6,
same_composition 4, same_folder 4, rm_link 1, patient_to_relative 1).
`hereditary_family_history` and `hereditary_condition_variant` give no edge
on this data: the test template has no family history or genetic result
archetype, and the fixtures of #9 and #12 are not built yet.

## Status
Proposed.
