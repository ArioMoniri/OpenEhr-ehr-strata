# ehr-strata: specification

Status: draft for review (Phase 0). Version 0.1, 2026-12-13.

A tiered, navigable context index over openEHR records. It sits on top of an
openEHR clinical data repository (EHRbase), organises each patient's entries
into three linked tiers, and returns them in the order a clinician reads a
record: what is going on now, what is chronic, what runs in the family.

## 1. Scope

In scope:

- A tier model (rules as data) mapping openEHR entries to Tier 0 (acute and
  episodic), Tier 1 (chronic and persistent) and Tier 2 (hereditary).
- A derived index in a separate PostgreSQL database with pgvector: one HNSW
  index per tier, an edge table, structured columns for numbers and codes.
- An ingestion worker that reads EHRbase only through the openEHR REST API and
  AQL, and a rebuild command that recreates the index from nothing.
- Three retrieval modes behind one interface: tiered, flat AQL, flat vector.
- A REST service and an MCP server exposing `get_layered_context`, `descend`
  and `explain_provenance`.
- Synthetic data: converted Synthea patients, a hereditary generator, ten
  hand-written fixture patients, and an evaluation harness.
- One `docker compose up` that starts everything and passes a smoke test.

## 2. Non-goals

- No new CDR and no change to how EHRbase stores data.
- No diagnosis, treatment recommendation or decision-support logic. The system
  retrieves and orders; it does not interpret.
- No real patient data, including de-identified real datasets.
- No training of embedding or foundation models.
- No genomic pipeline (VCF processing, variant calling). Only the clinically
  reported result is modelled.
- No production security hardening. Tier-level access control is designed and
  tested, but identity management is static tokens for the demo.
- No polished user interface.

## 3. Invariants

These hold for every component and are tested.

| # | Invariant | How it is tested |
|---|---|---|
| I1 | EHRbase is the only source of truth; the index can be dropped and rebuilt. | Property test: rebuild equals incremental state. |
| I2 | Every returned item carries composition UID and path. | Contract test on every response model; property test resolves each to a live composition. |
| I3 | Numeric values are stored and compared as numbers, never through embeddings. | Structured-filter tests on fixtures. |
| I4 | Tier 2 is physically separate and readable only with the Tier 2 scope. | Database role test and API scope test. |
| I5 | No entry is dropped silently; unassigned entries are reported. | Golden test on the unknown-archetype fixture. |
| I6 | Tier assignment is a pure function of (record, rules, overrides, as_of). | Unit and property tests. |

## 4. Architecture

```
                 +-----------------------------+
 Synthea, family |  data builders and loader   |  writes compositions through
 generator,      |  (synthetic data only)      |  the openEHR REST API only
 fixtures  ----> +--------------+--------------+
                                |
                                v
+---------------------------------------------------------------+
|  EHRbase 2.40.0  +  PostgreSQL 16      (source of truth)       |
|  REST: EHR, COMPOSITION, DIRECTORY, DEFINITION, QUERY (AQL)    |
+-------------------------------+-------------------------------+
                                | read only: AQL + REST GET
                                v
+---------------------------------------------------------------+
|  ingestion worker                                             |
|  change detector -> flattener -> tier assigner -> link builder |
|                                   -> serialiser -> embedder    |
+-------------------------------+-------------------------------+
                                v
+---------------------------------------------------------------+
|  index store: PostgreSQL 18 + pgvector 1.0.0 (derived)         |
|  schema tier0 | schema tier1 | schema tier2 (own role)         |
|  one HNSW index each; edges; structured numeric and code cols  |
+-------------------------------+-------------------------------+
                                v
+---------------------------------------------------------------+
|  retrieval: tiered | flat_aql | flat_vector  (one interface)   |
+---------------+-------------------------------+---------------+
                v                               v
        REST service (FastAPI)          MCP server (mcp 2.x)
        get_layered_context, descend, explain_provenance
```

Components and their package paths:

