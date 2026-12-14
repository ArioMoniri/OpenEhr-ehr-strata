"""Load a cohort into EHRbase and record what went where (issue 13, SPEC section 5).

**Input.** A :class:`CohortPlan`: the cohort's recipe, seed and size, and per
synthetic person a :class:`PlannedPatient` with its generator ID and its
compositions, each a :class:`PlannedComposition` with its own generator ID,
the canonical JSON from a builder, the episode it belongs to and the texts
that mark its filler entries. Building the plan (Synthea conversion, the
hereditary generator, recipes) is not the loader's job (issue 14).

**Idempotent and resumable.** Every ID the loader writes is derived from the
cohort and the generator IDs, so loading the same plan again finds what is
there instead of writing it again:

- one EHR per patient, with the ID ``uuid5(LOADER_NAMESPACE, "ehr/<recipe>/<seed>/<patient>")``
  and an EHR_STATUS subject whose external ID is the patient generator ID in
  the namespace ``ehr-strata/<recipe>/<seed>``;
- one composition per planned composition, committed with the versioned
  object ID ``uuid5(LOADER_NAMESPACE, "composition/<recipe>/<seed>/<patient>/<composition>")``
  and the EHR's system ID, version 1 (EHRbase 2.40.0 accepts a supplied
  ``OBJECT_VERSION_ID`` whose system ID is its own);
- one directory per EHR, holding the folder ``EPISODE_PARENT`` with one
  sub-folder per episode. A composition already filed is not filed again,
  and the directory is only written when something is missing.

The recipe and every generator ID must match ``ID_PATTERN`` (the evaluation
contract's ID pattern, which has no ``/``), so no two names can coincide; the
kind prefix keeps EHR and composition IDs apart. The scheme is ADR-0025.

The loader never compares content: if the plan's content for a generator ID
changes, the composition already in the CDR is kept and the change is
ignored. A changed recipe needs a new recipe name or seed.

A load that stops part way leaves only complete EHRs, compositions and folder
versions, and loading the plan again carries on from there. A composition of
the plan that was deleted in the CDR stops the load: its ID cannot be reused.

**Episodes.** Event compositions (category 433) are filed into the episode
FOLDER named by their ``episode``, a direct sub-folder of ``EPISODE_PARENT``
(ADR-0020 amendment: #31 passes the same ``episode_parent``). Episode names
are copied into public edge evidence, so they must not encode hereditary
information; they may not hold ``/``. Compositions of other categories are
not filed, and must have no episode.

**Manifest.** :class:`LoadManifest` maps every patient generator ID to its
EHR ID and every composition generator ID to its EHR ID and composition
version UID, as EHRbase returns them, and records each patient's episodes and
the filler entries (the entries that only fill a template's mandatory
sections, ``ips_filler_texts``) so that ground truth and evaluation can
exclude them. :meth:`LoadManifest.eval_view` is the
``ehr_strata.contracts.eval.Manifest`` that evaluation reads; ground truth
gets UIDs from nowhere else. Everything in the manifest can be recomputed
from the plan and the CDR, so the file can be deleted and the load run again
(project rule 1).

**Rejections.** A composition EHRbase rejects (a validation error) raises
:class:`CompositionRejected` with its generator ID; nothing after it is
written.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, Field

from ehr_strata.canonical import flatten
from ehr_strata.contracts.eval import CohortRef, Manifest, ManifestEntry
from ehr_strata.contracts.links import EntryRef
from ehr_strata.data.builders import WebTemplate
from ehr_strata.data.builders.draft import fixed_texts
from ehr_strata.data.families.load import NO_ALLERGY
from ehr_strata.openehr import CompositionVersion, Ehr, OpenEhrClient
from ehr_strata.openehr.errors import NotFoundError, ValidationError

__all__ = [
    "EPISODE_PARENT",
    "ID_PATTERN",
    "LOADER_NAMESPACE",
    "CohortPlan",
    "CompositionRejected",
    "LoadManifest",
    "PlannedComposition",
    "PlannedPatient",
    "composition_object_id",
    "ehr_id_of",
    "ips_filler_texts",
    "load_cohort",
    "read_manifest",
    "subject_namespace",
    "write_manifest",
]

LOADER_NAMESPACE = UUID("6b1f2d0e-6c55-5b8e-9a43-2f0c7d1e9a10")
"""Namespace of the loader's deterministic EHR and composition IDs.

