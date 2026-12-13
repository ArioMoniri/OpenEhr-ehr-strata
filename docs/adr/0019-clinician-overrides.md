# ADR-0019: Clinician overrides: a YAML file under version control, keyed on versioned object ID and entry path, never out of Tier 2

## Problem
A clinician must be able to pin one entry to a set of tiers when the rules
file it wrongly, and the assignment must show that an override decided it:
who, when, why, and what the rules would have said (issue #18). SPEC
section 7 names `OverrideSet` in the signature of `assign` without defining
it; ADR-0015 defined `OverrideRef` and left the rest to this issue. Three
things had to be settled: where overrides are stored (rule 1: the index is
derived and may be dropped at any time, so it cannot be the only copy), what
an override is keyed on, and what an override may do with Tier 2 (rule 6,
invariant I4: Tier 2 is readable only with the Tier 2 scope).

An override is a filing decision about where a record is kept for retrieval.
It is not a diagnosis, a treatment recommendation or any other clinical
advice (rule 4), and nothing in this design reads it as one.

## Decision

### Storage: a YAML file under version control
Overrides are kept in one YAML file, read by `load_overrides(path)` in
`ehr_strata.tiers.overrides`. The file is plain data:

```yaml
format: 1
overrides:
  - override_id: OVR-0001
    versioned_object_id: 8849182c-82ad-4088-a07f-48ead4180515
    entry_path: "/content[openEHR-EHR-SECTION.adhoc.v1]/items[0]"
    archetype_id: openEHR-EHR-OBSERVATION.blood_pressure.v2   # optional guard
    tiers: [0]
    band: past
    author: clinician-01
    time: 2026-11-30T14:00:00Z
    reason: Filed with the current episode for retrieval.
```

(The identifiers above are synthetic, the ones the unit tests use.)

- `format` is the integer 1. Any other value, an unknown top-level key, or
  `overrides` that is not a list is refused.
- Every entry has `override_id`, `versioned_object_id`, `entry_path`,
  `tiers`, `author`, `time` and `reason`; `band` is required when tier 0 is
  pinned and forbidden otherwise, as in `TierAssignment` (ADR-0015, invariant
  6). `archetype_id` is optional (see "Positional paths and the archetype
  guard"). Unknown fields are refused.
- `override_id`, `author` and `reason` are non-empty and not only white
  space. `time` is an ISO 8601 date and time with a UTC offset:
  `2026-11-30T14:00:00Z` or `+01:00`. A date alone, a time without an offset
  and a number are refused; pydantic's lax mode would read `1764511200`, the
  string `"1764511200"` or YAML's integer `20261130` as a Unix timestamp, so a
  validator accepts only a `datetime` or an ISO string. `tiers` is a list of the
  integers 0, 1 and 2 (`true`, `"1"` and `1.0` are refused).
- `versioned_object_id` is a UUID in its canonical form, 8-4-4-4-12
  hexadecimal digits with hyphens, in either case, and is normalised to lower
  case. `urn:uuid:` prefixes, braces, the form without hyphens and
  surrounding white space are refused, although Python's `UUID` would take
  them: the file should spell an ID as EHRbase does, so that it can be found
  with a text search.
- The file is read with the same safe YAML loader as the rule file
  (ADR-0016), now in `ehr_strata.tiers._yaml`: a key written twice in one
  mapping is refused, and so is a recursive alias. A document whose aliases
  expand to more than `MAX_EXPANDED_VALUES` (100,000) values is refused too
  ("billion laughs": an 8-level alias file of under 500 bytes expands to 10^9
  strings). PyYAML shares aliased values instead of copying them, so parsing
  such a file is cheap; the expansion matters to every later walk over the
  document. The check counts each value as often as it appears but visits
  each distinct value once, so it is linear in the file. The limit holds for
  rule files as well; the shipped rule file is far below it. Before this, the
  recursive-alias check alone re-walked shared values and did not finish on
  such a file, in both loaders.
- Every problem is reported at once; a problem with one entry starts with
  `overrides[<index>] (<override_id>)`.
- The pipeline reads the file named by the setting `tiers.overrides_file`
  (SPEC section 9). Without the setting there are no overrides (`EMPTY`).

The file sits next to the rule file in the same kind of repository and is
changed the same way: by a reviewed commit. Git gives what an override needs
beyond its own fields: who changed the file, when, and every earlier state.

### Key: versioned object ID and entry path
An override names the composition by its versioned object ID, the UUID
without `::system::version`, and the entry by its archetype path. A record
matches when the object ID part of `provenance.composition_uid` and
`provenance.entry_path` are equal to the override's (the UUID compared as a
UUID, so case does not matter; the path compared exactly). The creating
system and the version are not compared, so the override applies to version
2 of the composition, and to every record derived again in a rebuild. A full
version UID in the file is refused with a hint. This is the same pair
`record_id` is derived from (SPEC section 7), but written out: a reviewer can
read the file, and a file does not depend on how the hash is spelled
(ADR-0015, point 9).

### Positional paths and the archetype guard
An entry path is positional: `/content[openEHR-EHR-SECTION.adhoc.v1]/items[0]`
names whatever entry stands first in that section. If a new version of the
composition puts another entry there, the override's key still matches, and
without a guard the override is applied to that other entry, silently. A
test pins this behaviour. If the other entry is one the rules put in Tier 2,
the Tier 2 rule above still holds and `assign` raises `OverrideConflictError`.

An override may therefore record `archetype_id`, the archetype ID of the
entry it was made for. When it is set and the record at the key has another
`provenance.archetype_node_id`, `assign` raises `OverrideMismatchError` (a
`ValueError`, not an `OverrideConflictError`) naming the override, both
archetype IDs, the path and the composition version, before the Tier 2 check.
The override is not applied. Raising, rather than leaving the record to the
rules, is the conservative choice for the same reason as for Tier 2: the
clinician's decision must not disappear without anyone seeing it. The guard
catches a different kind of entry; it cannot tell two entries of the same
archetype apart (two blood pressure readings swapping places). It is
optional, so that an override can be written without it, and recommended.
It lives only in the override file: `OverrideRef` and `TierAssignment` are
unchanged. Making it required, or keying on something more stable than the
position (the entry's `uid`, where the templates set one), is future work.

### Duplicates are refused
Two overrides for the same entry, or two with the same `override_id`, are
refused, in a file and in an `OverrideSet` built directly. "Latest wins" was
rejected: a merge of two branches could leave two entries for one record and
silently keep one, and the time in an entry is what the author wrote, not
when the file changed. To change an override, edit it; the history keeps the
old one.

### What the assignment shows
`assign(record, rules, as_of, overrides)` evaluates the rules as before
(ADR-0016) and applies the override for the record's entry last (SPEC
section 5, step 4). The override's `tiers` and `band` replace the rules';
`override` is the `OverrideRef` (id, author, time, reason); `rules_fired`,
`rules_version`, `as_of` and `record_id` are those of the rule result. The
tiers and band the rules would have given are a function of `rules_fired`
under the rule file of `rules_version` (the union of their `assign`, and
`combine_bands` over their bands), so the assignment says what the rules
said without a new field.

**No contract change.** `TierAssignment` and `OverrideRef` stay as ADR-0015
defined them; the contract already allows `rules_fired` beside an override
and an override that alone justifies tiers. If a reader later needs the
rules' tiers without the rule file, that is a new field and a new ADR.
SPEC section 7 gains the definition of `OverrideSet`, which it named but did
not define.

`assign` stays pure (invariant I6): the override set is an immutable value
argument, and the lookup reads nothing else. An override applies whatever
`as_of` is. Applying it only when `time <= as_of` was considered and
rejected: the time records when the decision was made, and a few seconds of
clock difference between the author and the pipeline would silently drop it.

### Tier 2: in, never out
The structural guarantee of ADR-0016 (a record a Tier 2 rule matches is in
Tier 2 only) is about rules. Overrides keep Tier 2 apart themselves:

1. **An override that pins tier 2 pins tier 2 alone.** `[2, 1]` is refused
   when the file is read.
2. **An override never takes a record out of Tier 2.** When the rules put a
   record in Tier 2 and its override pins anything but `[2]` (including
   `[]`), `assign` raises `OverrideConflictError` (a `ValueError`) naming the
   override, the record and the rules that fired. The override is neither
   applied nor dropped silently, and `assign` returns no assignment for the
   record.
3. **An override may move a record into Tier 2**, alone.

This is the conservative choice. Tier 2 is a separate index readable only
with the Tier 2 scope (rule 6). An override that moved a family history or a
variant result into Tier 0 or 1 would show it to every caller without that
scope, on the word of one entry in a file; an override that unassigned it
would put it in the unassigned report. Refusing loudly makes the conflict a
decision for whoever owns the rule file and the access model, not a side
effect of filing. Moving a record into Tier 2 only narrows who can read it.
The cost: a record that a Tier 2 rule matches wrongly (say a family history
entry that is about the patient) cannot be corrected by an override; the rule
file, or the flattener, has to change. A rebuild with such an override stops
with an error that says which override to remove.

**For clinical review** (with the supervisor):
- Should a clinician ever be able to move a record out of Tier 2, and if so,
  under which role, and does the record then need the Tier 2 scope's consent
  model?
- Should pinning tier 0 also pin the band? Here it does: the band is part of
  the override, so a pinned record does not move between `current` and
  `past` as time passes (ADR-0013).
- Is unassigning a record (`tiers: []`) a filing decision a clinician should
  be able to make, given that it removes the record from retrieval?
- An entry path is positional, so an override can follow its position onto
  another entry in a new version of the composition. Should the archetype
  guard be required, and should a mismatch stop a rebuild (as now) or leave
  the record to the rules and report the override?

### What the file holds, here and in a real deployment
In this repository only synthetic identifiers ever appear in an override
file, in test fixtures; rule 3 forbids anything else. No override file is
committed with the package.

A versioned object ID is a random UUID and says nothing by itself. In a real
deployment it is still personal data: with access to the CDR it identifies a
patient's composition. `reason` is free text and can say something clinical,
`author` identifies a clinician, and an override that pins `[2]` says that a
record is hereditary. A real deployment must therefore keep its override file
in a private repository whose readers are no wider than the CDR's, with
overrides that pin or touch Tier 2 readable only by holders of the Tier 2
scope (for example a second file read only by the Tier 2 writer). `author`
should be an opaque user identifier, not a name, and `reason` should say why
a record is filed where it is, not restate the record. A public repository,
like this one, must never hold a real deployment's override file.

## Alternatives
- **ITEM_TAG on the composition** (openEHR-side). The fit is close: a tag's
  `target` is the versioned object ID and `target_path` a path inside the
  composition, exactly the key chosen here, and the tag lives in the CDR,
  which rule 1 prefers. Rejected for now, for three reasons verified against
  EHRbase 2.40.0 and this project's client (`docs/openehr-client.md`,
  `ehr_strata.openehr.models.ItemTag`): the endpoints are experimental, under
  `/rest/experimental/tags/...`, and off unless EHRbase is started with
  `ehrbase.rest.experimental.tags.enabled`; a tag has `key`, `value`,
  `target`, `target_path`, `owner_id` and `target_type` but no author, time or
  reason, which would have to be packed into `value` as an encoded string;
  and finding every override would take one request per composition, or an
  AQL path over tags that was not verified. Whether EHRbase keeps a history
  of tag changes was not verified either. When ITEM_TAG is stable, the key
  chosen here maps onto it without a change, and a later ADR can move the
  store; `OverrideSet` does not care where its overrides came from.
