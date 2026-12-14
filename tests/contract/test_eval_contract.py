"""Contract tests for the evaluation file formats (issue 45, ADR-0023).

Criterion 1: schemas exist for the question file, the ground-truth file
(generator IDs, resolved to UIDs through the manifest), the ratings CSV and
``results.csv``; each round-trips and refuses what it must refuse.

Criterion 2: a ratings row has rater ID, question ID, item ID, a blinded mode
label and a graded relevance value; "not rated" is not a value.

Criterion 3: a results row carries cohort size, question count, mode,
ablation and commit hash.

Beyond the criteria: run files keep provenance and what produced them, carry
the protocol they ran under, are labelled pilot (development questions) or
final (evaluation questions), and mark Tier 2; a report is checked against
its question set.
"""

from __future__ import annotations

import io
import json
import unicodedata
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, get_args
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from ehr_strata.contracts import (
    ContextItem,
    IndexVersion,
    LayeredContext,
    Provenance,
)
from ehr_strata.contracts import eval as ev

EHR = UUID("00000000-0000-4000-8000-000000000001")
OTHER_EHR = UUID("00000000-0000-4000-8000-000000000002")
UID_A = "8849182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1"
UID_B = "9949182c-82ad-4088-a07f-48ead4180515::local.ehrbase.org::1"
R0 = "0" * 63 + "a"
R1 = "0" * 63 + "b"
R2 = "0" * 63 + "c"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
PROTOCOL = ev.ProtocolRef(version="1.0.0", commit=COMMIT, sha256="a" * 64)
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
COHORT = ev.CohortRef(recipe="cohort-50", seed=7, size=50)
PATH = "/content[openEHR-EHR-SECTION.adhoc.v1]/items[0]"


def _question(qid: str = "q-001", patient: str = "p-001", **kw: Any) -> ev.Question:
    fields: dict[str, Any] = {
        "question_id": qid,
        "question_type": "current_medication",
        "patient_generator_id": patient,
        "text": "Which medications is the patient taking now?",
        "as_of": AS_OF,
    }
    fields.update(kw)
    return ev.Question(**fields)


def _question_set(
    split: ev.Split = "development", cohort: ev.CohortRef = COHORT, **kw: Any
) -> ev.QuestionSet:
    return ev.QuestionSet.build(split=split, cohort=cohort, questions=[_question(**kw)])


# Criterion 1: question file ------------------------------------------------


def test_question_set_round_trips_through_json() -> None:
    qs = _question_set()
    again = ev.QuestionSet.model_validate_json(qs.model_dump_json())
    assert again == qs
    assert again.content_sha256 == qs.content_sha256


def test_question_set_hash_covers_the_questions() -> None:
    qs = _question_set()
    data = json.loads(qs.model_dump_json())
    data["questions"][0]["text"] = "Something else?"
    with pytest.raises(ValidationError, match="content_sha256"):
        ev.QuestionSet.model_validate(data)


def test_question_set_hash_covers_the_cohort() -> None:
    qs = _question_set()
    data = json.loads(qs.model_dump_json())
    data["cohort"]["seed"] = 8
    with pytest.raises(ValidationError, match="content_sha256"):
        ev.QuestionSet.model_validate(data)


def test_question_set_hash_is_canonical_in_text_and_time() -> None:
    nfd = unicodedata.normalize("NFD", "Café medications?")
    nfc = unicodedata.normalize("NFC", "Café medications?")
    local = AS_OF.astimezone(timezone(timedelta(hours=3)))
    a = _question_set(text=nfd, as_of=local)
    b = _question_set(text=nfc, as_of=AS_OF)
    assert a.content_sha256 == b.content_sha256
    assert a.questions[0].text == nfc
    assert a.questions[0].as_of.utcoffset() == timedelta(0)


def test_question_order_is_significant() -> None:
    q1, q2 = _question("q-1"), _question("q-2")
    a = ev.QuestionSet.build(split="development", cohort=COHORT, questions=[q1, q2])
    b = ev.QuestionSet.build(split="development", cohort=COHORT, questions=[q2, q1])
    assert a.content_sha256 != b.content_sha256


def test_question_set_split_is_development_or_evaluation() -> None:
    assert set(get_args(ev.Split)) == {"development", "evaluation"}
    data = json.loads(_question_set().model_dump_json())
    data["split"] = "test"
    with pytest.raises(ValidationError):
        ev.QuestionSet.model_validate(data)


