"""Codes of the openEHR terminology that the builders write (issue 8).

Read from ``openEHR_RM/en/openehr_terminology.xml`` in
``openehr-terminology-3.13.0.jar`` (Apache-2.0), the terminology bundled in the
pinned ``ehrbase/ehrbase:2.40.0`` image (``BOOT-INF/lib`` of
``/app/ehrbase.jar``), on 2026-12-14. Only the groups the builders need, and
in "subject relationship" only the relatives; every code is the one that file
gives for its rubric. Nothing here comes from a template: these are RM
attributes (``EVENT_CONTEXT.setting``, ``PARTY_RELATED.relationship``) whose
values the openEHR terminology fixes.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

OPENEHR = "openehr"
"""Terminology ID of the openEHR terminology."""

SETTINGS: Mapping[str, str] = MappingProxyType(
    {
        "home": "225",
        "emergency care": "227",
        "primary medical care": "228",
        "primary nursing care": "229",
        "primary allied health care": "230",
        "midwifery care": "231",
        "secondary medical care": "232",
        "secondary nursing care": "233",
        "secondary allied health care": "234",
        "complementary health care": "235",
        "dental care": "236",
        "nursing home care": "237",
        "mental healthcare": "802",
        "other care": "238",
    }
)
"""Group "setting": rubric to code."""

RELATIONSHIPS: Mapping[str, str] = MappingProxyType(
    {
        "mother": "10",
        "father": "9",
        "biological mother": "255",
        "biological father": "256",
        "parent": "254",
        "brother": "23",
        "sister": "24",
        "sibling": "27",
        "son": "31",
        "daughter": "29",
        "child": "28",
        "maternal grandmother": "7",
        "maternal grandfather": "8",
        "paternal grandmother": "37",
        "paternal grandfather": "36",
        "maternal aunt": "39",
        "maternal uncle": "38",
        "paternal aunt": "41",
        "paternal uncle": "40",
        "cousin": "257",
    }
)
"""Group "subject relationship", the relatives only: rubric to code."""
