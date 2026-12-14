# ADR-0025: Deterministic EHR and composition IDs in the cohort loader

## Status
Proposed (issue #13).

## Problem
The loader must be idempotent and resumable (issue #13), and the manifest must
be rebuildable from the plan and the CDR alone (project rule 1). If EHRbase
assigned the IDs, a second load could only find what it wrote by a lookup
table outside the CDR, or by matching content.

## Decision
`ehr_strata.data.loader` derives every ID from the cohort and generator IDs:

- EHR ID: `uuid5(LOADER_NAMESPACE, "ehr/<recipe>/<seed>/<patient>")`;
- composition versioned object ID:
  `uuid5(LOADER_NAMESPACE, "composition/<recipe>/<seed>/<patient>/<composition>")`,
  committed as the OBJECT_VERSION_ID `<id>::<system_id>::1`.

`LOADER_NAMESPACE` is the fixed UUID `6b1f2d0e-6c55-5b8e-9a43-2f0c7d1e9a10`.
The recipe name and every generator ID must match the evaluation contract's
ID pattern `^[A-Za-z0-9][A-Za-z0-9._-]*$`. That pattern has no `/`, so two
different inputs cannot give the same name. The `ehr` and `composition`
prefixes keep EHR IDs and composition IDs apart.

The system ID is the one the EHR reports (`Ehr.system_id`). On the stack,
EHRbase 2.40.0 answers 422 to a supplied composition UID whose system ID is
not its own ("Mismatch of creating_system_id"). It also answers 422 to a
bare HIER_OBJECT_ID ("is not a ObjectVersionId").

Before it writes anything, the loader looks it up by its ID. A composition
that is already there is kept as it is, and its content is not compared: if
a plan changes the content for an existing generator ID, the change is
ignored. A changed recipe needs a new recipe name or seed. A deleted
composition stops the load, because its ID cannot be reused.

## Consequences
- Loading twice writes nothing new, and a load that stopped part way can be
  resumed. The manifest is the same on every load and on every stack with the
  same system ID.
- The namespace and the name format are part of every stored ID. Changing
  either one gives every EHR and composition a new ID, so the CDR has to be
  reloaded from scratch.
- The loader relies on EHRbase accepting client-supplied UIDs with its own
  system ID. A different CDR, or a later EHRbase that refuses them, needs a
  new decision.

## Alternatives
- **Server-assigned UIDs with a lookup by subject and content.** Not
  rebuildable without matching content, and fragile.
- **Feeder audit or composition tags as the key.** Needs an AQL lookup per
  composition, and tags are experimental in EHRbase (ADR-0020).