def test_question_set_refuses_duplicate_question_ids() -> None:
    with pytest.raises(ValidationError, match="once"):
        ev.QuestionSet.build(split="evaluation", cohort=COHORT, questions=[_question()] * 2)


def test_rating_subset_only_in_the_evaluation_split() -> None:
    with pytest.raises(ValidationError, match="evaluation"):
        _question_set(split="development", for_rating=True)
    assert _question_set(split="evaluation", for_rating=True)


def test_question_refuses_naive_as_of_and_blank_text() -> None:
    with pytest.raises(ValidationError):
        _question(as_of=datetime(2026, 1, 1))
    with pytest.raises(ValidationError):
        _question(text="   ")


def test_splits_share_no_patient() -> None:
    dev = ev.QuestionSet.build(
        split="development", cohort=COHORT, questions=[_question("d1", "p-9")]
    )
    evl = ev.QuestionSet.build(
        split="evaluation", cohort=COHORT, questions=[_question("e1", "p-9")]
    )
    with pytest.raises(ValueError, match="p-9"):
        ev.check_disjoint_splits(dev, evl)
    ok = ev.QuestionSet.build(split="evaluation", cohort=COHORT, questions=[_question("e1", "p-1")])
    ev.check_disjoint_splits(dev, ok)
    with pytest.raises(ValueError, match="split"):
        ev.check_disjoint_splits(ok, dev)


# Criterion 1: ground truth -------------------------------------------------


def _ground_truth(qs: ev.QuestionSet | None = None, **kw: Any) -> ev.GroundTruth:
    qs = qs or _question_set()
    fields: dict[str, Any] = {
        "cohort": qs.cohort,
        "question_set_sha256": qs.content_sha256,
        "judgements": (
            ev.Judgement(question_id="q-001", generator_id="gen-comp-1", entry_path=PATH, grade=2),
        ),
    }
    fields.update(kw)
    return ev.GroundTruth.build(**fields)


def _manifest(**kw: Any) -> ev.Manifest:
    fields: dict[str, Any] = {
        "cohort": COHORT,
        "patients": {"p-001": EHR},
        "compositions": {"gen-comp-1": ev.ManifestEntry(ehr_id=EHR, composition_uid=UID_A)},
    }
    fields.update(kw)
    return ev.Manifest(**fields)


def test_ground_truth_round_trips_and_is_hashed() -> None:
    gt = _ground_truth()
    assert ev.GroundTruth.model_validate_json(gt.model_dump_json()) == gt
    data = json.loads(gt.model_dump_json())
    data["judgements"][0]["grade"] = 3
    with pytest.raises(ValidationError, match="content_sha256"):
        ev.GroundTruth.model_validate(data)


def test_ground_truth_names_generator_ids_not_uids() -> None:
    assert "composition_uid" not in ev.Judgement.model_fields
    assert "generator_id" in ev.Judgement.model_fields


def test_ground_truth_grade_is_graded_and_positive() -> None:
    with pytest.raises(ValidationError):
        ev.Judgement(question_id="q", generator_id="g", entry_path="/x", grade=0)
    with pytest.raises(ValidationError):
        ev.Judgement(question_id="q", generator_id="g", entry_path="/x", grade=True)


def test_ground_truth_resolves_through_the_manifest() -> None:
    resolved = ev.resolve_ground_truth(_ground_truth(), _question_set(), _manifest())
    assert resolved == {"q-001": {(UID_A, PATH): 2}}


def test_ground_truth_refuses_unknown_generator_id_and_other_question_set() -> None:
    with pytest.raises(KeyError, match="gen-comp-1"):
        ev.resolve_ground_truth(_ground_truth(), _question_set(), _manifest(compositions={}))
    other = _question_set(text="Other?")
    with pytest.raises(ValueError, match="question set"):
        ev.resolve_ground_truth(_ground_truth(), other, _manifest())


def test_ground_truth_refuses_another_cohort() -> None:
    other = ev.CohortRef(recipe="cohort-50", seed=8, size=50)
    with pytest.raises(ValueError, match="cohort"):
        ev.resolve_ground_truth(_ground_truth(), _question_set(), _manifest(cohort=other))
    qs = _question_set()
    with pytest.raises(ValueError, match="cohort"):
        ev.resolve_ground_truth(_ground_truth(qs, cohort=other), qs, _manifest())


