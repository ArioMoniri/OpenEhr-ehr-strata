"""Record factory and hypothesis strategies for the tier tests.

The contract models have no defaults, so every test would otherwise repeat
sixteen fields. ``make_record`` fills them with a plain recent blood pressure
reading in an event composition; a test names only what it is about.

All archetype ids and at-codes used here are the ones listed in
``docs/SPEC.md`` section 6 and ADR-0005, or were read from the openEHR CKM
mirror at commit 1801d13, with three kinds of exception that are made up on
purpose and say so: ``UNKNOWN``, which is deliberately not an archetype of the
project; other versions of the family history and variant result archetypes;
and specialisations of them (``..._SPECIALISED``). The mirror has no
specialisation of either, so those ids only have the form of one.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from hypothesis import strategies as st

from ehr_strata.contracts import CanonicalRecord, Coded, Provenance

AS_OF = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
"""The fixed reference instant of the tests. No test reads the clock."""

PROBLEM = "openEHR-EHR-EVALUATION.problem_diagnosis.v1"
MEDICATION_ORDER = "openEHR-EHR-INSTRUCTION.medication_order.v3"
MEDICATION_ACTION = "openEHR-EHR-ACTION.medication.v1"
MEDICATION_SUMMARY = "openEHR-EHR-EVALUATION.medication_summary.v1"
ADVERSE_REACTION = "openEHR-EHR-EVALUATION.adverse_reaction_risk.v2"
# The superseded v1 of the IPS draft template (ADR-0024); revision 1.2.3 at
# CKM mirror commit f50b6225, the last that held it (issue 120).
ADVERSE_REACTION_V1 = "openEHR-EHR-EVALUATION.adverse_reaction_risk.v1"
LAB_RESULT = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"
BLOOD_PRESSURE = "openEHR-EHR-OBSERVATION.blood_pressure.v2"
FAMILY_HISTORY = "openEHR-EHR-EVALUATION.family_history.v2"
VARIANT_CLUSTER = "openEHR-EHR-CLUSTER.genomic_variant_result.v1"
UNKNOWN = "openEHR-EHR-OBSERVATION.not_in_the_rule_file.v1"

# Clusters that sit inside entries of the project's templates (CKM mirror).
QUALIFIER_CLUSTER = "openEHR-EHR-CLUSTER.problem_qualifier.v2"
ANALYTE_CLUSTER = "openEHR-EHR-CLUSTER.laboratory_test_analyte.v1"
SPECIMEN_CLUSTER = "openEHR-EHR-CLUSTER.specimen.v1"

# Not in the mirror: a specialised archetype id is written
# "<parent concept>-<child concept>", as in the mirror's
# "openEHR-EHR-OBSERVATION.fluid_output-blood.v0", which specialises
# "openEHR-EHR-OBSERVATION.fluid_output.v1".
FAMILY_HISTORY_SPECIALISED = "openEHR-EHR-EVALUATION.family_history-not_in_ckm.v1"
VARIANT_CLUSTER_SPECIALISED = "openEHR-EHR-CLUSTER.genomic_variant_result-not_in_ckm.v1"
# Other versions, also not in the mirror, which has v2 and v1 respectively.
FAMILY_HISTORY_OTHER_VERSIONS = (
    "openEHR-EHR-EVALUATION.family_history.v0",
    "openEHR-EHR-EVALUATION.family_history.v1",
    "openEHR-EHR-EVALUATION.family_history.v3",
    "openEHR-EHR-EVALUATION.family_history.v10",
)
VARIANT_CLUSTER_OTHER_VERSION = "openEHR-EHR-CLUSTER.genomic_variant_result.v2"

# CLUSTER.problem_qualifier.v2 (SPEC section 6).
ACUTE = "at0081"
ACUTE_ON_CHRONIC = "at0094"
CHRONIC = "at0079"
ACTIVE = "at0026"
INACTIVE = "at0027"
NEW = "at0034"
ONGOING = "at0035"

# CLUSTER.therapeutic_direction.v1 (revision 1.4.2) at0066 Direction duration
# (CKM mirror at 1801d13), issue 111.
INDEFINITE = "at0067"
INDEFINITE_NOT_TO_BE_DISCONTINUED = "at0068"

# The qualifier key that marked a variant result before the record had
# ``contained_archetypes``. It has no meaning any more; tests use it to show that.
OLD_CONTAINS_QUALIFIER = f"contains:{VARIANT_CLUSTER}"

_RM_TYPES = ("OBSERVATION", "EVALUATION", "INSTRUCTION", "ACTION", "ADMIN_ENTRY")


def days_ago(days: float) -> datetime:
    """Return the instant ``days`` days before ``AS_OF``."""
    return AS_OF - timedelta(days=days)


def _rm_type_of(archetype: str) -> str:
    for rm_type in _RM_TYPES:
        if f"-{rm_type}." in archetype:
            return rm_type
    return "OBSERVATION"


def make_record(**changes: Any) -> CanonicalRecord:
    """Build a valid record; ``changes`` replace fields.

    ``archetype`` sets ``provenance.archetype_node_id`` and, unless
    ``rm_type`` is given too, the matching ``rm_type``. ``age_days`` sets both
    ``entry_time`` and ``composition_start`` to that many days before
    ``AS_OF`` unless they are given.
    """
    archetype = changes.pop("archetype", BLOOD_PRESSURE)
    age_days = changes.pop("age_days", 1)
    when = days_ago(age_days)
    fields: dict[str, Any] = {
        "record_id": "a" * 64,
        "provenance": Provenance(
            ehr_id="7d44b88c-4199-4bad-97dc-d78268e01398",
            composition_uid="8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1",
            entry_path="/content[openEHR-EHR-SECTION.adhoc.v1]/items[0]",
            template_id="ehr-strata.encounter.v0",
            archetype_node_id=archetype,
            time_committed=when,
        ),
        "rm_type": _rm_type_of(archetype),
        "composition_category": "event",
        "composition_start": when,
        "entry_time": when,
        "subject_is_relative": False,
        "relationship": None,
        "name": "Entry",
        "codes": (),
        "quantities": (),
        "text_items": (),
        "qualifiers": {},
        "contained_archetypes": (),
        "links": (),
        "folder_paths": (),
    }
    fields.update(changes)
    return CanonicalRecord(**fields)


# --- hypothesis strategies -------------------------------------------------

_OFFSETS = st.sampled_from([UTC, timezone(timedelta(hours=14)), timezone(timedelta(hours=-12))])
# Mostly near AS_OF, so that the recency rules are exercised, but sometimes
# anywhere a datetime can be.
_NEAR = st.timedeltas(min_value=timedelta(days=-90), max_value=timedelta(days=90)).map(
    lambda delta: AS_OF + delta
)
aware_datetimes = st.one_of(_NEAR, st.datetimes(timezones=_OFFSETS))
optional_datetimes = st.one_of(st.none(), aware_datetimes)

_ARCHETYPES = st.one_of(
    st.sampled_from(
        [
            PROBLEM,
            MEDICATION_ORDER,
            MEDICATION_ACTION,
            ADVERSE_REACTION,
            LAB_RESULT,
            BLOOD_PRESSURE,
            FAMILY_HISTORY,
            FAMILY_HISTORY_SPECIALISED,
            *FAMILY_HISTORY_OTHER_VERSIONS,
            UNKNOWN,
        ]
    ),
    # Any version and any specialisation of the family history archetype.
    st.builds(
        "openEHR-EHR-EVALUATION.family_history{}.v{}".format,
        st.one_of(st.just(""), st.from_regex(r"(-[a-z][a-z0-9_]{0,8}){1,2}", fullmatch=True)),
        st.from_regex(r"[0-9]{1,2}(\.[0-9]\.[0-9])?", fullmatch=True),
    ),
    st.text(min_size=1, max_size=40),
)
_CONTAINED = st.one_of(
    st.just(()),
    st.lists(
        st.one_of(
            st.sampled_from(
                [
                    QUALIFIER_CLUSTER,
                    ANALYTE_CLUSTER,
                    SPECIMEN_CLUSTER,
                    VARIANT_CLUSTER,
                    VARIANT_CLUSTER_OTHER_VERSION,
                    VARIANT_CLUSTER_SPECIALISED,
                    # An entry archetype id inside an entry means nothing to the rules.
                    FAMILY_HISTORY,
                ]
            ),
            # Any version and any specialisation of the variant result cluster.
            st.builds(
                "openEHR-EHR-CLUSTER.genomic_variant_result{}.v{}".format,
                st.one_of(
                    st.just(""), st.from_regex(r"(-[a-z][a-z0-9_]{0,8}){1,2}", fullmatch=True)
                ),
                st.from_regex(r"[0-9]{1,2}(\.[0-9]\.[0-9])?", fullmatch=True),
            ),
            st.text(min_size=1, max_size=40),
        ),
        max_size=4,
    ).map(tuple),
)
_QUALIFIERS = st.one_of(
    st.fixed_dictionaries(
        {},
        optional={
            "course_label": st.sampled_from([ACUTE, ACUTE_ON_CHRONIC, CHRONIC, "other"]),
            "active": st.sampled_from([ACTIVE, INACTIVE, ""]),
            "episodicity": st.sampled_from([NEW, ONGOING]),
            "diagnostic_status": st.sampled_from(["at0016", "at0017", "at0018"]),
            "resolution_date": st.sampled_from(["2026-11-30T00:00:00Z", "", "not a date"]),
            OLD_CONTAINS_QUALIFIER: st.sampled_from(["true", "false"]),
        },
    ),
    st.dictionaries(st.text(max_size=10), st.text(max_size=10), max_size=3),
)
_CODES = st.lists(
    st.builds(
        Coded,
        terminology=st.sampled_from(["SNOMED-CT", "LOINC", "HGVS", "local"]),
        code=st.text(min_size=1, max_size=12),
        display=st.none() | st.text(max_size=12),
        path=st.just("/data[at0001]/items[at0002]/value"),
    ),
    max_size=3,
).map(tuple)


@st.composite
def records(draw: st.DrawFn) -> CanonicalRecord:
    """Generate valid canonical records, biased towards the cases rules read."""
    relative = draw(st.booleans())
    relationship = None
    if relative and draw(st.booleans()):
        relationship = Coded(terminology="local", code="relative", display=None, path="/subject")
    return make_record(
        archetype=draw(_ARCHETYPES),
        rm_type=draw(st.sampled_from(_RM_TYPES)),
        composition_category=draw(st.sampled_from(["event", "persistent", "episodic"])),
        composition_start=draw(optional_datetimes),
        entry_time=draw(optional_datetimes),
        subject_is_relative=relative,
        relationship=relationship,
        codes=draw(_CODES),
        qualifiers=draw(_QUALIFIERS),
        contained_archetypes=draw(_CONTAINED),
    )
