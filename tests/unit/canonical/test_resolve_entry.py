"""Reading an entry back by its entry path, against canonical JSON (issue 95, ADR-0021).

The flattener's ``#<n>`` is a position in canonical JSON document order. AQL
rows of repeated siblings come back in PostgreSQL heap order on EHRbase
2.40.0, so the n-th row is not the n-th entry. ``resolve_entry`` is the one
supported way to read an entry back; these tests pin how it reads a path and
that it fails closed.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ehr_strata.canonical import (
    AmbiguousEntryPathError,
    EntryNotFoundError,
    EntryPath,
    EntryPathError,
    EntryPathStep,
    MalformedEntryPathError,
    NotACompositionError,
    entry_nodes,
    fetch_entry,
    flatten,
    parse_entry_path,
    resolve_entry,
)
from ehr_strata.contracts import Provenance

FIXTURES = Path(__file__).parent / "fixtures"
EHR_ID = UUID("11111111-1111-4111-8111-111111111111")
COMMITTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SECTION = "openEHR-EHR-SECTION.adhoc.v1"
BP = "openEHR-EHR-OBSERVATION.blood_pressure.v2"
LAB = "openEHR-EHR-OBSERVATION.laboratory_test_result.v1"


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def records(composition: Any) -> list[Any]:
    return list(flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED).records)


def twin_sections() -> dict[str, Any]:
    """The encounter fixture with its first section repeated: ordinals on ancestors."""
    composition = load("encounter.json")
    composition["content"].insert(1, copy.deepcopy(composition["content"][0]))
    return composition


# --- parsing --------------------------------------------------------------------


def test_a_path_is_parsed_into_steps_and_an_ordinal() -> None:
    parsed = parse_entry_path(f"/content[{SECTION},'it\\'s a\\\\b']/items[{BP}]#2")
    assert parsed == EntryPath(
        steps=(
            EntryPathStep(attribute="content", node_id=SECTION, name="it's a\\b"),
            EntryPathStep(attribute="items", node_id=BP, name=None),
        ),
        ordinal=2,
    )
    assert parsed.aql_path == f"/content[{SECTION},'it\\'s a\\\\b']/items[{BP}]"
    assert str(parsed) == f"/content[{SECTION},'it\\'s a\\\\b']/items[{BP}]#2"


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "content[X]",
        "/items[X]",  # the first step is always content
        "/content[X]/content[Y]",  # below the first, always items
        "/content[X]/data[at0001]",
        "/content[]",
        "/content[X,]",
        "/content[X,'a]",
        "/content[X,'a'",
        "/content[X,'a\\x']",  # only \\ and \' are escapes
        '/content[X,"a"]',  # the flattener writes single quotes only
        "/content[X, 'a']",
        "/content[X and name/value='a']",
        "/content[X]#0",
        "/content[X]#01",
        "/content[X]#",
        "/content[X]#2#3",
        "/content[X]#" + "1" * 19,  # beyond the 18 digits an ordinal may have
        "/content[X]#" + "1" * 5000,  # beyond Python's int-string limit as well
        "/content[X]/",
        "/content[X] ",
        " /content[X]",
        "/content[X]\n",
        "/content[X y]",
    ],
)
def test_what_the_flattener_does_not_write_is_malformed(path: str) -> None:
    with pytest.raises(MalformedEntryPathError):
        parse_entry_path(path)
    with pytest.raises(MalformedEntryPathError):
        resolve_entry(load("encounter.json"), path)


def test_a_path_that_is_not_a_string_is_malformed() -> None:
    with pytest.raises(MalformedEntryPathError):
        parse_entry_path(42)  # type: ignore[arg-type]


def test_errors_are_value_errors_and_hold_no_path_in_their_text() -> None:
    path = f"/content[{SECTION},'SYNTHETIC secret name']/items[{BP}]#9"
    with pytest.raises(EntryPathError) as caught:
        resolve_entry(load("encounter.json"), path)
    assert isinstance(caught.value, ValueError)
    assert "secret" not in str(caught.value)
    assert "secret" not in repr(caught.value)
    assert caught.value.entry_path == path


# --- resolving ------------------------------------------------------------------


def test_every_record_of_the_fixture_resolves_to_its_own_entry() -> None:
    composition = load("encounter.json")
    found = records(composition)
    section = composition["content"][0]
    assert [r.provenance.entry_path for r in found][:2] == [
        f"/content[{SECTION}]/items[{BP},'Blood pressure']#1",
        f"/content[{SECTION}]/items[{BP},'Blood pressure']#2",
    ]
    assert resolve_entry(composition, found[0].provenance.entry_path) is section["items"][0]
    assert resolve_entry(composition, found[1].provenance.entry_path) is section["items"][1]
    nodes = [resolve_entry(composition, r.provenance.entry_path) for r in found]
    assert len({id(node) for node in nodes}) == len(found)
    assert [node["archetype_node_id"] for node in nodes] == [
        r.provenance.archetype_node_id for r in found
    ]


def test_ordinals_on_ancestors_follow_document_order() -> None:
    composition = twin_sections()
    first, second = composition["content"][0], composition["content"][1]
    outer = f"/content[{SECTION},'SYNTHETIC vital signs']"
    bp = f"/items[{BP},'Blood pressure']"
    assert resolve_entry(composition, f"{outer}{bp}#1") is first["items"][0]
    assert resolve_entry(composition, f"{outer}{bp}#2") is first["items"][1]
    assert resolve_entry(composition, f"{outer}{bp}#3") is second["items"][0]
    assert resolve_entry(composition, f"{outer}{bp}#4") is second["items"][1]
    lab = f"/items[{SECTION}]/items[{LAB}]"
    assert resolve_entry(composition, f"{outer}{lab}#2") is second["items"][2]["items"][0]


def test_a_shared_path_without_its_ordinal_is_ambiguous() -> None:
    composition = load("encounter.json")
    path = f"/content[{SECTION}]/items[{BP},'Blood pressure']"
    with pytest.raises(AmbiguousEntryPathError):
        resolve_entry(composition, path)


@pytest.mark.parametrize("ordinal", [3, 4, 99])
def test_an_ordinal_beyond_the_matches_selects_nothing(ordinal: int) -> None:
    composition = load("encounter.json")
    path = f"/content[{SECTION}]/items[{BP},'Blood pressure']#{ordinal}"
    with pytest.raises(EntryNotFoundError):
        resolve_entry(composition, path)


def test_an_ordinal_on_a_path_only_one_entry_has_selects_nothing() -> None:
    composition = load("encounter.json")
    paths = [r.provenance.entry_path for r in records(composition)]
    unique = next(p for p in paths if "#" not in p)
    assert resolve_entry(composition, unique) is not None
    with pytest.raises(EntryNotFoundError):
        resolve_entry(composition, unique + "#1")


def test_a_path_in_another_form_than_the_flattener_writes_selects_nothing() -> None:
    """No nearest entry: an AQL path that would also match is not read as this one."""
    composition = load("encounter.json")
    paths = [r.provenance.entry_path for r in records(composition)]
    unique = next(p for p in paths if "#" not in p and ",'" not in p.rsplit("/", 1)[1])
    head, last = unique.rsplit("/", 1)
    node_id = last[last.index("[") + 1 : -1]
    named = resolve_entry(composition, unique)["name"]["value"]
    with pytest.raises(EntryNotFoundError):
        resolve_entry(composition, f"{head}/{last[: last.index('[')]}[{node_id},'{named}']")


def test_a_name_that_differs_selects_nothing() -> None:
    composition = load("encounter.json")
    path = f"/content[{SECTION}]/items[{BP},'blood pressure']#1"
    with pytest.raises(EntryNotFoundError):
        resolve_entry(composition, path)


def test_a_reordered_version_resolves_by_position() -> None:
    """The known limitation (ADR-0019, ADR-0021): an ordinal is a position."""
    composition = load("encounter.json")
    readings = composition["content"][0]["items"]
    readings[0], readings[1] = readings[1], readings[0]
    path = f"/content[{SECTION}]/items[{BP},'Blood pressure']#1"
    assert resolve_entry(composition, path) is readings[0]


def test_unnamed_repeated_siblings_are_not_resolved() -> None:
    composition = load("encounter.json")
    for reading in composition["content"][0]["items"][:2]:
        del reading["name"]
    path = f"/content[{SECTION}]/items[{BP}]"
    with pytest.raises(EntryNotFoundError):
        resolve_entry(composition, path)
    with pytest.raises(EntryNotFoundError):
        resolve_entry(composition, path + "#1")


@pytest.mark.parametrize(
    "document",
    [None, [], "COMPOSITION", {"_type": "OBSERVATION"}, {"content": []}],
)
def test_what_is_not_a_composition_is_refused(document: Any) -> None:
    with pytest.raises(NotACompositionError):
        resolve_entry(document, f"/content[{BP}]")


def test_entry_nodes_lists_every_resolvable_entry_in_document_order() -> None:
    composition = twin_sections()
    listed = entry_nodes(composition)
    assert [path for path, _ in listed] == [r.provenance.entry_path for r in records(composition)]
    for path, node in listed:
        assert resolve_entry(composition, path) is node


def test_entry_nodes_refuses_what_is_not_a_composition() -> None:
    with pytest.raises(NotACompositionError):
        entry_nodes({"_type": "SECTION", "items": []})


def test_an_ordinal_of_eighteen_digits_parses() -> None:
    assert parse_entry_path("/content[X]#" + "9" * 18).ordinal == 10**18 - 1


def test_an_entry_without_a_record_is_listed_and_resolved_without_tier_filtering() -> None:
    """A documented decision (ADR-0021 amendment of issue 95): the resolver reads CDR content.

    An entry the flattener refuses to make a record of, here a family history
    whose subject is not one of the three it reads (the Tier 2 fail-closed
    case), is still listed by ``entry_nodes`` and returned by
    ``resolve_entry``. Callers check the record's tier and the caller's scope
    before reading an entry back.
    """
    composition = load("encounter.json")
    family = next(
        node
        for node in composition["content"]
        if node["archetype_node_id"] == "openEHR-EHR-EVALUATION.family_history.v2"
    )
    family["subject"] = {"_type": "PARTY_OTHER_UNKNOWN"}
    result = flatten(composition, ehr_id=EHR_ID, time_committed=COMMITTED)
    path = "/content[openEHR-EHR-EVALUATION.family_history.v2]"
    assert path not in {r.provenance.entry_path for r in result.records}
    assert any(d.path == path and d.problem == "entry_skipped" for d in result.diagnostics)
    assert path in {p for p, _ in entry_nodes(composition)}
    assert resolve_entry(composition, path) is family


# --- reading through the client -------------------------------------------------


class _Version:
    def __init__(self, body: dict[str, Any] | None) -> None:
        self.body = body


class _Client:
    def __init__(self, body: dict[str, Any] | None) -> None:
        self._body = body
        self.calls: list[tuple[UUID, str]] = []

    async def get_composition(self, ehr_id: UUID, uid: str) -> _Version:
        self.calls.append((ehr_id, uid))
        return _Version(self._body)


def _provenance(entry_path: str) -> Provenance:
    return Provenance(
        ehr_id=EHR_ID,
        composition_uid="c0000000-0000-4000-8000-000000000016::local.ehrbase.org::1",
        entry_path=entry_path,
        template_id="synthetic.fixture.encounter.v0",
        archetype_node_id=BP,
        time_committed=COMMITTED,
    )


@pytest.mark.anyio
async def test_fetch_entry_reads_the_version_named_by_the_provenance() -> None:
    composition = load("encounter.json")
    record = records(composition)[1]
    client = _Client(copy.deepcopy(composition))
    entry = await fetch_entry(client, record.provenance)
    assert client.calls == [(record.provenance.ehr_id, record.provenance.composition_uid)]
    assert entry == composition["content"][0]["items"][1]


@pytest.mark.anyio
async def test_fetch_entry_fails_closed_without_a_body() -> None:
    with pytest.raises(NotACompositionError):
        await fetch_entry(_Client(None), _provenance(f"/content[{BP}]"))
