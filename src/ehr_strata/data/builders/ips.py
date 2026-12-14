"""Builder for the "International Patient Summary" template (issue 8).

The template is the 2020 IPS draft, CKM ``1013.26.376``
(``third_party/ckm/templates/international_patient_summary.opt``, ADR-0024).
What EHRbase 2.40.0 does with it is in ``templates/README.md``. The builder
writes a subset of its sections:

- "Medication Summary" (mandatory): the absence statement, whose one allowed
  text the template fixes and the builder reads from the web template;
- "Allergies & Intolerances" (mandatory): one allergy entry;
- "Problem List" (mandatory) and "Past History of Illnesses": one
  problem/diagnosis each;
- "Vital Signs": a body weight.

Each of those entries is allowed at most once by the template, so a second
problem in the same section raises. Any entry can be about a relative
(``PARTY_RELATED``), which puts it in Tier 2 (rule T2-RELATIVE-SUBJECT).

Every node is named by its web template ``id``; the archetype IDs, at-codes,
names and paths come from the web template the caller passes in.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from ehr_strata.data.builders.draft import (
    Coded,
    CompositionDraft,
    DateTime,
    Quantity,
    Relative,
    Text,
    fixed_texts,
)
from ehr_strata.data.builders.web_template import TemplateViolation, WebTemplate

IPS_TEMPLATE_ID = "International Patient Summary"
"""Template ID of the IPS draft composition template."""

ProblemSection = Literal["problem_list", "past_history_of_illnesses"]


@dataclass(frozen=True)
class Problem:
    """A problem or diagnosis; ``name`` is free text and must begin with ``SYNTHETIC``."""

    name: str
    onset: datetime | None = None
    about: Relative | None = None
    section: ProblemSection = "problem_list"


@dataclass(frozen=True)
class Allergy:
    """An allergy or intolerance; ``criticality`` is a label or code of the template's list."""

    substance: str
    criticality: str | None = None
    about: Relative | None = None


@dataclass(frozen=True)
class BodyWeight:
    """A body weight in units the template allows, measured at ``time``."""

    magnitude: float
    unit: str
    time: datetime


def build_international_patient_summary(
    template: WebTemplate,
    *,
    start_time: datetime,
    problems: Sequence[Problem],
    allergies: Sequence[Allergy],
    territory: str,
    body_weight: BodyWeight | None = None,
    setting: str = "other care",
    composer: str = "SYNTHETIC composer",
) -> dict[str, Any]:
    """Return an IPS composition in canonical JSON.

    Args:
        template: the web template of "International Patient Summary", as
            EHRbase returns it.
        start_time: the composition's ``context/start_time``.
        problems: at most one per section; at least one in "Problem List",
            which the template makes mandatory.
        allergies: at most one; at least one, as the section is mandatory.
        territory: ISO 3166-1 alpha-2 code.
        body_weight: optional vital sign.
        setting: a rubric of the openEHR terminology group "setting".
        composer: the composer's name, marked synthetic.

    Raises:
        TemplateViolation: the web template is another template's, or a value
            or a missing mandatory section breaks the template.
        NotSyntheticError: a free text not marked synthetic.
    """
    if template.template_id != IPS_TEMPLATE_ID:
        raise TemplateViolation(
            f"this builder is for {IPS_TEMPLATE_ID!r}, not {template.template_id!r}"
        )
    draft = CompositionDraft(
        template,
        start_time=start_time,
        setting=setting,
        composer=composer,
        territory=territory,
    )
    absence = ("medication_summary", "absence_of_information", "absence_statement")
    allowed = fixed_texts(template.node(*absence))
    if len(allowed) != 1:
        raise TemplateViolation("the template no longer fixes the medication absence statement")
    draft.set(absence, Text(allowed[0]))

    for problem in problems:
        entry = (problem.section, "problem_diagnosis")
        draft.set((*entry, "problem_diagnosis_name"), Text(problem.name))
        if problem.onset is not None:
            draft.set((*entry, "date_time_of_onset"), DateTime(problem.onset))
        if problem.about is not None:
            draft.set_subject(entry, problem.about)

    for allergy in allergies:
        risk = ("allergies_intolerances", "allergy_intolerance")
        draft.set((*risk, "substance"), Text(allergy.substance))
        if allergy.criticality is not None:
            draft.set((*risk, "criticality"), Coded(allergy.criticality))
        if allergy.about is not None:
            draft.set_subject(risk, allergy.about)

    if body_weight is not None:
        event = ("vital_signs", "body_weight", "any_event")
        draft.set((*event, "weight"), Quantity(body_weight.magnitude, body_weight.unit))
        draft.set((*event, "time"), DateTime(body_weight.time))

    return draft.build()
