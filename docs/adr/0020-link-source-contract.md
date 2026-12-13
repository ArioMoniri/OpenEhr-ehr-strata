# ADR-0020: Link source contract: pure sources over given records, both directions for symmetric edges, nothing of Tier 2 in other edges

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
through the openEHR client. With tags disabled the tag source is built with
none and proposes nothing.

The canonical record already carries what most sources read: `codes`,
`links` (RM LINK, for `rm_link`), `folder_paths` (for `same_folder`),
`provenance.composition_uid` (for `same_composition`), `subject_is_relative`
and `relationship` (for the hereditary edges). ADR-0017 stores the whole
record in every row, so edges can be recomputed from the index without the
CDR.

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
`SYMMETRIC_EDGE_TYPES`. The other five are proposed in the direction their
name gives; `rm_link` goes from the record that carries the LINK to its
target.

### Tier 2
Evidence and weight come from the edge's two ends and the source's
configuration only. The conformance suite checks the consequence that can be
checked from outside: the edges with no end in Tier 2 are the same whether
or not the Tier 2 records are given. Those are the edges stored in
`public.edges`, which a reader without the Tier 2 scope can read, so nothing
of a Tier 2 record reaches them (invariant I4). Edges with an end in Tier 2
are recognised by that end's assignment; the store keeps them in
`tier2.edges` (ADR-0017). The contract adds no Tier 2 flag to `Edge`: the
store places edges by the tiers of their ends at the time they are written,
and a flag could disagree with those.

### The conformance suite
`tests/support/link_source_suite.py` holds `LinkSourceSuite`, to be
subclassed with two fixtures (`source`, `example`) as
`IndexStoreSuite` is, and one `check_*` function per obligation. It checks
the members, that the example is not vacuous, every property of an edge
listed above, both directions of symmetric types, an empty input, repeated
calls, five shuffles and the reversal of the input, that the input is not
changed, that unassigned copies of every record (each in a composition of
its own) get no edge, and the Tier 2 property. The contract test runs it
against a fake shared-code source and against fifteen sources that each
break one rule, and each is caught by the check meant for it.

The suite cannot check that `propose` does no I/O or that evidence comes
only from the two ends; #28 to #30 cover those in their own tests.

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
- #29 reads FOLDERs and ITEM_TAGs through the openEHR client before it
  builds the sources; its integration test uses the directory API for that.
- #31 chooses which records are proposed together (an EHR, or a family for
  the hereditary sources), deduplicates the edges of all sources and calls
  `replace_edges`.
- The golden `expected_edges.yaml` files (#9) list both directions of every
  symmetric edge.
- `ehr_strata.contracts` exports `LinkSource` and `SYMMETRIC_EDGE_TYPES`.

## Status
Proposed.