A fixed UUID chosen for this project; changing it changes every ID."""

EPISODE_PARENT = "episodes"
"""Folder path, below the root, of the folder whose sub-folders are episodes."""

EVENT_CATEGORY = "433"
"""openEHR terminology code of the composition category "event"."""

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
"""What a recipe name and a generator ID must match (``contracts.eval`` IDs)."""

_ROOT_NAME = "root"
_FOLDER_ARCHETYPE = "openEHR-EHR-FOLDER.generic.v1"


class CompositionRejected(Exception):
    """EHRbase rejected a composition of the plan; the load stopped there."""

    def __init__(self, generator_id: str, cause: Exception) -> None:
        """Record the generator ID of the rejected composition and EHRbase's error."""
        super().__init__(f"EHRbase rejected composition {generator_id}: {cause}")
        self.generator_id = generator_id
        self.cause = cause


@dataclass(frozen=True)
class PlannedComposition:
    """One composition to load."""

    generator_id: str
    composition: Mapping[str, Any]
    """Canonical JSON from a builder, without ``uid``."""
    episode: str | None = None
    """Episode folder name; required for an event composition, else ``None``."""
    filler_texts: frozenset[str] = frozenset()
    """An entry with a text value in this set is a filler entry."""


@dataclass(frozen=True)
class PlannedPatient:
    """One synthetic person and their compositions, in commit order."""

    generator_id: str
    compositions: tuple[PlannedComposition, ...]


@dataclass(frozen=True)
class CohortPlan:
    """A whole cohort to load."""

    cohort: CohortRef
    patients: tuple[PlannedPatient, ...]


class LoadManifest(BaseModel, frozen=True, extra="forbid"):
    """What a load wrote: the loader's manifest file (format version 1)."""

    format_version: Literal["1"] = "1"
    cohort: CohortRef
    patients: dict[str, UUID]
    """Patient generator ID to EHR ID."""
    compositions: dict[str, ManifestEntry]
    """Composition generator ID to EHR ID and composition version UID."""
    episodes: dict[str, dict[str, tuple[str, ...]]] = Field(default_factory=dict)
    """Patient generator ID to episode name to composition generator IDs, in order."""
    filler_entries: tuple[EntryRef, ...] = ()
    """Entries that only fill mandatory sections; sorted. Exclude from ground truth."""

    def eval_view(self) -> Manifest:
        """Return the view of this manifest that the evaluation reads."""
        return Manifest(cohort=self.cohort, patients=self.patients, compositions=self.compositions)


def ips_filler_texts(template: WebTemplate) -> frozenset[str]:
    """The texts marking the filler entries of an "International Patient Summary".

    The medication absence statement the template fixes, read from the web
    template, and the no-allergy substance of ``ehr_strata.data.families``.
    """
    absence = template.node("medication_summary", "absence_of_information", "absence_statement")
    return frozenset((*fixed_texts(absence), NO_ALLERGY))


def subject_namespace(cohort: CohortRef) -> str:
    """The EHR_STATUS subject namespace of the cohort's EHRs."""
    return f"ehr-strata/{cohort.recipe}/{cohort.seed}"


def ehr_id_of(cohort: CohortRef, patient_id: str) -> UUID:
    """The EHR ID the loader gives patient ``patient_id`` of ``cohort``."""
    _require_id(cohort.recipe, patient_id)
    return uuid5(LOADER_NAMESPACE, f"ehr/{cohort.recipe}/{cohort.seed}/{patient_id}")


