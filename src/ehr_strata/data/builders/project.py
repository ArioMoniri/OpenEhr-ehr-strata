"""Builder for the project template "ehr_strata.project_summary.v0" (issue 134).

The template is generated from the CKM mirror by
``scripts/build_project_template.py``
(``third_party/ckm/templates/ehr_strata_project_summary.opt``, ADR-0026). Its
content holds one entry archetype per kind of record the tier rules read;
the builder writes at most one of each per composition, because a draft
writes each web template node once:

- a problem/diagnosis with its problem qualifier (course label, active or
  inactive, episodicity), which makes it Tier 0 or Tier 1;
- an adverse reaction risk and a medication summary (Tier 1);
- a medication order with a therapeutic direction whose direction duration
  can be Indefinite (Tier 1);
- a body weight;
- a family history (Tier 2);
- a laboratory test result whose analyte holds a genomic variant result
  (Tier 2).

Every node is named by its web template ``id``; the archetype IDs, at-codes,
names and paths come from the web template the caller passes in. Coded values
are given by their label in the template ("Chronic", "Indefinite").

Issue 125 adds what the hereditary data needs: a problem or family history
name may carry a code from an external terminology (a MONDO identifier of the
variant catalogue), a family history entry may be about a relative
(``PARTY_RELATED``), and a variant result writes the catalogue ``name``
verbatim as the DV_PARSABLE value of the element "Variant" (web template id ``variant``) of
``CLUSTER.genomic_variant_result.v1`` (ADR-0012). Its formalism is
:data:`VARIANT_FORMALISM`, since the name is ClinVar's label for the allele
and is not asserted to be strict HGVS (ADR-0012 amendment).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ehr_strata.data.builders.draft import (
    Coded,
    CompositionDraft,
    DateTime,
    Parsable,
    Quantity,
    Relative,
    Term,
    Text,
)
from ehr_strata.data.builders.ips import BodyWeight
from ehr_strata.data.builders.web_template import TemplateViolation, WebTemplate

PROJECT_TEMPLATE_ID = "ehr_strata.project_summary.v0"
"""Template ID of the generated project template."""

VARIANT_FORMALISM = "text/plain"
"""Formalism of the DV_PARSABLE "Variant": the catalogue name is plain text,
ClinVar's label for the allele, not asserted to be strict HGVS (ADR-0012)."""


@dataclass(frozen=True)
class QualifiedProblem:
    """A problem or diagnosis with the qualifiers the tier rules read.

    ``name`` is free text and must begin with ``SYNTHETIC``; ``active``,
    ``course_label`` and ``episodicity`` are labels of the template's lists
    (for example "Active", "Chronic", "Ongoing"). With ``code``, a
    ``(terminology, code)`` pair from a primary source, the name is written
    as a coded text with ``name`` as its display.
    """

    name: str
    code: tuple[str, str] | None = None
    onset: datetime | None = None
    resolution: datetime | None = None
    active: str | None = None
    course_label: str | None = None
    episodicity: str | None = None
    about: Relative | None = None


@dataclass(frozen=True)
class AdverseReaction:
    """An adverse reaction risk; ``criticality`` is a label of the template's list."""

    substance: str
    criticality: str | None = None


@dataclass(frozen=True)
class MedicationStatement:
    """A medication summary entry."""

    medication: str


@dataclass(frozen=True)
class MedicationOrder:
    """A medication order; ``direction_duration`` is a label such as "Indefinite"."""

    medication: str
    direction_duration: str | None = None


@dataclass(frozen=True)
class FamilyHistory:
    """A family history with one problem of the family.

    ``code`` codes the problem's name as in :class:`QualifiedProblem`;
    ``about`` makes the entry's subject the relative it is about.
    """

    problem: str
    code: tuple[str, str] | None = None
    about: Relative | None = None


@dataclass(frozen=True)
class VariantResult:
    """A laboratory test result whose analyte holds one genomic variant result.

    ``allelic_state`` is a label of the template's list ("Heterozygous").
    ``variant`` is written as the element "Variant" as given: the caller passes the
    ``name`` of a variant catalogue row, verbatim (#125); the builder never
    makes one up.
    """

    test_name: str
    analyte_name: str
    allelic_state: str
    time: datetime
    variant: str | None = None


