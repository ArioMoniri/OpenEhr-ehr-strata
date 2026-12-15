"""Composition builders: canonical JSON compositions from plain Python values (issue 8).

Every node id, name, path and allowed value is read from the web template of
the composition's template, as EHRbase returns it; none is typed in this
package (a unit test checks the sources). A value the template does not allow
raises ``TemplateViolation`` before anything is sent; what EHRbase itself does
not check is listed in ADR-0004. Only synthetic data may be written.

``BUILDERS`` has one entry per project template (``third_party/ckm/templates``):
"International Patient Summary" and the generated "ehr_strata.project_summary.v0"
(#134, ADR-0026). The two SECTION-rooted IPS templates were
dropped from the set (#121, ADR-0024), as EHRbase 2.40.0 commits no clinical
composition against them.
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
    Parsable,
    Quantity,
    Relative,
    Term,
    Text,
)
from ehr_strata.data.builders.ips import (
    IPS_TEMPLATE_ID,
    Allergy,
    BodyWeight,
    Problem,
    build_international_patient_summary,
)
from ehr_strata.data.builders.project import (
    PROJECT_TEMPLATE_ID,
    VARIANT_FORMALISM,
    AdverseReaction,
    FamilyHistory,
    MedicationOrder,
    MedicationStatement,
    QualifiedProblem,
    VariantResult,
    build_project_summary,
)
from ehr_strata.data.builders.web_template import TemplateViolation, WebTemplate, WebTemplateNode

Builder = Callable[..., dict[str, Any]]
"""A builder: a web template and plain values in, a canonical composition out."""


BUILDERS: Mapping[str, Builder] = MappingProxyType(
    {
        IPS_TEMPLATE_ID: build_international_patient_summary,
        PROJECT_TEMPLATE_ID: build_project_summary,
    }
)
"""One entry per project template."""


def builder_for(template_id: str) -> Builder:
    """Return the builder of ``template_id``.

    Raises:
        KeyError: the template is not a project template.
    """
    return BUILDERS[template_id]


__all__ = [
    "BUILDERS",
    "IPS_TEMPLATE_ID",
    "PROJECT_TEMPLATE_ID",
    "SYNTHETIC_MARKER",
    "VARIANT_FORMALISM",
    "AdverseReaction",
    "Allergy",
    "BodyWeight",
    "Builder",
    "Coded",
    "CompositionDraft",
    "DataValue",
    "DateTime",
    "FamilyHistory",
    "MedicationOrder",
    "MedicationStatement",
    "NotSyntheticError",
    "Parsable",
    "Problem",
    "QualifiedProblem",
    "Quantity",
    "Relative",
    "TemplateViolation",
    "Term",
    "Text",
    "VariantResult",
    "WebTemplate",
    "WebTemplateNode",
    "build_international_patient_summary",
    "build_project_summary",
    "builder_for",
]