def composition_object_id(cohort: CohortRef, patient_id: str, composition_id: str) -> UUID:
    """The versioned object ID the loader gives a composition."""
    _require_id(cohort.recipe, patient_id, composition_id)
    name = f"composition/{cohort.recipe}/{cohort.seed}/{patient_id}/{composition_id}"
    return uuid5(LOADER_NAMESPACE, name)


def _require_id(*ids: str) -> None:
    for value in ids:
        if not ID_PATTERN.match(value):
            raise ValueError(f"{value!r} is not a valid recipe name or generator ID")


def _category(composition: Mapping[str, Any]) -> str | None:
    category = composition.get("category")
    if not isinstance(category, Mapping):
        return None
    code = category.get("defining_code")
    return str(code.get("code_string")) if isinstance(code, Mapping) else None


def _check(plan: CohortPlan) -> None:
    if len(plan.patients) != plan.cohort.size:
        raise ValueError(
            f"the cohort's size is {plan.cohort.size}"
            f" but the plan has {len(plan.patients)} patients"
        )
    _require_id(plan.cohort.recipe)
    seen: set[str] = set()
    for patient in plan.patients:
        ids = [patient.generator_id, *(c.generator_id for c in patient.compositions)]
        for generator_id in ids:
            _require_id(generator_id)
            if generator_id in seen:
                raise ValueError(f"generator ID {generator_id} is used twice")
            seen.add(generator_id)
        for c in patient.compositions:
            if "uid" in c.composition:
                raise ValueError(f"composition {c.generator_id} already has a uid")
            is_event = _category(c.composition) == EVENT_CATEGORY
            if is_event and not c.episode:
                raise ValueError(f"event composition {c.generator_id} has no episode")
            if not is_event and c.episode is not None:
                raise ValueError(f"composition {c.generator_id} is not an event but has an episode")
            if c.episode is not None and "/" in c.episode:
                raise ValueError(f"episode name of {c.generator_id} holds '/'")


async def _ehr(client: OpenEhrClient, cohort: CohortRef, patient_id: str) -> Ehr:
    ehr_id = ehr_id_of(cohort, patient_id)
    try:
        return await client.get_ehr(ehr_id)
    except NotFoundError:
        return await client.create_ehr(
            ehr_id=ehr_id, subject_id=patient_id, subject_namespace=subject_namespace(cohort)
        )


async def _composition(
    client: OpenEhrClient, ehr: Ehr, object_id: UUID, planned: PlannedComposition
) -> CompositionVersion:
    try:
        return await client.get_composition(ehr.ehr_id, object_id)
    except NotFoundError as exc:
        if type(exc) is not NotFoundError:  # deleted: the ID cannot be reused
            raise
    body = dict(planned.composition)
    body["uid"] = {"_type": "OBJECT_VERSION_ID", "value": f"{object_id}::{ehr.system_id}::1"}
    try:
        return await client.create_composition(ehr.ehr_id, body)
    except ValidationError as exc:
        raise CompositionRejected(planned.generator_id, exc) from exc


async def _filler(
    client: OpenEhrClient, ehr_id: UUID, uid: str, texts: frozenset[str]
) -> set[EntryRef]:
    if not texts:
        return set()
    version = await client.get_version(ehr_id, uid)
    if version.data is None:
        raise RuntimeError(f"composition {uid} has no data")
    result = flatten(version.data, ehr_id=ehr_id, time_committed=version.time_committed)
    return {
        EntryRef.of_record(record)
        for record in result.records
        if any(value in texts for _, value in record.text_items)
    }


def _folder(name: str) -> dict[str, Any]:
    return {
        "_type": "FOLDER",
        "archetype_node_id": _FOLDER_ARCHETYPE,
        "name": {"_type": "DV_TEXT", "value": name},
    }


def _child(parent: dict[str, Any], name: str) -> tuple[dict[str, Any], bool]:
    """Return ``parent``'s sub-folder ``name``, creating it; and whether it was created."""
    for folder in parent.setdefault("folders", []):
        if folder.get("name", {}).get("value") == name:
            return folder, False
    folder = _folder(name)
    parent["folders"].append(folder)
    return folder, True


