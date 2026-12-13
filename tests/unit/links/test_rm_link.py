"""The RM LINK link source (issue 28, criterion 1, ADR-0020).

Criterion 1: an RM LINK from an encounter diagnosis to a problem-list entry
yields one ``rm_link`` edge, from the entry that carries the LINK to its
target, with the link's meaning and type as evidence.

A target is an EHR URI in the form of the openEHR Architecture Overview
(section 11.3): ``ehr:/<ehr_id>/compositions/<locator><entry path>`` or
``ehr://<system_id>/<ehr_id>/compositions/<locator><entry path>``. The source
resolves it to a record by EHR ID, versioned object ID and entry path, the way
the flattener writes them (ADR-0021); anything else gives no edge. The tests
also cover what fails closed: malformed targets, blank meaning or type,
duplicate links, links to the entry itself, to another EHR, to records that
were not given or are unassigned, to a whole composition, and targets that
name more than one record.

The source also passes the conformance suite of ``support.link_source_suite``
with an example that has Tier 2 records, decoys and an edge with no end in
Tier 2. Nothing here is patient data; records come from
``support.index_examples``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable
from urllib.parse import quote
from uuid import UUID

import pytest

from ehr_strata.contracts import (
    CanonicalRecord,
    Edge,
    LinkSource,
    RmLink,
    Tier,
    TierAssignment,
)
from ehr_strata.links.rm_link import RmLinkSource, RmLinkTarget, parse_target
from support.index_examples import EHR_A, EHR_B, make_assignment, make_record
from support.link_source_suite import LinkExample, LinkSourceSuite

LOGGER = "ehr_strata.links.rm_link"

DIAGNOSIS = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]"
SECOND_DIAGNOSIS = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1,'Second']"
PROBLEM = (
    "/content[openEHR-EHR-SECTION.adhoc.v1]/items[openEHR-EHR-EVALUATION.problem_diagnosis.v1]"
)
MEDICATION = "/content[openEHR-EHR-INSTRUCTION.medication_order.v3]"
FAMILY = "/content[openEHR-EHR-EVALUATION.family_history.v2]"

MEANING = "SYNTHETIC follow-up of"
TYPE = "issue"


def entry(
    n: int,
    path: str,
    *,
    ehr_id: UUID = EHR_A,
    version: int = 1,
    links: Iterable[RmLink] = (),
) -> CanonicalRecord:
    """Return the entry at ``path`` of composition number ``n``, carrying ``links``."""
    record = make_record(n, entry_path=path, ehr_id=ehr_id, version=version)
    return CanonicalRecord.model_validate({**record.model_dump(), "links": tuple(links)})


def object_id(record: CanonicalRecord) -> str:
    return record.provenance.composition_uid.split("::", 1)[0]


def uri(
    record: CanonicalRecord,
    path: str | None = None,
    *,
    ehr_id: UUID | None = None,
    locator: str | None = None,
    system: str | None = None,
) -> str:
    """Return an EHR URI of ``record``'s entry (or of ``path`` in its composition)."""
    ehr = ehr_id if ehr_id is not None else record.provenance.ehr_id
    head = f"ehr://{system}/{ehr}" if system is not None else f"ehr:/{ehr}"
    where = record.provenance.composition_uid if locator is None else locator
    return f"{head}/compositions/{where}{record.provenance.entry_path if path is None else path}"


def encoded(path: str) -> str:
    """Return ``path`` percent-encoded as RFC 3986 asks, keeping the ``/``."""
    return quote(path, safe="/")


def relative(record: CanonicalRecord, path: str | None = None) -> str:
    """Return a relative EHR URI (Architecture Overview 11.3.1.4) of ``record``'s entry."""
    where = record.provenance.entry_path if path is None else path
    return f"ehr:compositions/{record.provenance.composition_uid}{where}"


def link(target: str, *, meaning: str = MEANING, type: str = TYPE) -> RmLink:
    return RmLink(meaning=meaning, type=type, target=target)


def example_of(layout: Iterable[tuple[CanonicalRecord, Iterable[Tier]]]) -> LinkExample:
    records: list[CanonicalRecord] = []
    assignments: dict[str, TierAssignment] = {}
    for record, tiers in layout:
        records.append(record)
        assignments[record.record_id] = make_assignment(record, tiers)
    return LinkExample(records=tuple(records), assignments=assignments)


