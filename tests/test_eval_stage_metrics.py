"""
Per-stage evaluation metrics: errors are traced to the stage that made them.

For each present gold code: ner_miss -> assertion_wrong -> retrieval_miss (not in the raw top-10)
-> cutoff_drop (retrieved but removed by the score cut-off) -> ranking_miss (offered but not
ranked first) -> correct. The buckets always sum to the number of present gold codes.
"""
import json
from pathlib import Path

import pytest

from src.evaluation import metrics
from src.evaluation.schema import GoldRecord, load_records

FIXTURE = Path(__file__).resolve().parents[1] / "data" / "eval" / "synthetic_fixture.jsonl"
TEXT = "Dx:\nHTN\nsugar problem\npnuemonia\nMultiple sclerosis\nDenies chest pain\nGout"


def _gold(**kw):
    base = {"record_id": "s1", "patient_key": "p", "doctor_key": "d", "provenance": "synthetic_generated",
            "text": TEXT, "tags": ["mixed"],
            "diagnoses": [{"text": "HTN", "code": "I10", "tag": "abbreviation"},
                          {"text": "sugar problem", "code": "E11.9", "tag": "paraphrase"},
                          {"text": "pnuemonia", "code": "J18.9", "tag": "misspelling"},
                          {"text": "Multiple sclerosis", "code": "G35.D", "tag": "rare"},
                          {"text": "Denies chest pain", "code": None, "assertion": "absent", "tag": "not_active"},
                          {"text": "Gout", "code": "M10.9", "tag": "rare"}]}
    base.update(kw)
    return GoldRecord.model_validate(base)


def _span(x):
    return TEXT.index(x), TEXT.index(x) + len(x)


def _dx(text, code, raw, final, assertion="present", conf=0.9):
    return {"span": _span(text), "text": text, "assertion": assertion, "code": code, "confidence": conf,
            "candidates_raw": raw, "candidates_final": final}


def _pred(diags, alerts=(), suggestions=()):
    return {"diagnoses": diags, "medications": [], "alerts": list(alerts), "suggestions": list(suggestions)}


def test_error_attribution_buckets():
    g = _gold()
    p = _pred([
        _dx("HTN", "I10", ["I10", "I11.9"], ["I10"]),                                  # correct
        _dx("sugar problem", None, ["R73.9"], []),                                       # retrieval miss
        _dx("pnuemonia", "J18.9", ["J18.9"], ["J18.9"], assertion="possible"),          # assertion wrong
        _dx("Multiple sclerosis", "G35.A", ["G35.A", "G35.D"], ["G35.A", "G35.D"]),     # ranking miss
        _dx("Denies chest pain", None, ["R07.9"], [], assertion="absent"),
    ])                                                                                   # Gout: NER miss
    m = metrics.evaluate([(g, p)])
    att = m["icd_error_attribution"]
    assert att["n"] == 5
    assert att["buckets"] == {"correct": 1, "ner_miss": 1, "assertion_wrong": 1, "retrieval_miss": 1,
                              "cutoff_drop": 0, "ranking_miss": 1, "abstained": 0, "wrong_code_unattributed": 0}
    # recall@10 over present gold codes whose mention NER found: HTN, sugar, pnuemonia, MS -> 3/4
    assert m["candidate_recall_at_10"]["value"] == pytest.approx(0.75)
    assert m["candidate_recall_at_10"]["n"] == 4
    # final candidates (after cut-off): pnuemonia's final list has J18.9 too -> 3/4
    assert m["candidate_recall_final"]["value"] == pytest.approx(0.75)


def test_cutoff_drop_is_separate_from_retrieval_miss():
    g = _gold(diagnoses=[{"text": "sugar problem", "code": "E11.9", "tag": "paraphrase"}])
    p = _pred([_dx("sugar problem", None, ["R73.9", "E11.9"], [])])
    att = metrics.evaluate([(g, p)])["icd_error_attribution"]["buckets"]
    assert att["cutoff_drop"] == 1 and att["retrieval_miss"] == 0


def test_attribution_without_candidate_information_still_sums():
    g = _gold(diagnoses=[{"text": "HTN", "code": "I10"}, {"text": "Gout", "code": "M10.9"}])
    p = _pred([{"span": _span("HTN"), "assertion": "present", "code": "I11.9", "confidence": 0.5},
               {"span": _span("Gout"), "assertion": "present", "code": None, "confidence": None}])
    m = metrics.evaluate([(g, p)])
    b = m["icd_error_attribution"]["buckets"]
    assert b["wrong_code_unattributed"] == 1 and b["abstained"] == 1 and sum(b.values()) == 2
    assert m["candidate_recall_at_10"]["n"] == 0 and m["candidate_recall_at_10"]["value"] is None


def test_assertion_accuracy_by_class_and_by_tag():
    g = _gold()
    p = _pred([
        _dx("HTN", "I10", ["I10"], ["I10"]),
        _dx("pnuemonia", "J18.9", ["J18.9"], ["J18.9"]),
        _dx("Denies chest pain", None, [], [], assertion="present"),                    # negation missed
    ])
    m = metrics.evaluate([(g, p)])
    by = m["assertion_accuracy_by_class"]
    assert by["present"]["value"] == pytest.approx(1.0) and by["absent"]["value"] == pytest.approx(0.0)
    tags = m["by_tag"]
    assert tags["abbreviation"]["icd_top1_full"]["value"] == pytest.approx(1.0)
    assert tags["paraphrase"]["icd_top1_full"]["value"] == pytest.approx(0.0)      # NER miss counts as a miss
    assert tags["not_active"]["assertion_accuracy"]["value"] == pytest.approx(0.0)
    assert tags["misspelling"]["candidate_recall_at_10"]["value"] == pytest.approx(1.0)