- **A composition per override, or FOLDER details.** A composition needs a
  template and an archetype that records a filing decision; FOLDER `details`
  is an archetyped structure too. Either would mean authoring an archetype
  for this project or misusing one for a meaning it does not have, and
  CLAUDE.md forbids inventing archetypes and paths. It would also make an
  index decision part of the patient record, versioned with clinical content,
  which overstates what an override is.
- **Only in the index.** Breaks rule 1: dropping the index would lose every
  override.
- **Keyed on `record_id`.** Equivalent, but opaque to a reviewer and tied to
  a hash whose spelling is not fixed yet (ADR-0015, point 9).
- **Keyed on the version UID.** Would stop applying at the next version of
  the composition, which the issue rules out.
- **"Latest wins" on duplicates.** See above.
- **Ignoring an override that would leave Tier 2, keeping the rule result.**
  Safe for access control, but it hides a clinician's decision. Refusing is
  as safe and visible.

## Consequences
- Overrides survive dropping the index, a rebuild and a new composition
  version. They follow the entry's position, not the entry: if a new version
  moves the entry, the override applies to whatever entry now stands at its
  path, or to nothing if no entry does. With `archetype_id` set, another kind
  of entry at the path is refused with `OverrideMismatchError`; without it
  the override is applied to that entry silently. A report of overrides that
  match no record, or whose guard fails, is future work for the pipeline
  that reads the file.
- A rebuild with an override that would take a record out of Tier 2 stops
  with `OverrideConflictError`, and one whose archetype guard fails stops
  with `OverrideMismatchError`, until the override or the rules change.
- A rule or override file whose aliases expand to more than 100,000 values
  is refused.
- `ehr_strata.tiers` exports `Override`, `OverrideSet`, `EMPTY`,
  `load_overrides`, `OverrideDocumentError`, `OverrideConflictError` and
  `OverrideMismatchError`. The
  placeholder `OverrideSet` in the engine (ADR-0016) is replaced; `assign`'s
  signature is unchanged.
- No new dependency: the file is read with PyYAML 6.0.4 (ADR-0016) and
  validated with pydantic, both already pinned.

## Status
Proposed. The Tier 2 policy and the four questions above are to be shown to
the supervisor for clinical review.