def test_ground_truth_entry_must_be_in_the_question_patients_ehr() -> None:
    manifest = _manifest(
        compositions={"gen-comp-1": ev.ManifestEntry(ehr_id=OTHER_EHR, composition_uid=UID_A)}
    )
    with pytest.raises(ValueError, match="EHR"):
        ev.resolve_ground_truth(_ground_truth(), _question_set(), manifest)
    with pytest.raises(KeyError, match="p-001"):
        ev.resolve_ground_truth(_ground_truth(), _question_set(), _manifest(patients={}))


def test_ground_truth_refuses_question_not_in_set() -> None:
    judgement = ev.Judgement(
        question_id="q-404", generator_id="gen-comp-1", entry_path=PATH, grade=1
    )
    gt = _ground_truth(judgements=(judgement,))
    with pytest.raises(ValueError, match="q-404"):
        ev.resolve_ground_truth(gt, _question_set(), _manifest())


def test_json_schemas_exist_for_every_file() -> None:
    for model in (ev.QuestionSet, ev.GroundTruth, ev.RunFile, ev.RatingRow, ev.ResultRow):
        schema = model.model_json_schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False


# Run files ------------------------------------------------------------------


def _item(rid: str, uid: str, tiers: frozenset[int], score: float) -> ContextItem:
    return ContextItem(
        record_id=rid,
        tiers=tiers,
        band="current" if 0 in tiers else None,
        text="t",
        codes=(),
        quantities=(),
        entry_time=None,
        score=score,
        reached_by=(),
        rules_fired=("R",),
        provenance=Provenance(
            ehr_id=EHR,
            composition_uid=uid,
            entry_path="/content[openEHR-EHR-OBSERVATION.x.v1]",
            template_id="tpl",
            archetype_node_id="openEHR-EHR-OBSERVATION.x.v1",
            time_committed=AS_OF,
        ),
    )


def _context(tier2_score: float = 0.5) -> LayeredContext:
    return LayeredContext(
        ehr_id=EHR,
        mode="flat_vector",
        as_of=AS_OF,
        tier0=(_item(R0, UID_A, frozenset({0}), 0.9),),
        tier1=(_item(R1, UID_A, frozenset({1}), 0.3),),
        tier2=(_item(R2, UID_B, frozenset({2}), tier2_score),),
        searched_tiers=(0, 1, 2),
        withheld_tiers=(),
        not_requested_tiers=(),
        ablations=frozenset(),
        index_version=IndexVersion(
            rules_version="0.1",
            as_of=AS_OF,
            embedding_model_id="m",
            fts_config="english",
            ingestion_watermark=AS_OF,
        ),
    )


def _run(kind: ev.RunKind = "pilot", ctx: LayeredContext | None = None, **kw: Any) -> ev.RunFile:
    split: ev.Split = "development" if kind == "pilot" else "evaluation"
    qs = _question_set(split=split)
    ctx = ctx or _context()
    fields: dict[str, Any] = {
        "run_kind": kind,
        "arm": "flat_vector",
        "ablation": "none",
        "protocol": PROTOCOL,
        "commit": COMMIT,
        "question_set_sha256": qs.content_sha256,
        "split": split,
        "cohort": COHORT,
        "k": 10,
        "index_version": ctx.index_version,
        "questions": (ev.QuestionRun.from_context("q-001", ctx, k=10, latency_ms=12.5),),
    }
    fields.update(kw)
    return ev.RunFile(**fields)


def test_run_items_keep_provenance_and_tier2_mark() -> None:
    items = _run().questions[0].items
    assert [i.rank for i in items] == [1, 2, 3]
    assert items[0].composition_uid == UID_A
    assert items[0].entry_path.startswith("/content")
    assert [i.tier2 for i in items] == [False, True, False]


def test_run_file_round_trips() -> None:
    run = _run()
    assert ev.RunFile.model_validate_json(run.model_dump_json()) == run


def test_run_file_names_protocol_and_refuses_bad_commit() -> None:
    with pytest.raises(ValidationError):
        _run(commit="abc")
    with pytest.raises(ValidationError):
        _run(protocol=None)