def pairs(edges: Iterable[Edge]) -> set[tuple[str, str]]:
    return {(e.src_record_id, e.dst_record_id) for e in edges}


def propose(source: RmLinkSource, example: LinkExample) -> list[Edge]:
    return list(source.propose(list(example.records), dict(example.assignments)))


def linked(
    target: CanonicalRecord, target_uri: str, *, target_tiers: Iterable[Tier] = (1,)
) -> list[Edge]:
    """Return the edges of a Tier 0 diagnosis that links to ``target_uri``."""
    diagnosis = entry(1, DIAGNOSIS, links=[link(target_uri)])
    return propose(RmLinkSource(), example_of([(diagnosis, {0}), (target, target_tiers)]))


# --- the conformance suite ------------------------------------------------------


class TestRmLinkSourceConforms(LinkSourceSuite):
    @pytest.fixture
    def source(self) -> LinkSource:
        return RmLinkSource()

    @pytest.fixture
    def example(self) -> LinkExample:
        """EHR A: an encounter diagnosis (Tier 0) links to a problem-list entry
        (Tier 1), which links to a family history entry (Tier 2), which links
        back to the problem. Decoys: links to the entry itself, to a record in
        EHR B, to the problem through EHR B's ID, to an unassigned record, to a
        record that is not given, to the whole problem list, with a blank
        meaning and with a malformed target. In EHR B a Tier 1 entry links to
        another by a percent-encoded path, to a Tier 2 entry by a relative URI,
        and, also relative, to EHR A's problem, which gives no edge."""
        problem = entry(2, PROBLEM)
        family_target = entry(3, FAMILY)
        other_ehr = entry(4, DIAGNOSIS, ehr_id=EHR_B)
        unassigned = entry(5, MEDICATION)
        absent = entry(6, MEDICATION)
        family = entry(3, FAMILY, links=[link(uri(problem), meaning="SYNTHETIC noted with")])
        problem = entry(2, PROBLEM, links=[link(uri(family_target))])
        diagnosis = entry(
            1,
            DIAGNOSIS,
            links=[
                link(uri(problem)),
                link(uri(entry(1, DIAGNOSIS))),
                link(uri(other_ehr)),
                link(uri(problem, ehr_id=EHR_B)),
                link(uri(unassigned)),
                link(uri(absent)),
                link(uri(problem, "")),
                link(uri(problem), meaning=" "),
                link(f"ehr://{EHR_A}/{problem.provenance.composition_uid}"),
            ],
        )
        b_target = entry(7, MEDICATION, ehr_id=EHR_B)
        b_problem = entry(9, PROBLEM, ehr_id=EHR_B)
        b_source = entry(
            8,
            DIAGNOSIS,
            ehr_id=EHR_B,
            links=[
                link(uri(b_target, encoded(MEDICATION))),
                link(relative(b_problem)),
                link(relative(problem)),
            ],
        )
        return example_of(
            [
                (diagnosis, {0}),
                (problem, {1}),
                (family, {2}),
                (other_ehr, {1}),
                (unassigned, set()),
                (b_target, {1}),
                (b_problem, {2}),
                (b_source, {1}),
            ]
        )


# --- criterion 1 ----------------------------------------------------------------


def test_a_link_from_an_encounter_diagnosis_to_a_problem_list_entry_gives_one_edge() -> None:
    problem = entry(2, PROBLEM)
    target = uri(problem)
    diagnosis = entry(1, DIAGNOSIS, links=[link(target)])
    example = example_of([(diagnosis, {0}), (problem, {1})])

    edges = propose(RmLinkSource(), example)

    assert len(edges) == 1
    (edge,) = edges
    assert (edge.src_record_id, edge.dst_record_id) == (diagnosis.record_id, problem.record_id)
    assert edge.edge_type == "rm_link"
    assert edge.source == "rm_link"
    assert dict(edge.evidence) == {"meaning": MEANING, "type": TYPE, "target": target}
    assert edge.weight == 1.0


