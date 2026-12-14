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
| `direction_duration` | `CLUSTER.therapeutic_direction.v1` at0066 (added by #111) | at0067 Indefinite, at0068 Indefinite - not to be discontinued |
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

## Amendment of 2026-12-13: one list of known archetypes, `contains_archetype`, and Tier 2 kept apart by construction (#69)
This section makes the follow-up contract change announced above under "A
cluster archetype inside an entry". Where it contradicts the text above, this
section holds; the text above is left as it was written.

### `contains:` is gone
The qualifier convention `contains:<archetype ID>` = `"true"` is withdrawn.
A qualifier key that starts with `contains:` has no special meaning: it is an
ordinary qualifier, read only by a `qualifier` predicate that names it, and
the flattener (#16) does not emit it. The row for it in the table of
qualifier keys no longer applies. The engine has no knowledge of the prefix;
a test checks that its source does not contain it.

### Predicates
| Predicate | True when |
|---|---|
| `contains_archetype` | some ID in `contained_archetypes` matches the pattern as a whole string, with the syntax and meaning of `archetype`. With `contained_archetypes` empty it is false, even for `*`. It never reads the entry's own archetype, and `archetype` never reads a contained one |
| `unknown_archetype` | the entry's `provenance.archetype_node_id` matches no pattern of the top-level `known_archetypes` list (replaces the definition above) |

**One definition of "known".** The text above made an archetype known when
any rule named it, while the composition rules read a second list, the YAML
alias under `T0-EVENT-IN-EPISODE`. The two could disagree. A reviewer
reproduced the consequence: a rule naming `openEHR-EHR-ACTION.procedure.v1`,
which was not in the alias list, made that archetype known, so the
unknown-archetype rules passed its entries by, the composition rules did not
apply, and an old procedure entry came out with `tiers=[]` and
`rules_fired=()`, unreported (against I5).

Now an archetype is known if and only if it matches a pattern of
`known_archetypes`. Naming it in a rule, or containing it, does not make it
known. Without the key every archetype is unknown. In the rule file the
composition rules test `unknown_archetype: false` instead of an alias list,
so they and the two unknown-archetype rules read the same list, and a record
that is not hereditary is either known (composition rules) or unknown
(unknown-archetype rules).

### Two checks when a rule set is built
`RuleSet.from_document` (and so `load_rules`) runs them on the compiled rules,
after `validate_rule_document`, and reports every failure in one
`RuleDocumentError`, each problem starting with the rule's place
(`rules[3].when: ...`). They are made there and not in
`validate_rule_document` because they compare compiled conditions, with
`$recent_days` and `$episode_window_days` already replaced by their values.

1. **Every archetype pattern a rule names is accounted for.** Each `archetype`
   pattern anywhere in a rule, inside a `not` included, must be covered by a
   pattern of `known_archetypes` or by an `archetype` pattern of a rule that
   assigns Tier 2. "Covered" means every ID the pattern matches is matched by
   the other: `openEHR-EHR-OBSERVATION.*` covers
   `openEHR-EHR-OBSERVATION.pulse.v*`, not the reverse. The comparison reads
   the narrower pattern as text, its `*` matchable only by a `*` of the wider
   one; it is never wrong when it says yes and can say no to a pattern that a
   finer comparison would accept, in which case the author lists the pattern
   as written. Tier 2 patterns count because their records are in Tier 2 only
   (check 2), and the exclusion in every other rule must name them.
   `contains_archetype` patterns are not checked: they name what is inside
   an entry, not entry archetypes. This closes the hole above at load time:
   the same rule now fails to load and says to add the archetype to
   `known_archetypes`.
2. **Tier 2 is exclusive by construction.** A rule that assigns Tier 2
   assigns no other tier. The condition of every rule that assigns Tier 0 or
   Tier 1 must exclude, by its form, the condition of every Tier 2 rule; a
   rule with `assign: []` is not checked, since it can put no record in a
   tier. "Excludes by form" (`_excludes` in the engine) is: the rule's
   condition contains, reached through `all` and through every branch of an
   `any`, a `not` whose condition the Tier 2 condition implies by form. "Implies
   by form" (`_implies`) is equality of compiled conditions, a pattern covered
   as in check 1, and the combinators taken apart in the directions that keep
   the answer sound (`a` implies `any[...]` if it implies one branch,
   `any[...]` implies `b` if every branch does, and so on).

   From these two rules: if a Tier 2 rule matches a record, every Tier 0 and
   Tier 1 rule is false for it, and the Tier 2 rule assigns only Tier 2, so the
   record's tiers are exactly {2}. **This holds for every rule file that
   loads, not only the shipped one.** A property test builds random rule sets
   from random conditions and checks it on random records; conditions written
   in the intended form (the rule's own condition and a `not any[...]` of
   every Tier 2 condition, nested in `all` or in every branch of an `any`) must
   always load.

   **Limits, stated plainly.**
   - The check is sound, not complete. Some rule files that are safe are
     refused: two leaves that cannot both be true are not recognised as
     exclusive (`subject_is_relative: false` does not count as excluding
     `subject_is_relative: true`), nor are conditions that are equivalent but
     written differently beyond the rules above. The remedy is to write the
     exclusion as a `not` of the Tier 2 condition. A test pins this.
   - The guarantee is about rules. It does not cover overrides (#18), which
     must keep Tier 2 exclusive themselves.
   - It protects records that a Tier 2 rule matches. A hereditary entry that
     no Tier 2 rule recognises is not protected: that depends on the rule file
     naming the right archetypes and on the flattener filling
     `subject_is_relative`, `provenance.archetype_node_id` and
     `contained_archetypes` correctly. The fail-open residual risk recorded
     above therefore remains at the flattener, but it is now a required, typed
     field with one meaning, which #16 tests, instead of a key and a value in
     a string map.

### Versions and specialisations of the hereditary archetypes
A specialised archetype's ID is written `<parent concept>-<own concept>`, with
the parent's RM type: verified against the CKM mirror at commit `1801d13` on
2026-12-13 (a treeless clone of `github.com/openEHR/CKM-mirror`, files read
with `git show`). Of its 691 `.adl` files (661 under `local/archetypes`, 30
under `remote/`; there are no ADL 2 `.adls` files), 94 have a `-` in the
concept, and every one of the 94 has a `specialise` section naming a parent
whose concept is its own less the last `-` part and whose RM type is its own;
for example `openEHR-EHR-OBSERVATION.fluid_output-blood.v0` specialises
`openEHR-EHR-OBSERVATION.fluid_output.v1`, and
`openEHR-EHR-CLUSTER.imaging_exam-lesion-adnexal_mass.v0` specialises
`openEHR-EHR-CLUSTER.imaging_exam-lesion.v0`. The count was made on the
archetype ID declared in each file (it equals the file name in all 691), with
the concept taken as the text between the first `.` and the final `.v<n>`, in
any letter case and for `openEHR-DEMOGRAPHIC` archetypes as well as
`openEHR-EHR` ones; two of the 94 have capitals, `OBSERVATION.das28-CRP.v0`
and `OBSERVATION.fact_g-Hep.v0` (an earlier count of 92 missed them). The
mirror holds one version of each hereditary archetype,
`EVALUATION.family_history.v2` and `CLUSTER.genomic_variant_result.v1`, and
no specialisation of either; the IDs of other versions and specialisations in
the tests are made up and say so.

`family_history.v*` matches every version (the `*` matches dots too, so a
three-part version would also match; none is in the mirror) but no
specialisation, because the `.` after the concept is literal. Rule file 0.2
therefore names both `...family_history.v*` and `...family_history-*.v*`, and
the same two forms of `CLUSTER.genomic_variant_result`. A bare
`family_history*` was not used: it would match any concept that starts with
those letters, an archetype that is not family history included.

The mirror also has nine further variant clusters, from
`CLUSTER.genomic_conversion_variant.v1` to
`CLUSTER.genomic_substitution_variant.v1`. ADR-0005 does not use them and the
rules do not name them; an entry that contained one of them without a
`genomic_variant_result` would not be in Tier 2. The same holds for
`openEHR-EHR-OBSERVATION.family_history_screening_questionnaire.v1`, also in
the mirror: no Tier 2 pattern matches it (its RM type is OBSERVATION and its
concept is not `family_history`), and it is not in `known_archetypes`, so
an entry of it whose subject is the patient is an unknown archetype: Tier 0
under `UNKNOWN-ARCHETYPE-RECENT` when recent, otherwise reported. Whether
these should be in Tier 2 is left for clinical review.

### Rule file 0.2
- `version: "0.2"`.
- `known_archetypes` lists the fourteen entry archetypes of ADR-0005, the
  list that was the alias under `T0-EVENT-IN-EPISODE`. Family history is not
  in it.
- The composition rules use `unknown_archetype: false`.
- `T2-GENOMIC-VARIANT` uses `contains_archetype` (any version, any
  specialisation), `T2-FAMILY-HISTORY` covers specialisations as well, and
  the shared exclusion `*not_hereditary` is the three Tier 2 conditions,
  written once with anchors and reused by the Tier 2 rules themselves.
- Outcomes for entries of the fourteen known archetypes that are not
  hereditary are unchanged.

### Alternatives considered
- **Keep "known" as "named by some rule" and add the top-level list for the
  composition rules.** Rejected: two definitions are exactly what let the
  procedure entry fall through.
- **Let the engine drop Tier 0 and Tier 1 whenever a Tier 2 rule fires.**
  Simpler and fail-closed for any rule file, but it is tier logic in code
  (rules are data), and `rules_fired` would list rules whose tiers were then
  ignored. Rejected for the check at load time, which keeps the outcome a
  plain union of what the fired rules say.
- **Recognise contradictory leaves** (`subject_is_relative: true` against
  `false`, two different `rm_type` values) as exclusive. Sound, but more
  cases to get right for no need of the shipped file; deferred.
- **Make the checks part of `validate_rule_document`.** Rejected: they need
  compiled conditions with settings resolved, which belongs to the engine.

## Amendment of 2026-12-14: Tier 1 by entry archetypes and qualifiers (#111)

### Problem
ADR-0005 found that, at CKM mirror commit `1801d13`,
`COMPOSITION.problem_list.v2`, `COMPOSITION.medication_list.v1`,
`COMPOSITION.health_summary.v1`, `COMPOSITION.encounter.v1` and
`COMPOSITION.family_history.v0` fix the category to `event` (433); only the
drafts `care_plan.v0`, `advance_care.v0` and `therapeutic_precautions.v0`
allow `persistent` (431), and a template cannot widen that. `T1-PERSISTENT`
and `T1-LONG-TERM-MEDICATION` of rule file 0.2 required
`composition_category: persistent` and so never fired on CKM-conformant data;
the exclusion `not: {composition_category: persistent}` of
`T0-ACTIVE-PROBLEM` never excluded anything.

### Decision
The project owner decided on 2026-12-14 that Tier 1 is decided by entry
archetypes and qualifiers, not by constraining templates to `persistent`
composition categories. Rule file 0.3:

1. **`T1-PERSISTENT` is removed.** In its place
   `T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY` puts every entry of
   `EVALUATION.adverse_reaction_risk.v2` and `EVALUATION.medication_summary.v1`
   in Tier 1, in a composition of any category: both record a standing fact
   rather than an episode. No other archetype is Tier 1 by itself; a
   problem/diagnosis needs a qualifier.
2. **Long-term medication has a coded basis.** `T1-LONG-TERM-MEDICATION`
   fires for `INSTRUCTION.medication_order.v3` whose qualifier
   `direction_duration` is at0067 Indefinite or at0068 Indefinite - not to be
   discontinued. The key comes from `CLUSTER.therapeutic_direction.v1`
   (revision 1.4.2, published) item at0066 Direction duration, directly under
   the cluster root, a `DV_CODED_TEXT` with exactly those two local codes
   (or a `DV_DURATION`, `DV_INTERVAL<DV_DURATION>` or `DV_TEXT`, which give no
   key). The cluster sits in the order's slot at0177 "Structured dose and
   timing directions"
   (`/activities[at0001]/description[at0002]/items[at0177]`), which admits
   `CLUSTER.therapeutic_direction(-...)*.v1`. All read from the ADL files of
   the mirror at `1801d13`. `src/ehr_strata/canonical/extraction.yaml` gains
   the key. This replaces decision 4 of the v0.1 rule file. Two directions with
   different coded durations keep the first and report `conflicting_qualifier`
   (ADR-0021).
3. **`T0-ACTIVE-PROBLEM` excludes Chronic (at0079) and Ongoing (at0035)
   problems** instead of persistent compositions: those are Tier 1 by
   `T1-CHRONIC-OR-ONGOING-PROBLEM`, which is what "not on the persistent
   problem list" meant. An Acute-on-chronic problem is still current through
   `T0-T1-ACUTE-ON-CHRONIC`; a recent chronic problem is still current
   through `T0-EVENT-IN-EPISODE`.
4. **No active-status Tier 1 condition.** Active (at0026) says that a problem
   is not over, not that it is chronic; Tier 0 `current` already holds active
   problems whatever their age. A Tier 1 rule on Active alone would put every
   acute active problem in Tier 1. Not added.
5. **`PERSISTENT-COMPOSITION-NO-RULE`** reports an entry of a known archetype
   in a persistent composition that no entry rule assigns a tier to, as
   `EPISODIC-COMPOSITION-NO-RULE` does for episodic ones, so every record
   still fires at least one rule (I5).
6. No Tier 1 rule reads `composition_category`; a test checks this.
   `version: "0.3"`.

### Before and after
Each known archetype and six qualifier combinations, in each category, one
day and 400 days before `as_of` (120 synthetic records from
`tests/unit/tiers/tier_factory.py`): 44 change. In `event` compositions, the
only category the CKM compositions allow:
- adverse reaction risk, medication summary, and medication orders with an
  indefinite direction gain Tier 1;
- an old Active problem that is Chronic or Ongoing goes from Tier 0 `current`
  to Tier 0 `past` (it stays in Tier 1).
In `persistent` compositions every entry loses the Tier 1 it had from
`T1-PERSISTENT` unless an entry rule gives it one, and an Active problem there
becomes Tier 0 `current`. In `episodic` compositions adverse reaction risk,
medication summary and long-term orders gain Tier 1, and an Active Chronic or
Ongoing problem loses Tier 0. Every index must be rebuilt (or `strata retier`
run) before any evaluation.

### For clinical review
That every adverse reaction risk and medication summary is Tier 1 whatever
its status; that an old active chronic problem is not an entry point
(`current`) of Tier 0. The alternative to 3, dropping the exclusion so every
active problem is current, keeps the 0.2 outcome on event data and was not
chosen because it leaves no difference between an active chronic problem and
an acute one.

### Alternatives considered
- **Key Tier 1 on the composition archetype** (`problem_list`,
  `medication_list`): not chosen; the owner's decision names entry archetypes
  and qualifiers, the tier would depend on where an entry was filed, and the
  same entry archetypes sit in the patient summary.
- **A local specialisation of the composition archetypes with category 431**:
  not chosen; the owner's decision rules out constraining templates to
  `persistent`, and it would leave CKM conformance.
- **`EVALUATION.medication_summary.v1` for long-term medication** instead of
  the order's direction duration: it is in Tier 1 by itself under 1, but a
  long-term order recorded without a summary would be missed.

## Amendment of 2026-12-14 (second): Tier 1 from the IPS draft template (#120)

### Problem
The only template with clinical content that EHRbase 2.40.0 commits is the
2020 IPS draft, CKM `1013.26.376` (ADR-0024). It is built on superseded
archetypes. Its allergy entry is `openEHR-EHR-EVALUATION.adverse_reaction_risk.v1`,
which rule file 0.3 did not know: a recent allergy landed in Tier 0 through
UNKNOWN-ARCHETYPE-RECENT, an old one was unassigned, and no entry of the
template reached Tier 1.

### What the template carries
The template's problem/diagnosis entries (sections Problem List, Past History
of Illnesses and Functional Status) hold `CLUSTER.problem_qualifier.v1` with
four elements only, read from the OPT and from EHRbase's web template:

| Element | Codes allowed by the template |
|---|---|
| `at0003` Active/Inactive? | Active `at0026`, Inactive `at0027` |
| `at0083` Resolution phase | Resolved `at0084`, `at0097` ("Relapsed") |
| `at0089` Remission status | `at0090` ("In remission") |
| `at0071` First occurrence? | coded, `at0096` ("Recurrence") |

`at0096` and `at0097` are not defined in `problem_qualifier.v1` at its last
mirror commit `3a02ff48` (`third_party/ckm/ATTRIBUTION.md`), and `at0071` is
a DV_BOOLEAN in the archetype. **This template carries no course label
(`at0077`) and no episodicity (`at0001`), so no problem can reach Tier 1 from
it.** The v1 ADL at `3a02ff48` (revision 1.0.2) defines both with the same
codes and paths as v2 (Chronic `at0079`, Acute-on-chronic `at0094`, Ongoing
`at0035`), but there is nothing in the template for a rule to match, so no
v1 qualifier rule and no v1 extraction key is added.

### Decision
The project owner approved on 2026-12-14 that rule file 0.4 lists
`openEHR-EHR-EVALUATION.adverse_reaction_risk.v1` under `known_archetypes`
and in T1-ADVERSE-REACTION-OR-MEDICATION-SUMMARY beside v2. The archetype ID
was read from the ADL at CKM mirror commit `f50b6225` (2023-09-11, revision
1.2.3, deprecated), the last commit that held it; the rule reads no at-code
of it. One committed IPS composition now reaches Tier 0 (the problem and the
body weight), Tier 1 (the allergy) and Tier 2 (an entry about a relative).
Medications stay out of reach until a template on current archetypes exists
(ADR-0024 option (c)).

### Alternatives considered
- **A v1 problem-qualifier rule and extraction keys**: not chosen; the
  template has no element for them to read.
- **A wildcard `adverse_reaction_risk.v*`**: not chosen; only the two
  versions read from the mirror are named.