def test_run_cut_at_k() -> None:
    data = json.loads(_run().model_dump_json())
    data["k"] = 1
    with pytest.raises(ValidationError, match="k"):
        ev.RunFile.model_validate(data)


def test_run_items_unique_and_ranked() -> None:
    data = json.loads(_run().model_dump_json())
    data["questions"][0]["items"][1]["rank"] = 1
    with pytest.raises(ValidationError, match="rank"):
        ev.RunFile.model_validate(data)


def test_run_item_entry_path_is_an_absolute_path() -> None:
    data = json.loads(_run().model_dump_json())
    for bad in ("   ", "content[x]", "/"):
        data["questions"][0]["items"][0]["entry_path"] = bad
        with pytest.raises(ValidationError):
            ev.RunFile.model_validate(data)


def test_run_item_tier2_mark_must_match_tiers() -> None:
    data = json.loads(_run().model_dump_json())
    item = data["questions"][0]["items"][1]
    assert item["tiers"] == [2]
    item["tier2"] = False
    with pytest.raises(ValidationError, match="tier2"):
        ev.RunFile.model_validate(data)


def test_arms_and_ablations() -> None:
    assert set(get_args(ev.Arm)) == {"tiered", "flat_vector", "flat_aql", "flat_aql_order"}
    assert set(get_args(ev.AblationLabel)) == {"none", "no_links", "no_time", "no_tier2"}
    assert ev.ARM_MODE["flat_aql_order"] == "flat_aql"
    with pytest.raises(ValidationError, match="tiered"):
        _run(ablation="no_links")
    assert _run(ablation="no_tier2", questions=(), tier2_included=False).ablation == "no_tier2"


def test_no_tier2_run_holds_no_tier2_item() -> None:
    with pytest.raises(ValidationError, match="Tier 2"):
        _run(ablation="no_tier2")


def test_no_tier2_run_records_the_scope_not_the_ablation() -> None:
    # ADR-0023, amendment for #49.
    run = _run(ablation="no_tier2", questions=(), tier2_included=True)
    assert run.tier2_included is True


def test_no_tier2_run_with_a_tier2_item_is_refused_whatever_the_scope() -> None:
    question = ev.QuestionRun.from_context("q-001", _context(), k=10, latency_ms=1.0)
    question = question.model_copy(update={"ablations": ("no_tier2",)})
    assert any(i.tier2 for i in question.items)
    with pytest.raises(ValidationError, match="Tier 2"):
        _run(ablation="no_tier2", questions=(question,), tier2_included=True)


def test_without_tier2_drops_and_closes_up_ranks() -> None:
    run = _run(ctx=_context(tier2_score=0.95)).without_tier2()
    items = run.questions[0].items
    assert [i.record_id for i in items] == [R0, R1]
    assert [i.rank for i in items] == [1, 2]
    assert run.tier2_included is False
    assert run.k == 10
    data = json.loads(run.model_dump_json())
    data["questions"][0]["items"].append(
        {
            **data["questions"][0]["items"][0],
            **{"record_id": R2, "rank": 3, "tier2": True, "tiers": [2], "band": None},
        }
    )
    with pytest.raises(ValidationError, match="Tier 2"):
        ev.RunFile.model_validate(data)


def test_without_tier2_with_tier2_ranked_first() -> None:
    full = _run(ctx=_context(tier2_score=0.99))
    assert full.questions[0].items[0].tier2
    items = full.without_tier2().questions[0].items
    assert [(i.rank, i.record_id) for i in items] == [(1, R0), (2, R1)]


def test_from_context_refuses_mode_mismatch() -> None:
    with pytest.raises(ValueError, match="mode"):
        _run(arm="tiered")


def test_final_run_must_be_on_evaluation_split() -> None:
    with pytest.raises(ValidationError, match="evaluation"):
        _run(kind="final", split="development")


def test_pilot_run_must_be_on_development_split() -> None:
    with pytest.raises(ValidationError, match="development"):
        _run(kind="pilot", split="evaluation")


def test_cohort_is_synthetic_only() -> None:
    with pytest.raises(ValidationError):
        ev.CohortRef(recipe="r", seed=1, size=5, kind="real")  # type: ignore[arg-type]