def test_the_edge_goes_one_way_only() -> None:
    problem = entry(2, PROBLEM)
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem))])

    edges = propose(RmLinkSource(), example_of([(diagnosis, {0}), (problem, {1})]))

    assert pairs(edges) == {(diagnosis.record_id, problem.record_id)}


def test_two_entries_that_link_to_each_other_give_an_edge_each_way() -> None:
    problem = entry(2, PROBLEM, links=[link(uri(entry(1, DIAGNOSIS)))])
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem))])

    edges = propose(RmLinkSource(), example_of([(diagnosis, {0}), (problem, {1})]))

    assert pairs(edges) == {
        (diagnosis.record_id, problem.record_id),
        (problem.record_id, diagnosis.record_id),
    }


def test_entries_in_the_same_tier_are_linked() -> None:
    """Unlike ``shared_code``, an explicit LINK is followed whatever the tiers."""
    problem = entry(2, PROBLEM)
    for tiers in ({0}, {1}, {0, 1}, {2}):
        diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem))])
        example = example_of([(diagnosis, tiers), (problem, tiers)])
        assert pairs(propose(RmLinkSource(), example)) == {
            (diagnosis.record_id, problem.record_id)
        }, tiers


def test_a_link_to_or_from_a_tier2_entry_gives_an_edge() -> None:
    problem, family = entry(2, PROBLEM), entry(3, FAMILY)
    to_family = entry(2, PROBLEM, links=[link(uri(family))])
    from_family = entry(3, FAMILY, links=[link(uri(problem))])

    assert pairs(propose(RmLinkSource(), example_of([(to_family, {1}), (family, {2})]))) == {
        (problem.record_id, family.record_id)
    }
    assert pairs(propose(RmLinkSource(), example_of([(problem, {1}), (from_family, {2})]))) == {
        (family.record_id, problem.record_id)
    }


# --- how a target is resolved ---------------------------------------------------


def test_a_target_by_versioned_object_id_resolves() -> None:
    problem = entry(2, PROBLEM)
    assert len(linked(problem, uri(problem, locator=object_id(problem)))) == 1


def test_a_target_naming_another_version_of_the_composition_resolves() -> None:
    """The version is not compared: the index holds one version per composition."""
    problem = entry(2, PROBLEM, version=3)
    target = uri(problem, locator=f"{object_id(problem)}::other.system.example::1")
    assert len(linked(problem, target)) == 1


def test_a_target_with_a_system_id_resolves() -> None:
    problem = entry(2, PROBLEM)
    assert len(linked(problem, uri(problem, system="cdr.example.org"))) == 1


def test_identifiers_are_compared_as_uuids_whatever_their_case() -> None:
    problem = entry(2, PROBLEM)
    target = uri(problem, locator=object_id(problem).upper())
    assert object_id(problem).upper() != object_id(problem)
    assert len(linked(problem, target)) == 1


def test_a_target_inside_the_entry_resolves_to_the_entry() -> None:
    problem = entry(2, PROBLEM)
    assert len(linked(problem, uri(problem, f"{PROBLEM}/data[at0001]/items[at0002]"))) == 1


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "/content[openEHR-EHR-SECTION.adhoc.v1]",
        "/context",
        f"{PROBLEM}x",
        f"{PROBLEM}#2",
        PROBLEM.replace("[", "[ ", 1),
        f"{PROBLEM} ",
    ],
)
def test_a_target_that_names_no_entry_gives_no_edge(path: str) -> None:
    """The whole composition, a section, the context, or a path that is not the
    entry's: the path is compared literally and must be the entry's path or
    continue it with ``/``."""
    problem = entry(2, PROBLEM)
    assert linked(problem, uri(problem, path)) == []


def test_a_target_that_names_two_records_gives_no_edge() -> None:
    """Not something the flattener writes; if it happens the target is ambiguous."""
    outer = entry(2, "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]")
    inner = entry(2, "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1]/items[at0001]")
    target = uri(outer, f"{inner.provenance.entry_path}/value")
    diagnosis = entry(1, MEDICATION, links=[link(target)])
    example = example_of([(diagnosis, {0}), (outer, {1}), (inner, {1})])

    assert propose(RmLinkSource(), example) == []


