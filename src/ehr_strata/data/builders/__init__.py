"""Composition builders: canonical JSON compositions from plain Python values (issue 8).

Every node id, name, path and allowed value is read from the web template of
the composition's template, as EHRbase returns it; none is typed in this
package (a unit test checks the sources). A value the template does not allow
raises ``TemplateViolation`` before anything is sent; what EHRbase itself does
not check is listed in ADR-0004. Only synthetic data may be written.

``BUILDERS`` has one entry per project template (``third_party/ckm/templates``).
On EHRbase 2.40.0 only "International Patient Summary" can hold a composition
with clinical content; the two SECTION templates cannot (``templates/README.md``),
and ``builder_for`` says so.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from ehr_strata.data.builders.draft import (
    SYNTHETIC_MARKER,
    Coded,
    CompositionDraft,
    DataValue,
    DateTime,
    NotSyntheticError,
    Quantity,
    Relative,
    Text,
)
from ehr_strata.data.builders.ips import (
    IPS_TEMPLATE_ID,
    Allergy,
    BodyWeight,
    Problem,
    build_international_patient_summary,
)
from ehr_strata.data.builders.web_template import TemplateViolation, WebTemplate, WebTemplateNode

Builder = Callable[..., dict[str, Any]]
"""A builder: a web template and plain values in, a canonical composition out."""


class NotCommittableTemplateError(LookupError):
    """The template has no builder because no clinical composition can be committed against it."""


_SECTION_TEMPLATE = (
    "{template_id!r} is rooted in a SECTION, not a "
    "COMPOSITION; EHRbase 2.40.0 accepts no composition with clinical content against it "
    "(templates/README.md). Its entries are built inside 'International Patient Summary'."
)

BUILDERS: Mapping[str, Builder | None] = MappingProxyType(
    {
        IPS_TEMPLATE_ID: build_international_patient_summary,
        "IPS Problem List": None,
        "IPS Allergies and Intolerances": None,
    }
)
"""One entry per project template; ``None`` where no composition can be committed."""


def builder_for(template_id: str) -> Builder:
    """Return the builder of ``template_id``.

    Raises:
        NotCommittableTemplateError: the template is a project template that
            cannot hold a composition.
        KeyError: the template is not a project template.
    """
    builder = BUILDERS[template_id]
    if builder is None:
        raise NotCommittableTemplateError(_SECTION_TEMPLATE.format(template_id=template_id))
    return builder


__all__ = [
    "BUILDERS",
    "IPS_TEMPLATE_ID",
    "SYNTHETIC_MARKER",
    "Allergy",
    "BodyWeight",
    "Builder",
    "Coded",
    "CompositionDraft",
    "DataValue",
    "DateTime",
    "NotCommittableTemplateError",
    "NotSyntheticError",
    "Problem",
    "Quantity",
    "Relative",
    "TemplateViolation",
    "Text",
    "WebTemplate",
    "WebTemplateNode",
    "build_international_patient_summary",
    "builder_for",
]