def test_run_checked_against_its_question_set() -> None:
    qs = _question_set()
    ev.check_run_against(_run(), qs)
    with pytest.raises(ValueError, match="question set"):
        ev.check_run_against(_run(), _question_set(text="Other?"))
    other_split = _question_set(split="evaluation")
    with pytest.raises(ValueError, match="question set"):
        ev.check_run_against(_run(), other_split)
    forged = _run(question_set_sha256=other_split.content_sha256)
    with pytest.raises(ValueError, match="split"):
        ev.check_run_against(forged, other_split)
    stranger = _run(
        questions=(ev.QuestionRun.from_context("q-999", _context(), k=10, latency_ms=1.0),)
    )
    with pytest.raises(ValueError, match="q-999"):
        ev.check_run_against(stranger, qs)
    other_cohort = _run(cohort=ev.CohortRef(recipe="cohort-50", seed=9, size=50))
    with pytest.raises(ValueError, match="cohort"):
        ev.check_run_against(other_cohort, qs)


# Criterion 2: ratings CSV --------------------------------------------------


def _rating(**kw: Any) -> ev.RatingRow:
    fields: dict[str, Any] = {
        "rater_id": "R1",
        "rater_role": "physician",
        "question_id": "q-001",
        "item_id": R0,
        "blinded_label": "B",
        "status": "rated",
        "relevance": 2,
    }
    fields.update(kw)
    return ev.RatingRow(**fields)


def test_rating_row_has_the_required_columns() -> None:
    assert ev.RATINGS_COLUMNS[:5] == (
        "rater_id",
        "rater_role",
        "question_id",
        "item_id",
        "blinded_label",
    )
    assert {"status", "relevance"} <= set(ev.RATINGS_COLUMNS)


def test_not_rated_is_not_a_value() -> None:
    assert _rating(status="not_rated", relevance=None).relevance is None
    with pytest.raises(ValidationError):
        _rating(status="not_rated", relevance=0)
    with pytest.raises(ValidationError):
        _rating(status="rated", relevance=None)
    with pytest.raises(ValidationError):
        _rating(relevance=4)


def test_rater_is_a_code_and_a_role_not_a_name() -> None:
    with pytest.raises(ValidationError):
        _rating(rater_id="Dr Jane Doe")
    with pytest.raises(ValidationError):
        _rating(rater_role="Jane")


def test_rating_item_id_is_a_record_id() -> None:
    with pytest.raises(ValidationError):
        _rating(item_id="r0")


def test_blinded_label_is_not_an_arm_name() -> None:
    for arm in get_args(ev.Arm):
        with pytest.raises(ValidationError):
            _rating(blinded_label=arm)


def test_ratings_csv_round_trips_and_refuses_wrong_header() -> None:
    rows = [_rating(), _rating(item_id=R2, status="not_rated", relevance=None)]
    buf = io.StringIO()
    ev.write_ratings_csv(rows, buf)
    assert ",not_rated," in buf.getvalue()
    assert ev.read_ratings_csv(io.StringIO(buf.getvalue())) == rows
    bad = buf.getvalue().replace("blinded_label", "mode", 1)
    with pytest.raises(ValueError, match="header"):
        ev.read_ratings_csv(io.StringIO(bad))


def test_ratings_csv_parses_relevance_strictly() -> None:
    buf = io.StringIO()
    ev.write_ratings_csv([_rating()], buf)
    for bad in ("2.0", " 2", "+2", "true"):
        text = buf.getvalue().replace(",rated,2", f",rated,{bad}")
        with pytest.raises(ValueError):
            ev.read_ratings_csv(io.StringIO(text))


def test_ratings_csv_refuses_duplicate_judgement() -> None:
    buf = io.StringIO()
    ev.write_ratings_csv([_rating(), _rating()], buf)
    with pytest.raises(ValueError, match="twice"):
        ev.read_ratings_csv(io.StringIO(buf.getvalue()))


# Criterion 3: results.csv --------------------------------------------------