def test_drug_inferred_suggestions_recall_unexpected_and_leak():
    g = _gold(diagnoses=[], expected_suggestions=["E11.9"])
    ok = _pred([], suggestions=[{"code": "E11.9", "status": "suggested_not_documented"}])
    m = metrics.evaluate([(g, ok)])
    assert m["inferred_suggestion_recall"]["value"] == pytest.approx(1.0)
    assert m["inferred_unexpected_suggestions"] == 0 and m["inferred_leak_count"] == 0
    leaked = _pred([], suggestions=[{"code": "E11.9", "status": "confirmed"},
                                    {"code": "E03.9", "status": "suggested_not_documented"}])
    m = metrics.evaluate([(g, leaked)])
    assert m["inferred_leak_count"] == 1 and m["inferred_unexpected_suggestions"] == 1


def test_history_zcode_recall_counts_secondary_codes_on_non_active_mentions_only():
    text = "Dx:\nh/o peptic ulcer\nHistory of pulmonary embolism\nPast history of tuberculosis"
    g = GoldRecord.model_validate({
        "record_id": "h1", "patient_key": "p", "doctor_key": "d", "provenance": "synthetic_generated", "text": text,
        "diagnoses": [{"text": "h/o peptic ulcer", "code": "Z87.11", "assertion": "historical"},
                      {"text": "History of pulmonary embolism", "code": "Z86.711", "assertion": "historical"},
                      {"text": "Past history of tuberculosis", "code": "Z86.11", "assertion": "historical"}]})
    sp = lambda x: (text.index(x), text.index(x) + len(x))
    p = _pred([
        {"span": sp("h/o peptic ulcer"), "assertion": "historical", "code": None, "confidence": None,
         "candidates_final": [], "additional_codes": ["Z87.11"]},                       # found (secondary)
        {"span": sp("History of pulmonary embolism"), "assertion": "historical", "code": None,
         "confidence": None, "candidates_final": [], "additional_codes": []},           # missing
        {"span": sp("Past history of tuberculosis"), "assertion": "present", "code": "Z86.11",
         "confidence": 0.9, "candidates_final": ["Z86.11"], "additional_codes": []},    # coded as active
    ])
    m = metrics.evaluate([(g, p)])
    assert m["history_zcode_recall"]["value"] == pytest.approx(1 / 3, abs=1e-4)
    assert m["history_zcode_recall"]["n"] == 3
    assert m["history_zcode_as_active"] == 1
    assert m["icd_top1_full"]["n"] == 0                  # history codes never count as active coding


def test_false_positive_alerts_are_listed_with_record_id():
    g = _gold(diagnoses=[], expected_alerts=[{"alert_type": "drug_drug_interaction", "min_severity": "major",
                                              "drugs": ["Warfarin", "Ibuprofen"]}])
    p = _pred([], alerts=[{"alert_type": "drug_drug_interaction", "severity": "major", "drugs": ["Warfarin", "Ibuprofen"]},
                          {"alert_type": "look_alike_sound_alike", "severity": "minor", "drugs": ["Warfarin"],
                           "checker": "clinical"}])
    m = metrics.evaluate([(g, p)])
    assert m["alert_precision"]["value"] == pytest.approx(0.5)
    fps = m["alert_false_positives"]
    assert len(fps) == 1 and fps[0]["record_id"] == "s1" and fps[0]["alert_type"] == "look_alike_sound_alike"
    assert m["by_tag"]["mixed"]["alert_precision"]["value"] == pytest.approx(0.5)


def test_new_schema_fields_do_not_change_existing_content_hashes():
    recs = load_records(FIXTURE)
    for r in recs:
        legacy = r.model_dump(mode="json", exclude={"base_dir", "tags", "expected_suggestions"})
        for d in legacy["diagnoses"]:
            d.pop("tag", None)
        import hashlib
        want = hashlib.sha256(json.dumps(legacy, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        assert r.content_hash() == want


def test_alerts_are_tagged_with_the_checker_that_raised_them():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    from src.evaluation.harness import instrument_checkers
    orch = ClinicalPipelineOrchestrator()
    checker_of = instrument_checkers(orch)
    text = ("Date: 2026-11-02\nAllergies: Penicillin\nDiagnosis:\nAtrial fibrillation\nRx:\n"
            "Tab Warfarin 5 mg OD x 30 days\nTab Ibuprofen 400 mg TDS x 5 days\nCap Amoxicillin 500 mg TDS x 5 days")
    res = orch.process_document(text, document_id="t-checker", date_of_service="2026-11-02")
    pred = metrics.prediction_from_result(res, checker_of=checker_of)
    by = {(a["alert_type"], a["checker"]) for a in pred["alerts"]}
    assert ("drug_drug_interaction", "ddi") in by and ("drug_allergy", "allergy") in by
    assert all(a["checker"] in ("ddi", "allergy", "dose", "duplication", "clinical") for a in pred["alerts"])


def test_prediction_from_result_reports_candidates_suggestions_and_edition():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    from src.evaluation.harness import raw_search_for
    orch = ClinicalPipelineOrchestrator()
    text = "Date: 2026-11-02\nDiagnosis:\nEssential hypertension\nRx:\nTab Metformin 500 mg BD x 30 days"
    res = orch.process_document(text, document_id="t-stage", date_of_service="2026-11-02")
    pred = metrics.prediction_from_result(res, raw_search=raw_search_for(orch, "2026-11-02"))
    d = pred["diagnoses"][0]
    assert d["candidates_final"] and d["candidates_final"][0] == d["code"]
    assert d["candidates_raw"] and len(d["candidates_raw"]) <= 10
    assert pred["suggestions"] and pred["suggestions"][0]["status"] == "suggested_not_documented"
    assert pred["icd_edition"] == res.versions["icd"]