| Component | Package | Responsibility |
|---|---|---|
| openEHR client | `ehr_strata.openehr` | Thin typed client for the REST endpoints we use. |
| Data builders | `ehr_strata.data` | Synthea conversion, family generator, fixtures, loader. |
| Flattener | `ehr_strata.canonical` | Composition JSON to canonical records. |
| Tier assigner | `ehr_strata.tiers` | Rules engine over `rules/tier_model.yaml`, overrides. |
| Link builder | `ehr_strata.links` | Edge sources and the edge set. |
| Embedding | `ehr_strata.embed` | Serialiser and swappable embedder backends. |
| Index store | `ehr_strata.index` | Schema, migrations, read and write access. |
| Ingestion | `ehr_strata.ingest` | Change detection, incremental ingest, rebuild, retier. |
| Retrieval | `ehr_strata.retrieval` | The three modes, time weighting, filters. |
| API | `ehr_strata.api`, `ehr_strata.mcp_server` | REST and MCP. |
| Evaluation | `ehr_strata.eval` | Questions, metrics, ablations, report. |

## 5. Data flow

1. **Load (synthetic data only).** Builders produce compositions against our
   templates. The loader creates one EHR per synthetic person, commits
   compositions through `POST /ehr/{ehr_id}/composition`, files event
   compositions into per-episode FOLDERs through the directory API, and writes
   a manifest mapping generator IDs to EHR IDs and composition UIDs. The
   loader chooses those IDs deterministically from the recipe, seed and
   generator IDs, under a fixed UUID namespace and with the server's system
   ID, so a load can be repeated or resumed (ADR-0025).
2. **Detect.** The worker polls AQL over `VERSION` for compositions whose
   `commit_audit/time_committed` is `>= watermark − overlap` (ADR-0008). A
   reconciliation pass compares live composition UIDs with indexed ones to
   find deletions.
3. **Flatten.** Each changed composition is fetched as canonical JSON and
   walked generically. Every ENTRY becomes one canonical record holding codes,
   quantities, times, the archetype ID, the template ID, the composition
   category and the path. RM `links` and `other_participations` are kept.
4. **Assign.** The rules engine returns a set of tiers and the rule IDs that
   fired. Overrides are applied last.
5. **Link.** Edge sources propose edges; the link builder deduplicates them.
6. **Embed and store.** The serialiser writes a short text form of the record;
   the embedder returns a vector; the store upserts one row per (record, tier)
   and the edges.
7. **Retrieve.** A request enters at Tier 0, expands along edges into Tier 1
   and Tier 2 within the caller's scope, and returns a layered result in which
   every item has provenance and the path by which it was reached.

## 6. Tier model