# --- one EHR --------------------------------------------------------------------


def test_a_link_to_a_record_in_another_ehr_gives_no_edge() -> None:
    other = entry(2, PROBLEM, ehr_id=EHR_B)
    assert linked(other, uri(other)) == []


def test_a_target_whose_ehr_id_is_not_the_records_gives_no_edge() -> None:
    """The URI names EHR B; the composition it names is in EHR A."""
    problem = entry(2, PROBLEM)
    assert linked(problem, uri(problem, ehr_id=EHR_B)) == []


def test_a_target_in_the_carriers_ehr_that_names_a_composition_of_another_gives_no_edge() -> None:
    other = entry(2, PROBLEM, ehr_id=EHR_B)
    assert linked(other, uri(other, ehr_id=EHR_A)) == []


def test_links_within_another_ehr_are_followed_there() -> None:
    target = entry(2, PROBLEM, ehr_id=EHR_B)
    carrier = entry(1, DIAGNOSIS, ehr_id=EHR_B, links=[link(uri(target))])
    edges = propose(RmLinkSource(), example_of([(carrier, {0}), (target, {1})]))
    assert pairs(edges) == {(carrier.record_id, target.record_id)}


# --- what fails closed ----------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    [
        " ",
        "http://example.org/x",
        "ehr:",
        "ehr:/",
        f"ehr:{EHR_A}/compositions/c0000000-0000-4000-8000-000000000002{PROBLEM}",
        f"ehr:/not-a-uuid/compositions/c0000000-0000-4000-8000-000000000002{PROBLEM}",
        f"ehr:/{EHR_A}/c0000000-0000-4000-8000-000000000002{PROBLEM}",
        f"ehr:/{EHR_A}/directory",
        f"ehr:/{EHR_A}/compositions/not-a-uuid{PROBLEM}",
        f"ehr:/{EHR_A}/compositions/c0000000000040008000000000000002{PROBLEM}",
        f"ehr:/{EHR_A}/compositions/{{c0000000-0000-4000-8000-000000000002}}{PROBLEM}",
        f"ehr:/{EHR_A}/compositions/c0000000-0000-4000-8000-000000000002::{PROBLEM}",
        f"ehr:/{EHR_A}/compositions/c0000000-0000-4000-8000-000000000002::sys::0{PROBLEM}",
        f"ehr:/{EHR_A}/compositions/c0000000-0000-4000-8000-000000000002::sys{PROBLEM}",
        f"ehr:///{EHR_A}/compositions/c0000000-0000-4000-8000-000000000002{PROBLEM}",
        f" ehr:/{EHR_A}/compositions/c0000000-0000-4000-8000-000000000002{PROBLEM}",
        f"EHR:/{EHR_A}/compositions/c0000000-0000-4000-8000-000000000002{PROBLEM}",
        # The form the client's integration tests send, which is not the
        # Architecture Overview's: there the first segment after "//" is a
        # system ID and the second the EHR ID.
        f"ehr://{EHR_A}/c0000000-0000-4000-8000-000000000002::local.ehrbase.org::1{PROBLEM}",
    ],
)
def test_a_malformed_target_gives_no_edge(target: str) -> None:
    problem = entry(2, PROBLEM)
    assert linked(problem, target) == []


@pytest.mark.parametrize(
    ("meaning", "type_"), [("", TYPE), (" ", TYPE), (MEANING, ""), (MEANING, "\t")]
)
def test_a_link_with_a_blank_meaning_or_type_gives_no_edge(meaning: str, type_: str) -> None:
    problem = entry(2, PROBLEM)
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem), meaning=meaning, type=type_)])
    assert propose(RmLinkSource(), example_of([(diagnosis, {0}), (problem, {1})])) == []


def test_meaning_and_type_are_copied_verbatim() -> None:
    problem = entry(2, PROBLEM)
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem), meaning=" SYNTHETIC x ", type="T")])
    (edge,) = propose(RmLinkSource(), example_of([(diagnosis, {0}), (problem, {1})]))
    assert (edge.evidence["meaning"], edge.evidence["type"]) == (" SYNTHETIC x ", "T")


