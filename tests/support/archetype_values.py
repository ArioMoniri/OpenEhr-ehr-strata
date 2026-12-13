"""Archetype filter values that EHRbase 2.40.0 accepts or rejects in AQL (issue 36).

The flat AQL mode sends an archetype filter's value as the ``$archetype_id``
parameter of ``en/archetype_node_id = $archetype_id``
(``ehr_strata.retrieval.aql_library``). EHRbase checks the value before it
runs the query and answers 400 for a value it does not accept as an
``archetype_node_id``. The lists below were measured on EHRbase 2.40.0 and
are checked against it again by ``tests/integration/test_flat_aql.py``;
``docs/openehr-client.md`` records the rule they follow.
"""

from __future__ import annotations

from typing import Final

ACCEPTED: Final = (
    # Any value that starts with "at" or "id", whatever follows.
    "at",
    "at0",
    "at0001",
    "at0001x",
    "at0001 ",
    "at0001'",
    "at é",
    "at00a1",
    "at-",
    "id",
    "idx",
    "id-",
    "id0001",
    # "openEHR-EHR-", an RM type EHRbase knows, a dot, then anything.
    "openEHR-EHR-OBSERVATION.minimal.v1",
    "openEHR-EHR-OBSERVATION.minimal.v1 ",
    "openEHR-EHR-OBSERVATION.minimal.v1\t",
    "openEHR-EHR-OBSERVATION.minimal.v1\n",
    "openEHR-EHR-OBSERVATION.",
    "openEHR-EHR-OBSERVATION.a b.v1",
    "openEHR-EHR-OBSERVATION.aé.v1",
    'openEHR-EHR-OBSERVATION.a"b.v1',
    "openEHR-EHR-OBSERVATION.a'b.v1",
    "openEHR-EHR-OBSERVATION.x.v1.0.0",
    "openEHR-EHR-OBSERVATION.x.vx",
    "openEHR-EHR-OBSERVATION.x' OR 1=1 --",
    "openEHR-EHR-OBSERVATION.lab_test-full_blood_count.v1",
    "openEHR-EHR-EVALUATION.family_history-x.v1",
    "openEHR-EHR-CLUSTER.x.v1",
    "openEHR-EHR-ACTION.x.v1",
    "openEHR-EHR-INSTRUCTION.x.v1",
    "openEHR-EHR-ADMIN_ENTRY.x.v1",
    "openEHR-EHR-SECTION.x.v1",
)
"""Values EHRbase answers with 200."""

REJECTED: Final = (
    # Neither "at", "id" nor "openEHR-EHR-" at the start: "Invalid archetype_node_id".
    "foo",
    "a b",
    "xé",
    "OBSERVATION.minimal.v1",
    "x' OR '1'='1",
    "AT0001",
    "ID1",
    "ac0001",
    "a",
    "i",
    "zat0001",
    " at0001",
    " openEHR-EHR-OBSERVATION.minimal.v1",
    "x-y-z.a.v1",
    "openehr-EHR-OBSERVATION.x.v1",
    "Openehr-EHR-OBSERVATION.x.v1",
    "openEHR_EHR-OBSERVATION.x.v1",
    "openEHR--OBSERVATION.x.v1",
    "openEHR-EHR.minimal.v1",
    "openEHR-DEMOGRAPHIC-PERSON.x.v1",
    # No dot after the RM type: "Archetype id is not valid".
    "openEHR-EHR-OBSERVATION",
    # An RM type EHRbase does not know: "Archetype id for unsupported/unknown RM type".
    "openEHR-EHR-.x",
    "openEHR-EHR-FOO.x.v1",
    "openEHR-EHR-observation.x.v1",
    "openEHR-EHR-OBSERVATIONx.x.v1",
    "openEHR-EHR-OBSERVATION x.v1",
    "openEHR-EHR-OBSERVATION-x.minimal.v1",
    "openEHR-EHR-ENTRY.x.v1",
    "openEHR-EHR-CARE_ENTRY.x.v1",
    "openEHR-EHR-PERSON.x.v1",
)
"""Values EHRbase answers with 400."""

UNKNOWN_RM_TYPES: Final = (
    "ACTOR",
    "ADDRESS",
    "AGENT",
    "CAPABILITY",
    "CARE_ENTRY",
    "CONTACT",
    "CONTENT_ITEM",
    "CONTRIBUTION",
    "DATA_STRUCTURE",
    "DATA_VALUE",
    "DV_ABSOLUTE_QUANTITY",
    "DV_AMOUNT",
    "DV_ENCAPSULATED",
    "DV_GENERAL_TIME_SPECIFICATION",
    "DV_ORDERED",
    "DV_PERIODIC_TIME_SPECIFICATION",
    "DV_QUANTIFIED",
    "DV_TEMPORAL",
    "EHR",
    "EHR_ACCESS",
    "ENTRY",
    "EVENT",
    "EXTRACT",
    "GROUP",
    "IMPORTED_VERSION",
    "ITEM",
    "ITEM_STRUCTURE",
    "ITEM_TAG",
    "LOCATABLE",
    "ORGANISATION",
    "PARTY",
    "PARTY_IDENTITY",
    "PARTY_RELATIONSHIP",
    "PATHABLE",
    "PERSON",
    "REVISION_HISTORY",
    "ROLE",
    "UID_BASED_ID",
    "VERSION",
    "VERSIONED_COMPOSITION",
    "VERSIONED_EHR_STATUS",
    "VERSIONED_FOLDER",
)
"""openEHR class names EHRbase does not accept after ``openEHR-EHR-``."""