def _file(folder: dict[str, Any], object_ids: list[UUID]) -> bool:
    """Add references to ``object_ids`` that ``folder`` lacks; return whether any was added."""
    items = folder.setdefault("items", [])
    held = {str(item.get("id", {}).get("value", "")).split("::")[0] for item in items}
    added = False
    for object_id in object_ids:
        if str(object_id) not in held:
            items.append(
                {
                    "_type": "OBJECT_REF",
                    "namespace": "local",
                    "type": "VERSIONED_COMPOSITION",
                    "id": {"_type": "HIER_OBJECT_ID", "value": str(object_id)},
                }
            )
            added = True
    if not items:
        del folder["items"]
    return added


async def _directory(
    client: OpenEhrClient, ehr_id: UUID, episodes: Mapping[str, list[UUID]]
) -> None:
    if not episodes:
        return
    try:
        current = await client.get_directory(ehr_id)
    except NotFoundError:
        current = None
    root: dict[str, Any] = (
        dict(current.body) if current is not None and current.body else _folder(_ROOT_NAME)
    )
    changed = current is None
    parent = root
    for name in EPISODE_PARENT.split("/"):
        parent, created = _child(parent, name)
        changed |= created
    for episode, object_ids in episodes.items():
        folder, created = _child(parent, episode)
        changed |= created
        changed |= _file(folder, object_ids)
    if not changed:
        return
    if current is None:
        await client.create_directory(ehr_id, root)
    else:
        await client.update_directory(ehr_id, current.uid, root)


async def load_cohort(client: OpenEhrClient, plan: CohortPlan) -> LoadManifest:
    """Load ``plan`` into the CDR, writing only what is not there yet.

    Args:
        client: an open client of the CDR; the plan's templates are uploaded.
        plan: the cohort; only synthetic data.

    Returns:
        The manifest. Loading the same plan again returns an equal one.

    Raises:
        ValueError: the plan is inconsistent (size, duplicate or empty
            generator IDs, episodes); nothing is written.
        CompositionRejected: EHRbase rejected a composition; nothing after
            it is written.
        CompositionDeletedError: a composition of the plan was deleted in the CDR.
    """
    _check(plan)
    patients: dict[str, UUID] = {}
    compositions: dict[str, ManifestEntry] = {}
    episodes: dict[str, dict[str, tuple[str, ...]]] = {}
    filler: set[EntryRef] = set()
    for patient in plan.patients:
        ehr = await _ehr(client, plan.cohort, patient.generator_id)
        patients[patient.generator_id] = ehr.ehr_id
        filed: dict[str, list[UUID]] = {}
        named: dict[str, list[str]] = {}
        for planned in patient.compositions:
            object_id = composition_object_id(
                plan.cohort, patient.generator_id, planned.generator_id
            )
            stored = await _composition(client, ehr, object_id, planned)
            compositions[planned.generator_id] = ManifestEntry(
                ehr_id=ehr.ehr_id, composition_uid=stored.uid
            )
            filler |= await _filler(client, ehr.ehr_id, stored.uid, planned.filler_texts)
            if planned.episode is not None:
                filed.setdefault(planned.episode, []).append(object_id)
                named.setdefault(planned.episode, []).append(planned.generator_id)
        await _directory(client, ehr.ehr_id, filed)
        if named:
            episodes[patient.generator_id] = {name: tuple(ids) for name, ids in named.items()}
    return LoadManifest(
        cohort=plan.cohort,
        patients=patients,
        compositions=compositions,
        episodes=episodes,
        filler_entries=tuple(
            sorted(filler, key=lambda r: (str(r.versioned_object_id), r.entry_path))
        ),
    )


def write_manifest(path: Path, manifest: LoadManifest) -> None:
    """Write ``manifest`` to ``path`` as JSON."""
    path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")


def read_manifest(path: Path) -> LoadManifest:
    """Read a manifest written by :func:`write_manifest`."""
    return LoadManifest.model_validate_json(path.read_text(encoding="utf-8"))
