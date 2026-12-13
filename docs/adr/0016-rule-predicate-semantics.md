# ADR-0016: Rule predicate semantics and the v0.1 rule file

## Problem
ADR-0015 fixed the form of the rule file but not what its predicates mean.
Two of them, `resolved` and `unknown_archetype`, have no field on
`CanonicalRecord`. A rule also cannot see a CLUSTER archetype inside an entry,
which the genomic variant rule needs. The rules engine (#17) and the flattener
(#16) are written by different issues, so the conventions between them have to
be written down. Writing `rules/tier_model.yaml` v0.1 raised three further
questions that SPEC section 6 leaves open.

## Decision

### Evaluation
`assign(record, rules, as_of, overrides)` evaluates every rule. The tiers are
the union of what the rules that fired assign, the band is `combine_bands`
over their bands, and `rules_fired` lists their ids in the order of the rule
file. The order of the rules changes nothing else. A record for which no rule
assigns a tier is returned with an empty tier set. `as_of` must be
timezone-aware. `overrides` is accepted and ignored until #18; `OverrideSet`
is an empty placeholder type and `override` in the result is always `None`.

### Predicates

| Predicate | True when |
|---|---|
| `rm_type`, `composition_category`, `subject_is_relative` | the record field equals the stated value |
| `archetype` | `provenance.archetype_node_id` matches the pattern as a whole string; `*` is any run of characters, including none; every other character, the dot included, is literal |
| `qualifier` | `qualifiers[name]` exists and is one of the listed values |
| `has_code` | some entry of `codes` has the terminology and, if `code` is given, that code |
| `within_days` | the named time is present and `as_of - time <= days` days, compared as instants. The boundary is inside. A missing time is never within. A time after `as_of` is within (see "Records dated after `as_of`") |
| `resolved` | see below |
| `unknown_archetype` | see below |

`$recent_days` and `$episode_window_days` are replaced by the settings when
the rule set is built.

**`resolved`.** A record is resolved when `qualifiers["resolution_date"]` is
present and is more than white space (`EVALUATION.problem_diagnosis.v1`
at0030, Date/time of resolution). The date is not parsed and not compared
with `as_of`: a recorded resolution counts whenever it is dated. The predicate
exists because the vocabulary has no "the qualifier is present" test; it reads
one qualifier key and no code.

Whether a problem is over is a wider question, and the rule file answers it.
v0.1 defines `not_resolved` once, as a YAML anchor: no resolution date and
`active` is not Inactive (`CLUSTER.problem_qualifier.v2` at0003, at0027).
The engine contains no at-code and no archetype ID; a test checks the first.

**`unknown_archetype`.** An archetype is known to a rule set when it matches
an `archetype` pattern anywhere in that rule set, inside a `not` included. An
entry is of an unknown archetype when its `provenance.archetype_node_id`
matches none. The patterns are collected once, when the rule set is built
(`RuleSet.known_archetypes`). The patterns of the whole set are used, a rule's
own included, so that "known" is a property of a record and a rule file and
does not vary from rule to rule.

A consequence: the rule file must name the entry archetypes the project uses,
otherwise they are unknown. v0.1 lists them once, in `T0-EVENT-IN-EPISODE`, and
the other rules refer to that list with a YAML alias.

### Qualifier keys the flattener (#16) must emit
The rules read these keys of `CanonicalRecord.qualifiers`. Values are
at-codes as written in the archetype, without terminology prefix.

| Key | Source | Values the rules read |
|---|---|---|
| `course_label` | `CLUSTER.problem_qualifier.v2` at0077 | at0081 Acute, at0094 Acute-on-chronic, at0079 Chronic |
| `active` | `CLUSTER.problem_qualifier.v2` at0003 | at0026 Active, at0027 Inactive |
| `episodicity` | `CLUSTER.problem_qualifier.v2` at0001 | at0034 New, at0035 Ongoing |
| `diagnostic_status` | `CLUSTER.problem_qualifier.v2` at0004 | none in v0.1 |
| `resolution_date` | `EVALUATION.problem_diagnosis.v1` at0030 | the date/time as text; only its presence is read |
| `contains:<archetype ID>` | any CLUSTER archetype found inside the entry | `"true"` |

A key is left out when the element is absent. It is never present with an
empty value.

### Records dated after `as_of`
A time later than `as_of` is inside every window, so such an entry is
`current`. Two cases make this the right reading. An instruction that starts
next week is part of what is going on now. And `strata retier --as-of <past>`
recomputes membership for an earlier instant from the index as it is, which
holds entries recorded after that instant; they come out `current`, not
`past` and not missing. A retier to a past instant is therefore not a
snapshot of the record as it was then. A caller that wants one must also
filter on `provenance.time_committed`; that belongs to the retier job, not to
`assign`, which has only the record and `as_of`.

### A cluster archetype inside an entry
`provenance.archetype_node_id` is the archetype of the ENTRY, and a variant
result is a `CLUSTER.genomic_variant_result.v1` inside an
`OBSERVATION.laboratory_test_result.v1` (ADR-0005). The contract has no field
for the archetypes an entry contains. Without changing it, the flattener
emits one qualifier per distinct CLUSTER archetype in the entry:
`qualifiers["contains:openEHR-EHR-CLUSTER.genomic_variant_result.v1"] = "true"`,
and `T2-GENOMIC-VARIANT` tests that with the existing `qualifier` predicate.

This works but is a convention inside a string map, and it cannot use the `*`
wildcard.

**It fails open, and that is a known residual risk.** The exclusion of
hereditary entries from Tier 0 and Tier 1 depends on the flattener writing
the key and the value exactly. An entry with a variant result whose qualifier
is missing, misspelt or has a value other than `"true"` matches no Tier 2
rule and is tiered like any laboratory result, into an index readable without
the Tier 2 scope. The family history rule was open in the same way to an
archetype of another version, which would have reached Tier 0 through the
unknown-archetype rule; v0.1 closes that case with the pattern
`openEHR-EHR-EVALUATION.family_history.v*` (the schema allows `*` in an
archetype pattern), in the Tier 2 rule and in the exclusion alike.

**Follow-up contract change, not made here.** Before the flattener (#16) is
written, a change to ADR-0015 and both schema files replaces the qualifier
convention with: a field `contained_archetypes: tuple[str, ...]` on
`CanonicalRecord`; a predicate `contains_archetype` with the pattern syntax
of `archetype`; and a top-level `known_archetypes` key in the rule file, so
that the list of known archetypes no longer sits inside one rule. The
`contains:` qualifier is a stop-gap until then.

### Decisions in the v0.1 rule file
1. **Hereditary entries are in Tier 2 only.** SPEC section 6 read literally
   puts a family history entry recorded in an encounter in Tier 0 and one in a
   persistent composition in Tier 1 as well. The store keeps one row per
   record and tier, so a copy would sit in an index that is readable without
   the Tier 2 scope, against invariant I4. Every rule outside Tier 2 therefore
   excludes entries whose subject is a relative, family history entries and
   entries that contain a variant result. They stay reachable from Tier 0 and
   Tier 1 through edges, within the caller's scope. To undo this, remove the
   `*not_hereditary` lines from the rule file. SPEC section 6 now states the
   rule.
2. **A resolved problem in an event composition is Tier 0, band `past`**
   (ADR-0013: past episodic data), also when the encounter is inside the
   episode window.
3. **Unknown archetypes follow SPEC section 6 to the letter**: Tier 0 current
   if the entry time is within `recent_days`, otherwise no tier and
   `report: true`. The composition rules apply to known archetypes only, so an
   old entry of an unknown archetype is unassigned in an event or persistent
   composition as well.
4. **Long-term medication orders** are medication orders in a persistent
   composition. `INSTRUCTION.medication_order.v3` (3.2.1) has no coded element
   for long-term use. `CLUSTER.therapeutic_direction.v1` (1.4.2) has one,
   at0066 Direction duration with at0067 Indefinite and at0068 Indefinite -
   not to be discontinued, but that archetype is not among those of ADR-0005
   and the flattener has no convention for it, so v0.1 does not use it.
5. **Compositions of category `episodic`** have no tier rule in SPEC
   section 6. An entry there gets a tier only from a rule that reads the
   entry; otherwise `EPISODIC-COMPOSITION-NO-RULE` reports it. SPEC section 6
   now says so.
6. **Every record fires at least one rule** under v0.1, so an unassigned
   record always names a reporting rule. A reporting rule can also fire for a
   record that another rule assigns a tier to; the unassigned report lists
   records with an empty tier set and uses `rules_fired` to say why.
7. `recent_days` is 30 and `episode_window_days` is 14, accepted by the fellow
   on 2026-12-13 and subject to clinical review with the supervisor. They live
   in the rule file's `settings` and nowhere else.

### Changes to SPEC made with this record
- Section 6: an entry matched by a Tier 2 rule is in Tier 2 only; `episodic`
  compositions have no tier rule in v0.1 and their entries are reported; the
  two windows and their values are settings of the rule file.
- Section 9: `tier0.recent_days` and `tier0.episode_window` are no longer
  keys of `config/strata.yaml`. A tier assignment must be a function of
  (record, rules, overrides, as_of) (invariant I6); a window read from a
  second place would make it depend on configuration as well, and two homes
  for one number can disagree.

### Where the rule file lives
As for the schema (ADR-0015): `rules/tier_model.yaml` is the file people edit,
`src/ehr_strata/tiers/tier_model.yaml` is a byte-for-byte copy that ships in
the wheel and is what `load_rules()` reads by default, and a test fails if
they differ.

### Dependency
`pyyaml==6.0.4` (MIT, released 2026-11-20) parses the rule file. It is a
runtime dependency; the tests that read `compose.yaml` use the same pin. It
ships no type information; the import carries a `type: ignore`, as for
jsonschema.

Loading is safe loading: the loader is a subclass of `yaml.SafeLoader` and
constructs plain data only. It differs from `yaml.safe_load` in one respect.
PyYAML keeps the last of two equal keys in a mapping without complaint, so a
rule written with two `when` keys would load with the second; the subclass
refuses a mapping that writes the same key twice and names the key and its
line. A merge key (`<<`) may still be overridden by a key written next to it.
A document that contains itself through an alias (`when: &w {all: [*w]}`) is
refused before validation, which would otherwise recurse without end. Both
are reported as `RuleDocumentError`.

## Alternatives
- **`unknown_archetype` from a list of known archetypes outside the rules**
  (a top-level key). Rejected for now: the schema is closed and would have to
  change. Naming the archetypes in a rule needs no change.
- **A known-archetype list in code.** Rejected: tier rules are data.
- **`resolved` true for Inactive as well, decided in the engine.** This was
  the first implementation. Rejected in review: it put the at-code at0027 in
  code, against "tier rules are data". The rule file now combines the two.
- **`has_code` with terminology `HGVS` for the variant rule**, as in the
  contract example. Rejected: a variant result without an HGVS string would
  be missed, and it tests content, not structure.
- **Marking contained archetypes as entries of `codes`.** Rejected: `codes`
  feeds the `shared_code` edges, and every laboratory result would share one.
- **Hereditary entries in Tier 0 or 1 as well as Tier 2.** See decision 1.

## Evidence
- ADL files at `raw.githubusercontent.com/openEHR/CKM-mirror/1801d13/local/archetypes/`,
  read on 2026-12-13: `CLUSTER.problem_qualifier.v2` (2.1.1) for at0001,
  at0003, at0004, at0026, at0027, at0034, at0035, at0077, at0079, at0081,
  at0094; `EVALUATION.problem_diagnosis.v1` (1.7.4) for at0030;
  `INSTRUCTION.medication_order.v3` (3.2.1), whose English term list has no
  long-term or duration code; `CLUSTER.therapeutic_direction.v1` (1.4.2) for
  at0066 to at0068; `OBSERVATION.laboratory_test_result.v1` (1.2.8), whose
  slots at0122 and at0114 accept any CLUSTER. Each entry archetype named in
  the rule file was fetched from that commit and exists there.
- PyPI JSON API, read 2026-12-13: PyYAML 6.0.4, licence MIT, uploaded
  2026-11-20; 6.0.3 was 2025-09-25.
- PyYAML `CHANGES` at tag `6.0.4`
  (`raw.githubusercontent.com/yaml/pyyaml/6.0.4/CHANGES`, read 2026-12-13).
  6.0.4 (2026-11-20): "Fix merge key performance" (pull 937) and "Expose
  libyaml recursion control API (no-op on libyaml < 0.2.6)" (pull 1010).
  6.0.3 (2025-09-25): support for Python 3.14 and free-threading. Nothing in
  either changes what safe loading constructs.
- A wheel built from the branch contains `ehr_strata/tiers/tier_model.yaml`.

## Consequences
- #16 emits the qualifier keys above and never an empty value. The
  `contains:<archetype ID>` key is replaced by the follow-up contract change
  before #16 is written.
- #18 replaces `OverrideSet` and makes `assign` apply overrides.
- The unassigned report reads `tiers` and `rules_fired` as in decision 6.
- A new entry archetype in a template must be added to the list in the rule
  file, or its entries are reported as unknown once they are no longer recent.
- A change to the rule file means changing both copies together.
- Decisions 1, 2, 4, 5 and 7 are modelling choices for clinical review.

## Status
Accepted 2026-12-13.