def build_project_summary(
    template: WebTemplate,
    *,
    start_time: datetime,
    territory: str,
    problem: QualifiedProblem | None = None,
    adverse_reaction: AdverseReaction | None = None,
    medication_statement: MedicationStatement | None = None,
    medication_order: MedicationOrder | None = None,
    body_weight: BodyWeight | None = None,
    family_history: FamilyHistory | None = None,
    variant_result: VariantResult | None = None,
    setting: str = "other care",
    composer: str = "SYNTHETIC composer",
) -> dict[str, Any]:
    """Return a project summary composition in canonical JSON.

    Every entry is optional; the template makes none mandatory.

    Raises:
        TemplateViolation: the web template is another template's, or a value
            breaks the template.
        NotSyntheticError: a free text not marked synthetic.
    """
    if template.template_id != PROJECT_TEMPLATE_ID:
        raise TemplateViolation(
            f"this builder is for {PROJECT_TEMPLATE_ID!r}, not {template.template_id!r}"
        )
    draft = CompositionDraft(
        template, start_time=start_time, setting=setting, composer=composer, territory=territory
    )
    if problem is not None:
        _problem(draft, problem)
    if adverse_reaction is not None:
        risk = ("adverse_reaction_risk",)
        draft.set((*risk, "substance"), Text(adverse_reaction.substance))
        if adverse_reaction.criticality is not None:
            draft.set((*risk, "criticality"), Coded(adverse_reaction.criticality))
    if medication_statement is not None:
        draft.set(("medication_summary", "medication_name"), Text(medication_statement.medication))
    if medication_order is not None:
        order = ("medication_order", "order")
        draft.set((*order, "medication_item"), Text(medication_order.medication))
        if medication_order.direction_duration is not None:
            duration = (*order, "therapeutic_direction", "direction_duration")
            draft.set((*duration, "coded_text_value"), Coded(medication_order.direction_duration))
    if body_weight is not None:
        event = ("body_weight", "any_event")
        draft.set((*event, "weight"), Quantity(body_weight.magnitude, body_weight.unit))
        draft.set((*event, "time"), DateTime(body_weight.time))
    if family_history is not None:
        entry = ("family_history_summary",)
        draft.set(
            (*entry, "per_problem", "problem_diagnosis_name"),
            _name(family_history.problem, family_history.code),
        )
        if family_history.about is not None:
            draft.set_subject(entry, family_history.about)
    if variant_result is not None:
        _variant(draft, variant_result)
    return draft.build()


def _name(text: str, code: tuple[str, str] | None) -> Text | Term:
    return Text(text) if code is None else Term(text, *code)


def _problem(draft: CompositionDraft, problem: QualifiedProblem) -> None:
    entry = ("problem_diagnosis",)
    draft.set((*entry, "problem_diagnosis_name"), _name(problem.name, problem.code))
    if problem.onset is not None:
        draft.set((*entry, "date_time_of_onset"), DateTime(problem.onset))
    if problem.resolution is not None:
        draft.set((*entry, "date_time_of_resolution"), DateTime(problem.resolution))
    qualifier = (*entry, "problem_diagnosis_qualifier")
    for node_id, label in (
        ("active_inactive", problem.active),
        ("course_label", problem.course_label),
        ("episodicity", problem.episodicity),
    ):
        if label is not None:
            draft.set((*qualifier, node_id), Coded(label))
    if problem.about is not None:
        draft.set_subject(entry, problem.about)


def _variant(draft: CompositionDraft, result: VariantResult) -> None:
    event = ("laboratory_test_result", "any_event")
    draft.set((*event, "time"), DateTime(result.time))
    draft.set((*event, "test_name"), Text(result.test_name))
    analyte = (*event, "laboratory_analyte_result")
    draft.set((*analyte, "analyte_name"), Text(result.analyte_name))
    cluster = (*analyte, "genomic_variant_result")
    if result.variant is not None:
        draft.set((*cluster, "variant"), Parsable(result.variant, VARIANT_FORMALISM))
    draft.set((*cluster, "allelic_state"), Coded(result.allelic_state))