Version 0.4 of the rules is in `rules/tier_model.yaml` (issues T3, #69,
#111 and #120).
Summary:

- **Tier 0:** entries in `event` compositions inside the current episode
  window; problem/diagnosis entries that are active and not marked chronic or
  ongoing; observations and instructions from the last N days.
- **Tier 1:** decided by entry archetypes and qualifiers, never by the
  composition category (the CKM problem list and medication list
  compositions are `event`, ADR-0005; decision of 2026-12-14, #111):
  problem/diagnosis entries marked chronic, acute-on-chronic or ongoing;
  adverse reaction risk (v2, and v1 of the IPS draft template, #120) and
  medication summary entries; medication orders
  whose therapeutic direction has an indefinite duration (long-term).
- **Tier 2:** family history entries; entries that contain a genomic variant
  result; any entry whose subject is a relative (`PARTY_RELATED`). The
  archetype rules cover every version and every specialisation of the two
  archetypes.
- Membership is a set. An acute flare of a chronic disease is in {0, 1}.
  An entry matched by a Tier 2 rule is in Tier 2 only; the Tier 0, Tier 1 and
  unknown-archetype rules do not apply to it (I4, ADR-0016). Loading a rule
  file checks this from the form of its rules.
- A clinician override pins one entry to a set of tiers, replacing what the
  rules give, and is recorded with author, time and reason. Overrides are
  keyed on versioned object ID and entry path, so they hold for every
  version of the composition and survive a rebuild. They are kept in a YAML
  file under version control (`tiers.overrides_file`), never only in the
  index. An override may put a record in Tier 2 alone, never take one out
  (ADR-0019). An override is a filing decision, not clinical advice.
- Known archetypes are the entry archetypes listed under `known_archetypes`
  in the rule file, and no others. Unknown archetype: Tier 0 if recent,
  otherwise unassigned and reported.
- Compositions of category `episodic` or `persistent` have no tier rule in
  v0.3 and v0.4: an entry there gets a tier only from a rule that reads the entry
  itself, and is otherwise unassigned and reported.
- The two windows live in the rule file's `settings` and nowhere else:
  `recent_days` is 30 and `episode_window_days` is 14 (accepted by the fellow
  on 2026-12-13, subject to clinical review with the supervisor).

openEHR signals the rules read (archetype IDs and at-codes verified against the
CKM mirror at commit `1801d13`, 2026-12-10; see `data/SOURCES.md`):

| Signal | Where |
|---|---|
| Composition category | `COMPOSITION.category` (`event`, `persistent`, `episodic`) |
| Course label | `CLUSTER.problem_qualifier.v2` `at0077`: Acute `at0081`, Acute-on-chronic `at0094`, Chronic `at0079` |
| Active or inactive | `CLUSTER.problem_qualifier.v2` `at0003`: Active `at0026`, Inactive `at0027` |
| Episodicity | `CLUSTER.problem_qualifier.v2` `at0001`: New `at0034`, Ongoing `at0035` |
| Resolution | `EVALUATION.problem_diagnosis.v1` `at0030` Date/time of resolution |
| Long-term medication | `CLUSTER.therapeutic_direction.v1` `at0066` Direction duration: Indefinite `at0067`, Indefinite - not to be discontinued `at0068` |
| IPS draft (#120) | Its `CLUSTER.problem_qualifier.v1` carries only `at0003`, `at0083`, `at0089`, `at0071`: no course label or episodicity, so no problem reaches Tier 1 from it (ADR-0016) |
| Entry subject | `ENTRY.subject` is `PARTY_RELATED` |
| Archetype | e.g. `EVALUATION.family_history.v2` (the entry's, `provenance.archetype_node_id`) |
| Contained archetype | e.g. `CLUSTER.genomic_variant_result.v1` in a slot of the entry (`contained_archetypes`) |
| Entry time | Observation event time, evaluation onset, instruction/action time, else composition start time |

### Two open points in the v0.1 rules (for clinical review)

1. **Old event data has no tier.** A laboratory result from five years ago is
   not recent, not persistent and not hereditary. Under the v0.1 rules it would
   be unassigned, yet "earliest event" time weighting needs it. Proposal:
   Tier 0 has two bands, `current` (in the entry index) and `past` (same tier,
   reachable through edges, structured filters and primacy weighting, but not
   an entry point). To be confirmed with the supervisor.
2. **Tier 0 depends on time.** Recency is relative to a reference instant, so
   the assigner takes `as_of`. Membership is materialised with the `as_of` it
   was computed for, and a `retier` job moves records between bands as time
   passes without any CDR change. Synthetic cohorts use a fixed `as_of`.

## 7. Interfaces (typed contracts)

Python 3.12+ type notation. These are the contracts that the contract tests
pin; implementation issues must not change them without an ADR.
The invariants the record and tier models enforce beyond their types, and the
vocabulary of the rule file, are in ADR-0015.

```python
Tier = Literal[0, 1, 2]
Band = Literal["current", "past"]

class Provenance(BaseModel, frozen=True):
    ehr_id: UUID
    composition_uid: str          # OBJECT_VERSION_ID, e.g. "<uuid>::<system>::<n>"
    entry_path: str               # archetype path of the ENTRY in the composition
    template_id: str
    archetype_node_id: str        # archetype ID of the ENTRY
    time_committed: datetime

class Coded(BaseModel, frozen=True):
    terminology: str              # "SNOMED-CT", "LOINC", "HGVS", "local", ...
    code: str
    display: str | None
    path: str                     # path of the element inside the entry

class Quantity(BaseModel, frozen=True):
    name: str                     # element name, e.g. "Systolic"
    code: Coded | None            # analyte or element code if present
    magnitude: float
    units: str                    # UCUM
    path: str

class RmLink(BaseModel, frozen=True):          # the RM LINK class
    meaning: str                  # LINK.meaning (DV_TEXT)
    type: str                     # LINK.type (DV_TEXT)
    target: str                   # LINK.target (DV_EHR_URI)

class CanonicalRecord(BaseModel, frozen=True):
    record_id: str                # sha256(versioned_object_id + entry_path), stable across versions
    provenance: Provenance
    rm_type: Literal["OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY"]
    composition_category: Literal["event", "persistent", "episodic"]
    composition_start: datetime | None
    entry_time: datetime | None   # clinically meaningful time of the entry
    subject_is_relative: bool
    relationship: Coded | None    # PARTY_RELATED.relationship when subject is a relative
    name: str                     # entry name
    codes: tuple[Coded, ...]
    quantities: tuple[Quantity, ...]
    text_items: tuple[tuple[str, str], ...]   # (element name, text value)
    qualifiers: Mapping[str, str] # e.g. {"course_label": "at0094", "active": "at0026"}
    contained_archetypes: tuple[str, ...]  # archetype IDs of archetyped nodes inside the entry; sorted, distinct
    links: tuple[RmLink, ...]     # RM LINK objects found on the entry or composition
    folder_paths: tuple[str, ...] # FOLDER paths that reference the composition
                                  # names below the root joined by "/", root not
                                  # listed, folders with "/" in the name left out;
                                  # episode folders are the direct sub-folders of
                                  # the configured episode_parent (ADR-0020 amendment)

class OverrideRef(BaseModel, frozen=True):
    override_id: str
    author: str
    time: datetime
    reason: str

class TierAssignment(BaseModel, frozen=True):
    record_id: str
    tiers: frozenset[Tier]        # empty means unassigned
    band: Band | None             # set if and only if 0 is in tiers; see combine_bands
    rules_fired: tuple[str, ...]  # rule IDs from tier_model.yaml
    rules_version: str
    as_of: datetime
    override: OverrideRef | None

class Override(BaseModel, frozen=True):          # ADR-0019; one entry of the override file
    override_id: str
    versioned_object_id: UUID     # without ::system::version; with entry_path, the key
    entry_path: str               # positional; see archetype_id
    archetype_id: str | None      # optional guard: refused if the entry's archetype differs
    tiers: frozenset[Tier]        # replaces the rules' tiers; tier 2 only alone
    band: Band | None             # set if and only if 0 is in tiers
    author: str
    time: datetime
    reason: str

class OverrideSet:                                # ADR-0019; immutable, one override per key
    def get(self, record: CanonicalRecord) -> Override | None: ...

def assign(record: CanonicalRecord, rules: RuleSet, as_of: datetime,
           overrides: OverrideSet = EMPTY) -> TierAssignment: ...   # pure

# With an override for the record's entry, its tiers and band replace the
# rules'; rules_fired still names the rules that fired, and override carries
# its OverrideRef. An override never takes a record out of Tier 2: assign
# raises OverrideConflictError instead; a failed archetype guard raises
# OverrideMismatchError (ADR-0019).

# Every rule that assigns tier 0 states a band. When several fire for a record:
# "current" if any says "current", otherwise "past"; None with no tier 0 rule.
def combine_bands(bands: Iterable[Band]) -> Band | None: ...        # pure

EdgeType = Literal["rm_link", "shared_code", "same_composition", "same_folder",
                   "item_tag", "condition_to_family_history",
                   "condition_to_variant", "drug_to_variant", "patient_to_relative"]

class Edge(BaseModel, frozen=True):
    src_record_id: str
    dst_record_id: str
    edge_type: EdgeType
    source: str                   # the LinkSource that produced it
    evidence: Mapping[str, str]   # e.g. {"code": "SNOMED-CT:44054006"}
    weight: float

class LinkSource(Protocol):
    name: str
    def propose(self, records: Sequence[CanonicalRecord],
                assignments: Mapping[str, TierAssignment]) -> Iterable[Edge]: ...

# ADR-0020: propose is pure (no I/O but logging; EHRbase data is given at
# construction) and order-independent. Every edge names its source, has two
# distinct ends among the given records, each assigned to a tier, and
# non-blank evidence; no edge twice. Records may span EHRs. Edge types in
# SYMMETRIC_EDGE_TYPES (shared_code, same_composition, same_folder,
# item_tag) are proposed in both directions, DIRECTED_EDGE_TYPES (the other
# five) in one. Every edge of a HEREDITARY_EDGE_TYPES type (the four
# hereditary ones) has an end in Tier 2. Evidence and weight come from the
# two ends and the source's configuration only, so edges with no end in
# Tier 2 do not depend on Tier 2 records.

class EntryRef(BaseModel, frozen=True):          # ADR-0012 amendment; the override key
    versioned_object_id: UUID     # without ::system::version
    entry_path: str
    @classmethod
    def of_record(cls, record: CanonicalRecord) -> EntryRef: ...

class RelativeLink(BaseModel, frozen=True):      # ADR-0012 amendment; given at construction
    link_id: str
    proband_ehr_id: UUID
    relative_ehr_id: UUID         # differs from proband_ehr_id
    proband_entries: frozenset[EntryRef]   # non-empty: the proband's entries about this relative
    relationship_terminology: str # guard: what those entries carry in PARTY_RELATED.relationship
    relationship_code: str
    disclosure_allowed: bool      # strict; only True opens the link

class Embedder(Protocol):
    model_id: str
    dim: int
    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...

class IndexStore(Protocol):
    async def upsert(self, rec: CanonicalRecord, asg: TierAssignment,
                     text: str, vector: Sequence[float]) -> None: ...
    async def delete_composition(self, versioned_object_id: str) -> int: ...
    async def replace_edges(self, ehr_id: UUID, edges: Iterable[Edge]) -> None: ...
    async def search(self, tier: Tier, q: TierQuery) -> list[Hit]: ...
    async def neighbours(self, record_ids: Sequence[str], to_tier: Tier,
                         edge_types: Collection[EdgeType] | None) -> list[EdgeHit]: ...
    async def fingerprint(self) -> str: ...        # order-independent hash, for the rebuild test

# A store is bound to credentials. Without the Tier 2 scope, naming Tier 2
# raises TierAccessError (a PermissionError); it never returns an empty list.
# A vector of another dimension than the index raises IndexDimensionError.
# A tier outside the ints 0, 1 and 2 raises ValueError, and so does a compared
# string that holds NUL or a lone surrogate; both before anything is read
# (ADR-0017, amendment for #94).

class TierQuery(BaseModel, frozen=True):          # ADR-0017
    ehr_id: UUID
    vector: tuple[float, ...] | None = None       # semantic; never together with text
    text: str | None = None                       # lexical
    filters: tuple[StructuredFilter, ...] = ()    # all must match
    k: int
    include_past: bool = False                    # Tier 0: also the "past" band; never with vector

class Hit(BaseModel, frozen=True):                # ADR-0017
    record_id: str
    tier: Tier                    # the tier searched
    band: Band | None             # set if and only if tier is 0
    text: str
    codes: tuple[Coded, ...]
    quantities: tuple[Quantity, ...]
    entry_time: datetime | None
    rules_fired: tuple[str, ...]
    as_of: datetime
    provenance: Provenance        # never optional
    distance: float | None        # cosine distance, for a vector query
    rank: float | None            # lexical rank, for a text query

class EdgeHit(BaseModel, frozen=True):            # ADR-0017
    edge: Edge
    hit: Hit                      # the destination record in the tier asked for

class QuantityPredicate(BaseModel, frozen=True):  # ADR-0017
    name: str | None = None       # element name; name or code is required
    code: Coded | None = None     # only terminology and code are compared
    operator: Literal["<", "<=", "=", ">=", ">", "between"]
    magnitude: float              # the bound; the lower bound for "between"
    magnitude_to: float | None = None             # upper bound, only for "between"; inclusive
    units: str                    # exact match; no unit conversion
    def matches(self, quantity: Quantity) -> bool: ...        # reference meaning

class StructuredFilter(BaseModel, frozen=True):
    code: Coded | None = None
    archetype_node_id: str | None = None
    quantity: QuantityPredicate | None = None      # name or code, operator, magnitude, units
    time_from: datetime | None = None              # inclusive
    time_to: datetime | None = None                # exclusive
    def matches(self, record: CanonicalRecord) -> bool: ...   # reference meaning

RetrievalMode = Literal["tiered", "flat_aql", "flat_vector"]   # ADR-0022

class TimeWeighting(BaseModel, frozen=True):
    recency: float = 1.0          # weight of exponential decay towards as_of; >= 0
    primacy: float = 0.0          # weight favouring the earliest events; >= 0
    half_life_days: float = 30.0  # > 0

class Scope(BaseModel, frozen=True):              # ADR-0022; set from the token, never the body
    tiers: frozenset[Tier]        # a tier outside it is withheld
    ehr_ids: frozenset[UUID]      # the requested EHR, and that of every item, must be in it

class RetrievalRequest(BaseModel, frozen=True):
    ehr_id: UUID
    question: str                 # natural language, non-blank; never parsed for comparisons
    mode: RetrievalMode = "tiered"
    filters: tuple[StructuredFilter, ...] = ()     # every entry item matches every filter
    time: TimeWeighting = TimeWeighting()
    max_tier: Tier = 2
    k_per_tier: int = 10          # 1 to 100; bound on the items of each tier
    as_of: datetime | None = None # time weighting reference; None: IndexVersion.as_of
    ablations: frozenset[Literal["no_links", "no_time", "no_tier2"]] = frozenset()
                                  # no_links and no_time only in mode "tiered"

class ContextItem(BaseModel, frozen=True):         # every field required
    record_id: str
    tiers: frozenset[Tier]        # the record's tiers within the scope; never empty
    band: Band | None             # ADR-0022; set if and only if 0 is in tiers
    text: str
    codes: tuple[Coded, ...]
    quantities: tuple[Quantity, ...]
    entry_time: datetime | None
    score: float                  # ranking signal only; comparable within one result
    reached_by: tuple[Edge, ...]  # edges from other items of the result; empty for entry items
    rules_fired: tuple[str, ...]
    provenance: Provenance        # never optional

class IndexVersion(BaseModel, frozen=True):        # ADR-0022
    rules_version: str
    as_of: datetime               # the instant the memberships were computed for
    embedding_model_id: str | None                # None only for flat_aql
    fts_config: str | None                        # text search configuration; None only for flat_aql
    ingestion_watermark: datetime | None          # last ingested commit time; None only for flat_aql

class LayeredContext(BaseModel, frozen=True):
    ehr_id: UUID
    mode: RetrievalMode
    as_of: datetime
    tier0: tuple[ContextItem, ...]                 # each: score descending, then record_id
    tier1: tuple[ContextItem, ...]
    tier2: tuple[ContextItem, ...]
    searched_tiers: tuple[Tier, ...]               # ADR-0022: searched; empty list = nothing found
    withheld_tiers: tuple[Tier, ...]   # tiers the caller's scope did not allow
    not_requested_tiers: tuple[Tier, ...]          # ADR-0022: allowed, but left out by the request
    ablations: frozenset[Literal["no_links", "no_time", "no_tier2"]]   # ADR-0022: the request's, echoed
    index_version: IndexVersion                    # global metadata of the index
    def ranked(self) -> tuple[ContextItem, ...]: ...   # all items by score, then record_id

def plan_tiers(req: RetrievalRequest, scope: Scope) -> TierPlan: ...   # the statuses; pure

class Retriever(Protocol):
    mode: RetrievalMode           # ADR-0022: one mode each; a request of another raises ValueError
    async def retrieve(self, req: RetrievalRequest, scope: Scope) -> LayeredContext: ...

# ADR-0022: the three status tuples partition {0, 1, 2}; a tier outside the
# scope is withheld whatever the request says; above max_tier, or Tier 2
# under no_tier2, not requested. A withheld tier reports nothing, not even a
# count, and without the Tier 2 scope the result is what it would be with
# Tier 2 empty (index_version aside). An item appears once, under one of
# its tiers; every edge in reached_by starts at another item, and every
# reached item leads back to an entry item of the requested EHR; an edge to
# an EHR outside the scope is never followed or shown. An EHR outside the
# scope raises EhrAccessError (a PermissionError); an index never ingested
# raises IndexNotReadyError (a RuntimeError). An entry item is in the past
# band only if the request has a filter or primacy above zero (ADR-0013),
# except in flat_aql, which does no semantic search. Flat modes follow no
# edge. flat_aql tiers at req.as_of, else at an instant configured on the
# retriever, never the clock. Every mode returns at most k_per_tier items
# per tier; the evaluation cuts ranked() at the same total k for each mode.
```

### Evaluation formats (ADR-0023)
`ehr_strata.contracts.eval` (a submodule import), described in
`docs/eval/FORMATS.md`:

```python
Split = Literal["development", "evaluation"]
RunKind = Literal["pilot", "final"]          # pilot on development only, final on evaluation only
Arm = Literal["tiered", "flat_vector", "flat_aql", "flat_aql_order"]
AblationLabel = Literal["none", "no_links", "no_time", "no_tier2"]

class QuestionSet(BaseModel):   # split, cohort, questions, content_sha256 (NFC text, UTC as_of)
class GroundTruth(BaseModel):   # cohort, question_set_sha256, judgements by generator ID, content_sha256
class RunFile(BaseModel):       # run_kind, arm, ablation, protocol, commit, question set, cohort, k,
                                # index_version, tier2_included, per question ranked()[:k] with
                                # composition UID and entry path on every item
class RatingRow(BaseModel):     # rater code and role, question, record ID, blinded label,
                                # status rated | not_rated, relevance 0..3 or empty
class ResultRow(BaseModel):     # one row of results.csv

def resolve_ground_truth(truth, questions, manifest) -> dict[str, dict[tuple[str, str], int]]: ...
def check_run_against(run, questions) -> None: ...
def report_kind(rows, *, claim, question_sets, ratings=None) -> RunKind: ...
```

### REST

| Method and path | Body | Returns |
|---|---|---|
| `POST /v1/context` | `RetrievalRequest` | `LayeredContext` |
| `POST /v1/descend` | `{record_id, to_tier, edge_types?}` | items in the lower tier linked to the record |
| `GET /v1/provenance/{record_id}` | | `Provenance`, the rule trace, the edges, and the live entry re-read from EHRbase |
| `GET /healthz` | | index version, EHRbase reachability |

Authorisation: bearer token mapped to a scope `{tier:0, tier:1, tier:2}` and a
set of EHR IDs. A request above the scope returns the permitted tiers and names
the withheld ones; it never silently omits them.

### MCP

Server built on the official Python SDK, transports stdio and Streamable HTTP,
protocol revision 2026-07-28. Tools: `get_layered_context`, `descend`,
`explain_provenance`, with the same schemas as REST. Tool output is compact and
bounded (`k_per_tier`), because long repetitive tool output is a documented
failure mode for agents over health records (EHR-MCP, 2025).

### openEHR endpoints used

| Purpose | Endpoint |
|---|---|
| Templates | `POST /definition/template/adl1.4`, `GET /definition/template/adl1.4` (list), `GET /definition/template/adl1.4/{id}` (web template), `GET /definition/template/adl1.4/{id}/example` |
| EHR | `POST /ehr`, `PUT /ehr/{ehr_id}`, `GET /ehr/{ehr_id}`, `GET /ehr?subject_id=&subject_namespace=` (both required) |
| Composition | `POST`, `PUT`, `GET`, `DELETE /ehr/{ehr_id}/composition[/{uid}]` (canonical JSON and FLAT). `PUT` takes the versioned object ID with the preceding version UID in `If-Match`; `DELETE` takes the preceding version UID; FLAT needs `?templateId=` |
| History | `GET /ehr/{ehr_id}/versioned_composition/{uid}/revision_history` |
| Directory | `POST`, `PUT`, `GET /ehr/{ehr_id}/directory` |
| Query | `POST /query/aql` |
| Tags (optional, experimental in EHRbase) | `/rest/experimental/tags/ehr/{ehr_id}/composition/{uid}/item_tag` |

## 8. Index schema (summary; ADR-0003, ADR-0017)

The schema is the numbered SQL files in `src/ehr_strata/index/migrations/`,
applied by `init(connection, model_id=, dim=, fts_config=)` and removed by
`drop_all`.

- Schemas `tier0`, `tier1`, `tier2`, each with a `records` table of the same
  shape: `record_id`, `ehr_id`, provenance columns (all `NOT NULL`),
  `versioned_object_id` (generated from `composition_uid`), `entry_time`,
  `band`, `text`, `record jsonb` (the whole `CanonicalRecord`, checked
  against the columns, so that retier and the link sources work from the
  index alone), `embedding vector(D)`, `fts tsvector` (generated from
  `text`), `rules_fired`, `as_of`. A record in several tiers has one row in
  each. `band` is `current` or `past` in `tier0` and null elsewhere. If the
  record is also in Tier 2, `rules_fired` is empty in its lower-tier rows.
- One HNSW index (cosine) per tier; the one in `tier0` covers only the
  `current` band (ADR-0013).
- Child tables per tier: `codes(record_id, ordinal, terminology, code,
  display, path)` and `quantities(record_id, ordinal, name, terminology, code,
  code_display, code_path, magnitude double precision, units, path)`, indexed
  for filtering. `ordinal` keeps the order of the tuples in the record.
- `public.edges(ehr_id, src_record_id, dst_record_id, src_tier, dst_tier,
  edge_type, source, evidence jsonb, weight)`. Edges with either end in Tier 2
  live in `tier2.edges`; check constraints enforce both halves. An edge is
  identified by everything but its weight. A trigger removes the edges of a
  row that leaves its tier.
- `public.meta` (one row): embedding model ID, dimension and column type,
  text search configuration, rules version, `as_of`, ingestion watermark. One
  index holds one model, one dimension `D` (`vector` up to 2,000, `halfvec`
  up to 4,000) and one text search configuration; another means drop and
  rebuild. `public.schema_migrations` records the
  applied migrations.
- Roles, all groups without login: `strata_writer` (ingestion),
  `strata_reader` (schemas `tier0`, `tier1`, `public`), `strata_reader_t2`
  (adds `tier2`). `strata_reader` gets "permission denied" on every object in
  `tier2`. `init` refuses roles that already exist with a login, special
  attributes or other memberships. New functions are not executable by
  `PUBLIC`. The flat vector mode queries each tier index and merges the
  results, so Tier 2 is never copied into a shared index. A config flag
  `index.merge_tier2` exists and is off.
- Residual of tier access (#105, accepted 2026-12-14): an entry path
  carries a name predicate or a `#<n>` ordinal only when the composition holds
  a sibling of the same archetype (ADR-0021). The `entry_path` and
  `record_id` of a Tier 0 or Tier 1 record can therefore show a caller
  without the Tier 2 scope that the composition holds another entry of that
  archetype, a Tier 2 one included, which they cannot see; an ordinal also
  reveals how many hidden same-archetype entries precede it. No content is
  revealed. Paths stay as ADR-0021 defines them; the exposure is listed in
  the threat notes of the evaluation protocol (#46) and is revisited if a
  deployment needs it.

## 9. Configuration

One file, `config/strata.yaml`, overridable by environment variables. Secrets
only through the environment. Key settings: EHRbase URL, index DSNs per role,
embedding backend and model, `index.merge_tier2`,
`openehr.item_tags_enabled`, `tiers.overrides_file` (the clinician override
file, ADR-0019; none by default), token-to-scope map. The recent and episode
windows of Tier 0 are not configuration: they are `settings` of the rule file
(section 6), so that a tier assignment depends on the rule file alone.

## 10. Pinned versions

See `docs/adr/` for the reasons. Exact pins are written into the lock file and
Compose file by the foundation issues and re-verified at that moment.

| Thing | Pin | ADR |
|---|---|---|
| EHRbase | 2.40.0 | 0002 |
| CDR database | PostgreSQL 16 | 0002 |
| Index database | PostgreSQL 18 + pgvector 1.0.0 | 0003 |
| Python | 3.12 minimum, 3.14 runtime | 0001 |
| MCP SDK | `mcp` 2.3.x, spec 2026-07-28 | 0009 |
| Synthea | 4.0.0 | 0004 |
| CKM archetypes | CKM-mirror commit `1801d13` | 0005 |
| Embedding (laptop and CI) | `minishlab/potion-base-8M`; hashing embedder for unit tests | 0006 |
| Embedding (evaluation) | decided by the bake-off: BGE-M3, Qwen3-Embedding-0.6B, Granite multilingual R2 | 0006 |