def test_a_link_given_twice_gives_one_edge() -> None:
    """The flattener appends the composition's links to each entry's, so an
    entry can carry the same LINK twice."""
    problem = entry(2, PROBLEM)
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem)), link(uri(problem))])
    edges = propose(RmLinkSource(), example_of([(diagnosis, {0}), (problem, {1})]))
    assert len(edges) == 1


def test_two_links_with_different_evidence_to_one_target_give_two_edges() -> None:
    problem = entry(2, PROBLEM)
    diagnosis = entry(
        1, DIAGNOSIS, links=[link(uri(problem)), link(uri(problem), meaning="SYNTHETIC other")]
    )
    edges = propose(RmLinkSource(), example_of([(diagnosis, {0}), (problem, {1})]))
    assert {e.evidence["meaning"] for e in edges} == {MEANING, "SYNTHETIC other"}
    assert pairs(edges) == {(diagnosis.record_id, problem.record_id)}


def test_a_link_to_the_entry_itself_gives_no_edge() -> None:
    diagnosis = entry(1, DIAGNOSIS)
    carrier = entry(1, DIAGNOSIS, links=[link(uri(diagnosis))])
    assert propose(RmLinkSource(), example_of([(carrier, {0})])) == []


def test_a_composition_level_link_gives_an_edge_from_each_entry_but_the_target() -> None:
    """The flattener gives every entry of a composition its composition's links."""
    target = entry(1, SECOND_DIAGNOSIS)
    shared = link(uri(target))
    first = entry(1, DIAGNOSIS, links=[shared])
    second = entry(1, SECOND_DIAGNOSIS, links=[shared])
    medication = entry(1, MEDICATION, links=[shared])

    edges = propose(RmLinkSource(), example_of([(first, {0}), (second, {1}), (medication, {1})]))

    assert pairs(edges) == {
        (first.record_id, second.record_id),
        (medication.record_id, second.record_id),
    }


def test_a_link_to_an_unassigned_record_gives_no_edge() -> None:
    problem = entry(2, PROBLEM)
    assert linked(problem, uri(problem), target_tiers=set()) == []


def test_a_link_from_an_unassigned_record_gives_no_edge() -> None:
    problem = entry(2, PROBLEM)
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem))])
    assert propose(RmLinkSource(), example_of([(diagnosis, set()), (problem, {1})])) == []


def test_a_link_to_a_record_that_is_not_given_gives_no_edge_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    absent = entry(2, PROBLEM)
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(absent))])

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        edges = propose(RmLinkSource(), example_of([(diagnosis, {0})]))

    assert edges == []
    logged = [r for r in caplog.records if r.name == LOGGER]
    assert len(logged) == 1
    assert diagnosis.record_id in logged[0].getMessage()


def test_every_dropped_link_is_logged_without_its_meaning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    problem = entry(2, PROBLEM)
    dropped = [
        link(uri(problem), meaning=""),
        link("not a uri"),
        link(uri(problem, "")),
        link(uri(entry(1, DIAGNOSIS))),
        link(uri(problem, ehr_id=EHR_B)),
    ]
    diagnosis = entry(1, DIAGNOSIS, links=dropped)

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        edges = propose(RmLinkSource(), example_of([(diagnosis, {0}), (problem, {1})]))

    assert edges == []
    logged = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert len(logged) == len(dropped)
    assert all(MEANING not in message for message in logged)


# --- what the suite cannot check (ADR-0020) -------------------------------------


def test_evidence_and_weight_do_not_depend_on_other_records() -> None:
    problem = entry(2, PROBLEM)
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem))])
    alone = example_of([(diagnosis, {0}), (problem, {1})])
    crowded = example_of(
        [
            (diagnosis, {0}),
            (problem, {1}),
            (entry(3, FAMILY, links=[link(uri(problem))]), {2}),
            (entry(2, FAMILY), {2}),
            (entry(4, MEDICATION, links=[link(uri(problem))]), {1}),
        ]
    )
    source = RmLinkSource(weight=0.25)
    pair = (diagnosis.record_id, problem.record_id)

    in_alone = set(propose(source, alone))
    in_crowded = {e for e in propose(source, crowded) if (e.src_record_id, e.dst_record_id) == pair}

    assert in_alone == in_crowded
    assert {e.weight for e in in_alone} == {0.25}