def _result(**kw: Any) -> ev.ResultRow:
    kind = kw.get("run_kind", "pilot")
    qs = _question_set(split="development" if kind == "pilot" else "evaluation")
    fields: dict[str, Any] = {
        "run_kind": "pilot",
        "cohort_kind": "synthetic",
        "cohort_size": 50,
        "question_count": 1,
        "scored_question_count": 1,
        "split": "development" if kind == "pilot" else "evaluation",
        "mode": "tiered",
        "ablation": "none",
        "commit": COMMIT,
        "protocol_version": "1.0.0",
        "protocol_sha256": "a" * 64,
        "question_set_sha256": qs.content_sha256,
        "ground_truth_sha256": "c" * 64,
        "relevance_source": "ground_truth",
        "rules_version": "0.1",
        "embedding_model_id": "m",
        "index_as_of": AS_OF,
        "tier2_included": True,
        "k": 10,
        "recall_at_k": 0.5,
        "precision_at_k": 0.2,
        "ndcg_at_k": 0.4,
        "mrr": 0.6,
        "latency_ms_p50": 10.0,
        "latency_ms_p95": 30.0,
        "bootstrap_seed": 1,
        "bootstrap_resamples": 10000,
        "recall_at_k_ci_low": 0.4,
        "recall_at_k_ci_high": 0.6,
        "ndcg_at_k_ci_low": 0.3,
        "ndcg_at_k_ci_high": 0.5,
    }
    fields.update(kw)
    return ev.ResultRow(**fields)


def test_result_row_carries_the_required_columns() -> None:
    for column in (
        "cohort_size",
        "question_count",
        "mode",
        "ablation",
        "commit",
        "ground_truth_sha256",
        "relevance_source",
    ):
        assert column in ev.RESULTS_COLUMNS


def test_results_csv_round_trips_and_refuses_wrong_header() -> None:
    rows = [_result(), _result(mode="flat_aql_order", embedding_model_id=None)]
    buf = io.StringIO()
    ev.write_results_csv(rows, buf)
    assert ev.read_results_csv(io.StringIO(buf.getvalue())) == rows
    with pytest.raises(ValueError, match="header"):
        ev.read_results_csv(io.StringIO(buf.getvalue().replace("commit", "sha", 1)))


def test_results_csv_parses_ints_and_bools_strictly() -> None:
    buf = io.StringIO()
    ev.write_results_csv([_result()], buf)
    text = buf.getvalue()
    assert ",true," in text
    for old, new in ((",true,", ",yes,"), (",true,", ",1,"), (",50,", ",50.0,"), (",10,", ",1e1,")):
        with pytest.raises(ValueError):
            ev.read_results_csv(io.StringIO(text.replace(old, new, 1)))


def test_result_row_refusals() -> None:
    with pytest.raises(ValidationError):
        _result(commit="HEAD")
    with pytest.raises(ValidationError):
        _result(recall_at_k=1.5)
    with pytest.raises(ValidationError, match="tiered"):
        _result(mode="flat_vector", ablation="no_time")
    with pytest.raises(ValidationError, match="ci"):
        _result(recall_at_k_ci_low=0.7)
    with pytest.raises(ValidationError):
        _result(cohort_kind="real")
    # ADR-0023, amendment for #49: tier2_included records the scope, not the ablation.
    assert _result(ablation="no_tier2", tier2_included=True).tier2_included is True
    with pytest.raises(ValidationError):
        _result(k=301)
    assert _result(k=300).k == 300
    with pytest.raises(ValidationError, match="resamples"):
        _result(bootstrap_resamples=None)
    with pytest.raises(ValidationError, match="scored"):
        _result(scored_question_count=2)


def test_result_row_split_follows_run_kind() -> None:
    with pytest.raises(ValidationError, match="evaluation"):
        _result(run_kind="final", split="development")
    with pytest.raises(ValidationError, match="development"):
        _result(run_kind="pilot", split="evaluation")


def test_ratings_relevance_only_in_final_rows() -> None:
    with pytest.raises(ValidationError, match="rating"):
        _result(relevance_source="ratings")
    assert _result(run_kind="final", relevance_source="ratings").relevance_source == "ratings"


def test_results_rows_are_unique_per_combination() -> None:
    buf = io.StringIO()
    ev.write_results_csv([_result(), _result()], buf)
    with pytest.raises(ValueError, match="twice"):
        ev.read_results_csv(io.StringIO(buf.getvalue()))


def test_results_duplicate_key_includes_tier2_and_relevance_source() -> None:
    rows = [
        _result(run_kind="final"),
        _result(run_kind="final", tier2_included=False),
        _result(run_kind="final", relevance_source="ratings"),
    ]
    buf = io.StringIO()
    ev.write_results_csv(rows, buf)
    assert ev.read_results_csv(io.StringIO(buf.getvalue())) == rows


