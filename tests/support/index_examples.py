"""Small synthetic records, assignments and vectors for the index tests.

Nothing here is patient data. Archetype IDs are the ones already used in the
record contract tests; codes are placeholders in a ``local`` terminology
unless a test says otherwise.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from uuid import UUID

from ehr_strata.contracts import (
    Band,
    CanonicalRecord,
    Coded,
    Provenance,
    Quantity,
    Tier,
    TierAssignment,
)

EHR_A = UUID("11111111-1111-4111-8111-111111111111")
EHR_B = UUID("22222222-2222-4222-8222-222222222222")
SYSTEM_ID = "local.ehrbase.org"
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
ENTRY_TIME = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
ARCHETYPE = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
ENTRY_PATH = f"/content[{ARCHETYPE}]"
DIM = 4


def versioned_object_id(n: int) -> str:
    """Return a deterministic UUID string for composition number ``n``."""
    return str(UUID(int=0xC0000000_0000_4000_8000_000000000000 + n))


def record_id_for(object_id: str, entry_path: str) -> str:
    """Return ``sha256(versioned_object_id + entry_path)`` as lower-case hex."""
    return hashlib.sha256((object_id + entry_path).encode()).hexdigest()


def coded(code: str, terminology: str = "local", *, path: str = "/data/items[at0002]") -> Coded:
    return Coded(terminology=terminology, code=code, display=f"display of {code}", path=path)


def quantity(
    magnitude: float,
    units: str = "mmol/L",
    *,
    name: str = "Result",
    code: Coded | None = None,
    path: str = "/data/items[at0001]/value",
) -> Quantity:
    return Quantity(name=name, code=code, magnitude=magnitude, units=units, path=path)


def make_record(
    n: int = 1,
    *,
    ehr_id: UUID = EHR_A,
    version: int = 1,
    entry_path: str = ENTRY_PATH,
    archetype: str = ARCHETYPE,
    entry_time: datetime | None = ENTRY_TIME,
    codes: Sequence[Coded] = (),
    quantities: Sequence[Quantity] = (),
) -> CanonicalRecord:
    """Return record number ``n``: one entry of composition number ``n``."""
    object_id = versioned_object_id(n)
    return CanonicalRecord(
        record_id=record_id_for(object_id, entry_path),
        provenance=Provenance(
            ehr_id=ehr_id,
            composition_uid=f"{object_id}::{SYSTEM_ID}::{version}",
            entry_path=entry_path,
            template_id="strata.test.v0",
            archetype_node_id=archetype,
            time_committed=datetime(2026, 11, 30, 9, 0, tzinfo=UTC),
        ),
        rm_type="EVALUATION",
        composition_category="event",
        composition_start=None,
        entry_time=entry_time,
        subject_is_relative=False,
        relationship=None,
        name=f"Entry {n}",
        codes=tuple(codes),
        quantities=tuple(quantities),
        text_items=(),
        qualifiers={},
        contained_archetypes=(),
        links=(),
        folder_paths=(),
    )


def make_assignment(
    record: CanonicalRecord,
    tiers: Iterable[Tier] = (1,),
    *,
    band: Band | None = None,
    rules_fired: tuple[str, ...] = ("T-TEST",),
) -> TierAssignment:
    """Return an assignment of ``record`` to ``tiers``; tier 0 defaults to ``current``."""
    members = frozenset(tiers)
    if 0 in members and band is None:
        band = "current"
    return TierAssignment(
        record_id=record.record_id,
        tiers=members,
        band=band,
        rules_fired=rules_fired if members else (),
        rules_version="test-0",
        as_of=AS_OF,
        override=None,
    )


def unit_vector(axis: int, dim: int = DIM) -> list[float]:
    """Return the unit vector along ``axis``."""
    return [1.0 if i == axis else 0.0 for i in range(dim)]