def test_name_and_weight_are_configuration() -> None:
    problem = entry(2, PROBLEM)
    diagnosis = entry(1, DIAGNOSIS, links=[link(uri(problem))])
    example = example_of([(diagnosis, {0}), (problem, {1})])

    edges = propose(RmLinkSource(name="links", weight=2), example)

    assert {(e.source, e.weight) for e in edges} == {("links", 2.0)}


@pytest.mark.parametrize("weight", [math.inf, -math.inf, math.nan])
def test_a_weight_that_is_not_finite_is_refused(weight: float) -> None:
    with pytest.raises(ValueError, match="weight"):
        RmLinkSource(weight=weight)


def test_a_blank_name_is_refused() -> None:
    with pytest.raises(ValueError, match="name"):
        RmLinkSource(name=" ")


# --- percent-encoded paths (review of #89) ----------------------------------------


def test_a_percent_encoded_path_is_decoded_once_and_resolves() -> None:
    """EHRbase refuses ``[``, ``]`` and spaces in an absolute DV_EHR_URI, so a
    target written for machine use is percent-encoded (RFC 3986)."""
    problem = entry(2, PROBLEM)
    target = uri(problem, encoded(PROBLEM))
    assert "%5B" in target

    (edge,) = linked(problem, target)

    assert edge.dst_record_id == problem.record_id
    assert edge.evidence["target"] == target


def test_an_encoded_path_inside_the_entry_resolves_to_the_entry() -> None:
    problem = entry(2, PROBLEM)
    path = encoded(f"{PROBLEM}/data[at0001]/events[at0002 and name/value='any event']")
    assert len(linked(problem, uri(problem, path))) == 1


def test_lower_case_and_partial_escapes_are_decoded() -> None:
    problem = entry(2, PROBLEM)
    partial = PROBLEM.replace("[", "%5b").replace("]", "%5D")
    assert len(linked(problem, uri(problem, partial))) == 1


def test_an_encoded_name_with_a_slash_quote_or_non_ascii_letter_resolves() -> None:
    path = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1,'SYNTHETIC \\'\u00fc/x']"
    problem = entry(2, path)
    target = uri(problem, quote(path, safe="/").replace("/x", "%2Fx"))
    assert len(linked(problem, target)) == 1


def test_a_double_encoded_path_is_not_decoded_twice() -> None:
    problem = entry(2, PROBLEM)
    twice = quote(encoded(PROBLEM), safe="/")
    assert "%255B" in twice
    assert linked(problem, uri(problem, twice)) == []


@pytest.mark.parametrize(
    "path",
    [
        f"{PROBLEM}%",
        f"{PROBLEM}%2",
        PROBLEM.replace("[", "%5G", 1),
        PROBLEM.replace("[", "%ZZ", 1),
        f"{PROBLEM}/%FF",
        f"{PROBLEM}/%C3",
    ],
)
def test_a_malformed_escape_gives_no_edge_and_is_logged(
    path: str, caplog: pytest.LogCaptureFixture
) -> None:
    problem = entry(2, PROBLEM)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert linked(problem, uri(problem, path)) == []
    (logged,) = [r for r in caplog.records if r.name == LOGGER]
    assert logged.levelno == logging.WARNING


def test_an_encoded_leading_slash_is_not_a_path() -> None:
    """The path starts at the first literal ``/`` after the locator."""
    problem = entry(2, PROBLEM)
    assert linked(problem, uri(problem, quote(PROBLEM, safe=""))) == []


# --- relative URIs (Architecture Overview 11.3.1.4) ---------------------------------


def test_a_relative_target_resolves_in_the_carriers_ehr() -> None:
    problem = entry(2, PROBLEM)
    target = relative(problem)
    (edge,) = linked(problem, target)
    assert edge.dst_record_id == problem.record_id
    assert edge.evidence["target"] == target