# Pilot versus final ---------------------------------------------------------

DEV = _question_set(split="development")
EVAL = _question_set(split="evaluation")


def test_report_kind_pilot_cannot_be_presented_as_final() -> None:
    assert ev.report_kind([_result()], claim="pilot", question_sets=[DEV]) == "pilot"
    assert ev.report_title("pilot").startswith("PILOT")
    assert "development questions" in ev.report_title("pilot")
    with pytest.raises(ValueError, match="pilot"):
        ev.report_kind([_result()], claim="final", question_sets=[DEV])
    with pytest.raises(ValueError, match="mix"):
        ev.report_kind(
            [_result(), _result(run_kind="final", mode="flat_vector")],
            claim="pilot",
            question_sets=[DEV, EVAL],
        )
    with pytest.raises(ValueError, match="empty"):
        ev.report_kind([], claim="pilot", question_sets=[DEV])


def test_report_kind_claim_is_required() -> None:
    with pytest.raises(TypeError):
        ev.report_kind([_result()], question_sets=[DEV])  # type: ignore[call-arg]


def test_final_report_needs_ratings_and_pilot_refuses_them() -> None:
    final = [_result(run_kind="final")]
    with pytest.raises(ValueError, match="rating"):
        ev.report_kind(final, claim="final", question_sets=[EVAL], ratings=[])
    assert (
        ev.report_kind(final, claim="final", question_sets=[EVAL], ratings=[_rating()]) == "final"
    )
    with pytest.raises(ValueError, match="pilot"):
        ev.report_kind([_result()], claim="pilot", question_sets=[DEV], ratings=[_rating()])


def test_final_report_ratings_must_be_of_its_questions() -> None:
    final = [_result(run_kind="final")]
    with pytest.raises(ValueError, match="q-777"):
        ev.report_kind(
            final, claim="final", question_sets=[EVAL], ratings=[_rating(question_id="q-777")]
        )


def test_report_rows_checked_against_question_set() -> None:
    with pytest.raises(ValueError, match="split"):
        ev.report_kind(
            [_result(question_set_sha256=EVAL.content_sha256)],
            claim="pilot",
            question_sets=[EVAL],
        )
    with pytest.raises(ValueError, match="question set"):
        ev.report_kind([_result()], claim="pilot", question_sets=[EVAL])
    with pytest.raises(ValueError, match="question_count"):
        ev.report_kind(
            [_result(question_count=2, scored_question_count=1)],
            claim="pilot",
            question_sets=[DEV],
        )
    with pytest.raises(ValueError, match="cohort"):
        ev.report_kind([_result(cohort_size=49)], claim="pilot", question_sets=[DEV])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("commit", "f" * 40),
        ("protocol_version", "1.0.1"),
        ("protocol_sha256", "e" * 64),
        ("cohort_size", 49),
        ("tier2_included", False),
        ("question_set_sha256", EVAL.content_sha256),
        ("ground_truth_sha256", "d" * 64),
        ("rules_version", "0.2"),
        ("index_as_of", AS_OF + timedelta(days=1)),
    ],
)
def test_report_rows_must_agree(field: str, value: object) -> None:
    rows = [_result(), _result(mode="flat_vector", **{field: value})]
    with pytest.raises(ValueError, match=field):
        ev.report_kind(rows, claim="pilot", question_sets=[DEV, EVAL])


def test_blinding_key_maps_one_label_to_one_arm() -> None:
    entry = ev.BlindingEntry(question_id="q", blinded_label="A", arm="tiered", ablation="none")
    key = ev.BlindingKey(entries=(entry,))
    assert ev.BlindingKey.model_validate_json(key.model_dump_json()) == key
    other = ev.BlindingEntry(question_id="q", blinded_label="A", arm="flat_aql", ablation="none")
    with pytest.raises(ValidationError, match="one arm"):
        ev.BlindingKey(entries=(entry, other))


def test_models_are_pydantic_and_strict() -> None:
    for model in (ev.QuestionSet, ev.RunFile, ev.RatingRow, ev.ResultRow, ev.GroundTruth):
        assert issubclass(model, BaseModel)
        assert model.model_config.get("extra") == "forbid"
        assert model.model_config.get("frozen") is True


def test_eval_contract_is_reachable_from_the_package() -> None:
    from ehr_strata import contracts

    assert contracts.eval is ev
