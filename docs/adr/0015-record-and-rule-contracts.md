# ADR-0015: Record and rule contracts

## Problem
SPEC section 7 names `RmLink` and `OverrideRef` without defining them, gives
the record and tier models as bare types, and says nothing about the form of
the rule file beyond "rules are data". Issue #7 had to settle all three before
the flattener (#16), the rules engine (#17) and overrides (#18) build on them.

## Decision

### The two undefined models
- `RmLink(meaning: str, type: str, target: str)`: the three attributes of the
  RM class `LINK`. `meaning` and `type` hold the text of the DV_TEXT values,
  `target` the value of the DV_EHR_URI. `target` must not be empty.
- `OverrideRef(override_id: str, author: str, time: datetime, reason: str)`:
  enough to say who changed an assignment, when and why, and to find the
  override again. All four are required and non-empty.

### Invariants the models enforce beyond the types in the spec
All models are frozen, reject unknown fields, and have no defaults: every
field of SPEC section 7 must be given.

1. **Datetimes are timezone-aware.** A naive datetime is rejected everywhere
   (`time_committed`, `composition_start`, `entry_time`, `as_of`,
   `OverrideRef.time`). Recency is measured against `as_of` (ADR-0013), and a
   naive value would make that comparison ambiguous.
   This puts a duty on the flattener (#16): openEHR allows partial dates and
   DV_DATE_TIME values without an offset, and it must normalise them before
   it constructs a record. **Proposed rule, to be confirmed in #16:**
   - no offset: use the offset of the composition context's start time if it
     has one, otherwise UTC;
   - partial date or time: use the earliest instant of the period it names
     (`2019` becomes 2019-01-01T00:00:00, `2019-06` becomes
     2019-06-01T00:00:00), with the offset chosen as above;
   - in both cases the original string is kept in `text_items`, so nothing
     is lost and the approximation is visible.
2. **`Provenance.composition_uid` is an OBJECT_VERSION_ID**:
   `<uuid>::<system_id>::<version>`. The object id is a UUID. The system id is
   non-empty, has no whitespace and does not contain `::`; single colons are
   allowed inside it (`host:8080`) but not at its ends. The version is a trunk
   version from 1, optionally `trunk.branch.branch_version`. `entry_path`,
   `template_id` and `archetype_node_id` are non-empty.
3. **`Quantity.magnitude` is a finite number.** NaN and the infinities are
   rejected. A string or a boolean is rejected rather than converted; an
   integer becomes a float.
4. **`relationship` only with `subject_is_relative`.** A record whose subject
   is not a relative cannot carry a relationship. The reverse is not enforced.
5. **`qualifiers` is read-only** after construction, and a record is
   hashable, picklable and deep-copyable.
6. **`band` if and only if tier 0.** `TierAssignment.band` is set exactly
   when 0 is in `tiers`.
7. **`rules_fired`** entries match `^[A-Z][A-Z0-9_-]*$` as whole strings and
   are unique. The tuple may be empty only when `tiers` is empty or an
   override is present. An unassigned record may still name the rule that
   left it unassigned, so that the unassigned report (invariant I5) can say
   why.
8. **`tiers`** holds only the integers 0, 1 and 2. Booleans and non-integral
   floats are rejected in any iterable. It is written to JSON in ascending
   order.
9. `record_id` is checked only for being non-empty. The spec calls it a
   sha256 without saying how it is written; #16 should fix that (lower-case
   hex is assumed) and the check can then be tightened.

### The rule file vocabulary
`rules/tier_model.schema.json` (JSON Schema draft 2020-12). Every object is
closed: an unknown key anywhere is an error.

- `version`: string, recorded as `rules_version` in every assignment.
- `settings` (optional): `recent_days` and `episode_window_days`, integers
  above 0.
- `rules`: a non-empty list. Each rule has:
  - `id`: matches `^[A-Z][A-Z0-9_-]*$`, unique in the file;
  - `description`;
  - `assign`: a set of tiers. It may be empty only on a rule with
    `report: true`, which is how "unassigned and reported" is written;
  - `band`: `current` or `past`. **Required when `assign` contains 0 and
    forbidden otherwise**;
  - `report` (optional boolean): list the matching records in the unassigned
    report;
  - `when`: a condition.
- A condition has exactly one key. Combinators: `all`, `any`, `not`. Leaf
  predicates: `rm_type`, `archetype` (exact, or with `*` as the only
  wildcard), `composition_category`, `subject_is_relative`,
  `qualifier` (`name`, `in`), `has_code` (`terminology`, optional `code`),
  `within_days` (`field`: `entry_time` or `composition_start`; `days`),
  `resolved`, `unknown_archetype`.
- `$` references: `within_days.days` is a positive integer or one of
  `"$recent_days"` and `"$episode_window_days"`, which refer to `settings`.
  A reference to a setting that is not defined is an error.
- There is no `priority` and no other ordering key. The outcome of a rule set
  does not depend on the order of its rules: tiers are the union of what the
  fired rules assign, and bands combine as below.

**Band combination.** When several tier 0 rules fire for one record, its band
is `current` if any of them says `current`, otherwise `past`; with no tier 0
rule there is no band. `combine_bands` in `ehr_strata.contracts.tiers`
implements this and is the only place it is written down in code.

`validate_rule_document` applies the schema and four checks the schema cannot
make, or cannot make reliably in Python: unique ids; an id matched as a whole
string (Python's `$` also matches before a final newline, so the schema
pattern is advisory there); no float where an integer is meant (JSON Schema
counts `1.0` as an integer); referenced settings are defined. It reports every
problem at once.

How `resolved` and `unknown_archetype` are computed from a record is not
decided here; the schema fixes only their form. `CanonicalRecord` has no field
for either, so #17 must say where they come from.

### Where the schema lives
The schema is in the repository twice, byte for byte:
`src/ehr_strata/contracts/tier_model.schema.json`, which the package loads
through `importlib.resources` and which is therefore present in an installed
wheel, and `rules/tier_model.schema.json`, next to the rule file, for editors
and reviewers. A contract test fails if the two differ.

### Dependency
`jsonschema==4.26.0` (MIT, released 2026-01-07) validates rule documents. It
brings four packages, all MIT, all locked in `uv.lock`:

| Package | Version | Licence |
|---|---|---|
| jsonschema | 4.26.0 | MIT |
| attrs | 26.1.0 | MIT |
| referencing | 0.37.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| rpds-py | 2026.9.1 | MIT |

It ships no type information. The import carries a `type: ignore` instead of
adding the stub package as a further dependency.

## Alternatives
- **`types.MappingProxyType` for `qualifiers`.** Read-only, but it cannot be
  pickled, deep-copied or hashed, so neither could a record. Replaced by a
  small private immutable mapping.
- **Optional `band` with the engine choosing a default.** Rejected: the band
  would then be decided in code, and two rule sets with the same text could
  behave differently. Required on every tier 0 rule, it stays data.
- **A `priority` key on rules.** Rejected: it had no defined meaning, and
  with union of tiers and an order-independent band rule nothing needs one.
- **Schema only in `rules/`, reached by a path relative to the repository.**
  Rejected: it would not exist in an installed package. Including it in the
  wheel from `rules/` through build configuration was also considered; it
  breaks editable installs, which is how the project is developed.
- **Pydantic models for the rule file instead of JSON Schema.** Rejected for
  the contract: a schema file can be used by editors and by tools outside
  Python. The rules engine is free to parse a validated document into models.
- **Accept naive datetimes and assume UTC.** Rejected: a silent assumption in
  the contract would hide exactly the cases rule 1 makes the flattener handle.

## Evidence
- openEHR RM, Common IM: `LINK` has `meaning` (DV_TEXT), `type` (DV_TEXT) and
  `target` (DV_EHR_URI). Base types: `OBJECT_VERSION_ID` is
  `object_id::creating_system_id::version_tree_id`; `VERSION_TREE_ID` is
  `trunk_version[.branch_number.branch_version]`. Stated from the
  specification as known to the author on 2026-12-13; not re-read from
  specifications.openehr.org in this issue, so #16 should confirm both when
  it reads real compositions from EHRbase.
- PyPI JSON API, read 2026-12-13: versions, release dates and licence fields
  of the five packages above.
- A wheel built from the branch contains
  `ehr_strata/contracts/tier_model.schema.json`.
- `MappingProxyType`: `pickle.dumps`, `copy.deepcopy` and `hash` each raise
  `TypeError` on CPython 3.13.

## Consequences
- #16 must normalise dates as in rule 1, or propose another rule there, and
  must state the encoding of `record_id`.
- #17 writes `rules/tier_model.yaml` in this vocabulary, uses `combine_bands`,
  and defines `resolved` and `unknown_archetype`. It needs a YAML parser; this
  issue added none.
- A change to the rule vocabulary means changing both schema files together.
- `tests/unit/test_packaging.py` lists the runtime dependencies exactly and
  now expects `jsonschema`.

## Status
Proposed.

## Amendment of 2026-12-13: contained archetypes and the rule vocabulary (#69)
This section adds to the record above and replaces nothing in it except where
it says so. ADR-0016 has the matching amendment for predicate semantics.

### `CanonicalRecord.contained_archetypes: tuple[str, ...]`
A new required field, between `qualifiers` and `links` (SPEC section 7). It
holds the archetype IDs of the archetyped nodes inside the entry: clusters in
slots and any other archetype root below the ENTRY, at any depth. The ENTRY's
own archetype is not in it; that stays `provenance.archetype_node_id`. An
entry with no archetyped node inside it has `()`.

**Normalisation is the validator's duty, not the flattener's.** The field is a
set written as a tuple: the validator sorts the IDs (code-point order) and
drops repeats, and refuses an empty string. Two records that differ only in
the order in which an entry was walked, or in how often a cluster occurs in
it, are therefore equal, hash equal and serialise to the same JSON, whoever
built them (the flattener, a test factory, another branch). A bare string is
refused rather than read as its characters. The form of an ID is not checked
beyond being non-empty: a record keeps what the CDR says, and an ID of an
unexpected form simply matches no rule pattern.

**Convention for the flattener (#16).**
- For each LOCATABLE node strictly below the ENTRY that is an archetype root,
  write its `archetype_node_id`, which on an archetype root is the archetype
  ID (for example `openEHR-EHR-CLUSTER.genomic_variant_result.v1`). Node ids
  of ordinary nodes (`at0001` and the like) are never written. An archetype
  root is recognised by `archetype_details` being present on the node; this
  reading of the RM is to be confirmed in #16 against compositions read back
  from EHRbase.
- Write the ID as found, version included; do not normalise or strip it.
- Order and repetition do not matter; the validator settles both.
- Leaving out a cluster is the one way this field can fail open: an entry
  whose variant result cluster is missing from it is not matched by
  `T2-GENOMIC-VARIANT`. #16 must test it on a fixture composition that holds
  a variant result inside a laboratory result.

This replaces the `contains:<archetype ID>` qualifier key of ADR-0016, which
no longer means anything (see the amendment there).

### Rule vocabulary
- A top-level key `known_archetypes` (optional): a list of distinct archetype
  patterns with the syntax of `archetype` (`*` the only wildcard). It is the
  one list of known archetypes; ADR-0016 says how it is read.
- A leaf predicate `contains_archetype`: a pattern with the syntax of
  `archetype`, matched against each ID in `contained_archetypes`.
- Both schema files change together; the identity test still holds.

`validate_rule_document` still checks form only, as before. Building a
`RuleSet` makes two further checks on the compiled rules, recorded in the
ADR-0016 amendment, so a document `validate_rule_document` accepts can still
be refused by `RuleSet.from_document` and `load_rules`, always with
`RuleDocumentError`.