def test_a_relative_target_follows_the_locator_path_and_decoding_rules() -> None:
    problem = entry(2, PROBLEM, version=2)
    oid = object_id(problem)
    for target in [
        f"ehr:compositions/{oid}{PROBLEM}",
        f"ehr:compositions/{oid.upper()}::other.example::1{PROBLEM}",
        relative(problem, encoded(PROBLEM)),
        relative(problem, f"{PROBLEM}/data[at0001]"),
    ]:
        assert len(linked(problem, target)) == 1, target


def test_a_relative_target_in_another_ehr_gives_no_edge() -> None:
    other = entry(2, PROBLEM, ehr_id=EHR_B)
    assert linked(other, relative(other)) == []


@pytest.mark.parametrize(
    "target",
    [
        "ehr:directory",
        "ehr:compositions/",
        "ehr:compositions/not-a-uuid/content[x]",
        "ehr:/compositions/c0000000-0000-4000-8000-000000000002/content[x]",
        "ehr:compositions//c0000000-0000-4000-8000-000000000002/content[x]",
        "ehr:ehr/compositions/c0000000-0000-4000-8000-000000000002/content[x]",
    ],
)
def test_a_malformed_relative_target_gives_no_edge(target: str) -> None:
    problem = entry(2, PROBLEM)
    assert linked(problem, target) == []


@pytest.mark.parametrize("scheme", ["EHR:", "Ehr:", "eHr:"])
def test_only_the_lower_case_scheme_is_read(scheme: str) -> None:
    """A choice recorded in ADR-0020: the scheme is not folded to lower case."""
    problem = entry(2, PROBLEM)
    assert linked(problem, scheme + uri(problem).removeprefix("ehr:")) == []
    assert linked(problem, scheme + relative(problem).removeprefix("ehr:")) == []


# --- mutants that survived the first review -------------------------------------


@pytest.mark.parametrize("path", ["", "/"])
def test_a_whole_composition_target_is_logged_as_such_at_warning(
    path: str, caplog: pytest.LogCaptureFixture
) -> None:
    problem = entry(2, PROBLEM)
    for target in (uri(problem, path), relative(problem, path)):
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            assert linked(problem, target) == []
        (logged,) = [r for r in caplog.records if r.name == LOGGER]
        assert logged.levelno == logging.WARNING
        assert "whole composition" in logged.getMessage()


def test_a_newline_in_a_path_is_part_of_the_path() -> None:
    """A name may hold a newline; raw or encoded, the path is compared as it is."""
    path = "/content[openEHR-EHR-EVALUATION.problem_diagnosis.v1,'SYNTHETIC a\nb']"
    problem = entry(2, path)
    assert "\n" in path
    assert len(linked(problem, relative(problem))) == 1
    assert len(linked(problem, uri(problem, encoded(path)))) == 1
    assert linked(entry(2, PROBLEM), uri(entry(2, PROBLEM), f"{PROBLEM}\n")) == []


def test_the_weight_does_not_depend_on_how_many_links_the_carrier_has() -> None:
    problem, medication = entry(2, PROBLEM), entry(3, MEDICATION)
    few = entry(1, DIAGNOSIS, links=[link(uri(problem))])
    many = entry(
        1,
        DIAGNOSIS,
        links=[
            link(uri(problem)),
            link(uri(medication)),
            link(uri(problem), meaning="SYNTHETIC other"),
            link("not a uri"),
        ],
    )
    source = RmLinkSource(weight=0.75)

    def to_problem(carrier: CanonicalRecord) -> set[Edge]:
        example = example_of([(carrier, {0}), (problem, {1}), (medication, {1})])
        return {
            e
            for e in propose(source, example)
            if e.dst_record_id == problem.record_id and e.evidence["meaning"] == MEANING
        }

    assert to_problem(few) == to_problem(many)
    assert {e.weight for e in to_problem(many)} == {0.75}


def test_parse_target_returns_what_a_target_names_or_none() -> None:
    problem = entry(2, PROBLEM)
    oid = UUID(object_id(problem))
    assert parse_target(uri(problem, encoded(PROBLEM))) == RmLinkTarget(EHR_A, oid, PROBLEM)
    assert parse_target(relative(problem, "/")) == RmLinkTarget(None, oid, "")
    assert parse_target(uri(problem, f"{PROBLEM}%")) is None
    assert parse_target("not a uri") is None
