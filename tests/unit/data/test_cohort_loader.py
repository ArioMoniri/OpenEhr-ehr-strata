"""Plan checks and deterministic IDs of the cohort loader (issue 13), no services.

The plan checks run before any call to the CDR, so these tests pass a client
that fails on any use: a missing check shows up as that failure, not as the
``ValueError`` the test expects.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import uuid5

import pytest

from ehr_strata.contracts.eval import CohortRef
from ehr_strata.data.loader import (
    LOADER_NAMESPACE,
    CohortPlan,
    PlannedComposition,
    PlannedPatient,
    composition_object_id,
    ehr_id_of,
    load_cohort,
)
from ehr_strata.openehr import OpenEhrClient

pytestmark = pytest.mark.anyio

EVENT = {"category": {"defining_code": {"code_string": "433"}}}


class _NoClient:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the CDR was used ({name}) before the plan was checked")


NO_CLIENT = cast(OpenEhrClient, _NoClient())


def _plan(*patients: PlannedPatient, recipe: str = "r", size: int | None = None) -> CohortPlan:
    n = len(patients) if size is None else size
    return CohortPlan(cohort=CohortRef(recipe=recipe, seed=1, size=n), patients=patients)


def _patient(pid: str, *cids: str, episode: str | None = "e1") -> PlannedPatient:
    return PlannedPatient(pid, tuple(PlannedComposition(c, EVENT, episode) for c in cids))


def test_patient_ids_with_a_slash_cannot_collide_across_recipes() -> None:
    # Old scheme: "r" + 1 + "7/P" and "r/1" + 7 + "P" both named "r/1/7/P".
    with pytest.raises(ValueError):
        ehr_id_of(CohortRef(recipe="r", seed=1, size=1), "7/P")
    with pytest.raises(ValueError):
        ehr_id_of(CohortRef(recipe="r/1", seed=7, size=1), "P")


def test_composition_ids_with_a_slash_cannot_collide_across_patients() -> None:
    # Old scheme: patient "x" + "y/z" and patient "x/y" + "z" both named ".../x/y/z".
    cohort = CohortRef(recipe="r", seed=1, size=1)
    with pytest.raises(ValueError):
        composition_object_id(cohort, "x", "y/z")
    with pytest.raises(ValueError):
        composition_object_id(cohort, "x/y", "z")


def test_ehr_and_composition_ids_are_named_by_kind() -> None:
    # Old scheme: EHR of patient "x/y" and composition "y" of patient "x" shared a name.
    cohort = CohortRef(recipe="r", seed=1, size=1)
    assert ehr_id_of(cohort, "x") == uuid5(LOADER_NAMESPACE, "ehr/r/1/x")
    assert composition_object_id(cohort, "x", "y") == uuid5(LOADER_NAMESPACE, "composition/r/1/x/y")
    assert ehr_id_of(cohort, "x") != composition_object_id(cohort, "x", "x")


@pytest.mark.parametrize("bad", ["", "a/b", "-a", "a b", "é"])
async def test_ids_outside_the_contract_pattern_are_rejected(bad: str) -> None:
    for plan in (
        _plan(_patient("P", "C"), recipe=bad or "/"),
        _plan(_patient(bad, "C")),
        _plan(_patient("P", bad)),
    ):
        with pytest.raises(ValueError):
            await load_cohort(NO_CLIENT, plan)


async def test_the_plan_must_have_the_cohort_size() -> None:
    with pytest.raises(ValueError, match="size"):
        await load_cohort(NO_CLIENT, _plan(_patient("P", "C"), size=2))


async def test_a_generator_id_is_used_once() -> None:
    with pytest.raises(ValueError, match="twice"):
        await load_cohort(NO_CLIENT, _plan(_patient("P", "C"), _patient("Q", "C")))
    with pytest.raises(ValueError, match="twice"):
        await load_cohort(NO_CLIENT, _plan(_patient("P", "P")))


async def test_an_event_composition_needs_an_episode() -> None:
    with pytest.raises(ValueError, match="no episode"):
        await load_cohort(NO_CLIENT, _plan(_patient("P", "C", episode=None)))


async def test_an_episode_name_has_no_slash() -> None:
    with pytest.raises(ValueError, match="'/'"):
        await load_cohort(NO_CLIENT, _plan(_patient("P", "C", episode="a/b")))
