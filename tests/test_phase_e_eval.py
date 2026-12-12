"""
Phase E2: gold-set tooling and evaluation harness.

The statistics are checked against hand-computed values; the harness is exercised on the
synthetic fixture set (which is NOT a gold set; its metrics are not evidence of performance).
"""
import json
from pathlib import Path

import pytest

from src.evaluation import agreement, metrics, splits
from src.evaluation.schema import GoldRecord, load_records

FIXTURE = Path(__file__).resolve().parents[1] / "data" / "eval" / "synthetic_fixture.jsonl"


def rec(rid, patient, doctor, **kw):
    base = {"record_id": rid, "patient_key": patient, "doctor_key": doctor, "text": "Diagnosis: Hypertension",
            "provenance": "synthetic_fixture"}
    base.update(kw)
    return GoldRecord.model_validate(base)


# ------------------------------------------------------------------ schema
def test_spans_resolved_from_text_and_must_be_unique():
    r = GoldRecord.model_validate({"record_id": "r1", "patient_key": "p", "doctor_key": "d", "provenance": "synthetic_fixture",
                                   "text": "Diagnosis: Essential hypertension\nRx: Tab Amlodipine 5mg OD",
                                   "diagnoses": [{"text": "Essential hypertension", "code": "I10", "assertion": "present"}],
                                   "medications": [{"text": "Tab Amlodipine 5mg OD", "generic_name": "Amlodipine",
                                                    "dose_value": 5, "dose_unit": "mg", "doses_per_day": 1, "route": "oral"}]})
    d = r.diagnoses[0]
    assert r.text[d.start:d.end] == "Essential hypertension"
    with pytest.raises(ValueError):
        GoldRecord.model_validate({"record_id": "r2", "patient_key": "p", "doctor_key": "d", "provenance": "synthetic_fixture",
                                   "text": "HTN. HTN.", "diagnoses": [{"text": "HTN", "code": "I10"}]})


# ------------------------------------------------------------------ agreement
def test_cohen_kappa_hand_computed():
    assert agreement.cohen_kappa([1, 1, 0, 0], [1, 0, 0, 0]) == pytest.approx(0.5)
    assert agreement.cohen_kappa(list("aabbcc"), list("aabbcc")) == pytest.approx(1.0)
    # po = 0.6, pe = 0.5*0.5 + 0.5*0.5 = 0.5 -> 0.2
    assert agreement.cohen_kappa([1, 1, 1, 0, 0, 0, 1, 0, 1, 0], [1, 1, 0, 0, 1, 0, 0, 0, 1, 1]) == pytest.approx(0.2)


def test_double_annotation_agreement_report():
    text = "Diagnosis: Essential hypertension, Type 2 diabetes mellitus\nNo pneumonia"
    a = {"diagnoses": [{"text": "Essential hypertension", "code": "I10", "assertion": "present"},
                       {"text": "Type 2 diabetes mellitus", "code": "E11.9", "assertion": "present"},
                       {"text": "pneumonia", "code": "J18.9", "assertion": "absent"}]}
    b = {"diagnoses": [{"text": "Essential hypertension", "code": "I10", "assertion": "present"},
                       {"text": "Type 2 diabetes mellitus", "code": "E11.65", "assertion": "present"},
                       {"text": "pneumonia", "code": "J18.9", "assertion": "absent"}]}
    rep = agreement.agreement_report([(text, a, b)])
    assert rep["diagnosis_span_f1"] == pytest.approx(1.0)
    assert rep["code_3char"]["kappa"] == pytest.approx(1.0)
    assert rep["code_full"]["observed_agreement"] == pytest.approx(2 / 3, abs=1e-4)
    assert rep["meets_kappa_target"] is False      # full-code kappa < 0.8


# ------------------------------------------------------------------ splits / lock
def test_grouped_split_has_no_patient_or_doctor_leakage():
    recs = [rec(f"r{i}", f"p{i % 7}", f"d{i % 5}") for i in range(40)] + \
           [rec(f"x{i}", f"solo-p{i}", f"solo-d{i}") for i in range(60)]
    assign = splits.grouped_split(recs, seed="unit")
    for key in ("patient_key", "doctor_key"):
        seen = {}
        for r in recs:
            seen.setdefault(getattr(r, key), set()).add(assign[r.record_id])
        assert all(len(v) == 1 for v in seen.values()), key
    assert assign == splits.grouped_split(recs, seed="unit")         # deterministic
    assert set(assign.values()) == {"train", "dev", "test"}


def test_locked_test_set_detects_changes(tmp_path):
    recs = [rec(f"x{i}", f"p{i}", f"d{i}") for i in range(30)]
    assign = splits.grouped_split(recs, seed="lock")
    lock = tmp_path / "test_lock.json"
    splits.lock_test_set(recs, assign, lock)
    splits.verify_test_lock(recs, assign, lock)                       # unchanged: ok
    test_ids = [r.record_id for r in recs if assign[r.record_id] == "test"]
    changed = [r.model_copy(update={"text": r.text + " edited"}) if r.record_id == test_ids[0] else r for r in recs]
    with pytest.raises(splits.TestSetLockError):
        splits.verify_test_lock(changed, assign, lock)
    with pytest.raises(splits.TestSetLockError):
        splits.lock_test_set(recs, assign, lock)                      # no silent re-lock


# ------------------------------------------------------------------ metrics
def test_wilson_interval_and_ece():
    lo, hi = metrics.wilson(95, 100)
    assert lo == pytest.approx(0.888, abs=0.002) and hi == pytest.approx(0.978, abs=0.002)
    assert metrics.ece([0.9] * 10, [1] * 9 + [0]) == pytest.approx(0.0)
    assert metrics.ece([1.0] * 4, [0, 0, 0, 0]) == pytest.approx(1.0)


def test_cer():
    assert metrics.cer("Metformin 500mg", "Metformin 500mg") == 0
    assert metrics.cer("Metformin 500mg", "Metfornin 500mg") == pytest.approx(1 / 15)


def _pred(diags=(), meds=(), alerts=()):
    return {"diagnoses": list(diags), "medications": list(meds), "alerts": list(alerts)}


def test_icd_ner_attribute_and_alert_metrics_hand_computed():
    g = GoldRecord.model_validate({
        "record_id": "m1", "patient_key": "p", "doctor_key": "d", "provenance": "synthetic_fixture",
        "text": "Dx: Essential hypertension; Type 2 diabetes mellitus\nRx: Tab Warfarin 5mg OD\nTab Ibuprofen 400mg TDS",
        "diagnoses": [{"text": "Essential hypertension", "code": "I10"}, {"text": "Type 2 diabetes mellitus", "code": "E11.9"}],
        "medications": [{"text": "Tab Warfarin 5mg OD", "generic_name": "Warfarin", "dose_value": 5, "dose_unit": "mg",
                         "doses_per_day": 1, "route": "oral"},
                        {"text": "Tab Ibuprofen 400mg TDS", "generic_name": "Ibuprofen", "dose_value": 400, "dose_unit": "mg",
                         "doses_per_day": 3, "route": "oral"}],
        "expected_alerts": [{"alert_type": "drug_drug_interaction", "min_severity": "major", "drugs": ["Warfarin", "Ibuprofen"]}]})
    t = g.text
    s = lambda x: (t.index(x), t.index(x) + len(x))
    pred = _pred(
        diags=[{"span": s("Essential hypertension"), "code": "I10", "confidence": 0.9, "assertion": "present"},
               {"span": s("Type 2 diabetes mellitus"), "code": "E11.65", "confidence": 0.6, "assertion": "present"},
               {"span": s("Rx"), "code": "Z00.00", "confidence": 0.2, "assertion": "present"}],          # false positive
        meds=[{"span": s("Tab Warfarin 5mg OD"), "generic_name": "Warfarin", "dose_value": 5, "dose_unit": "mg",
               "doses_per_day": 1, "route": "oral", "duration_days": None, "is_prn": False}],          # ibuprofen missed
        alerts=[{"alert_type": "drug_drug_interaction", "severity": "major", "drugs": ["Warfarin", "Ibuprofen"]},
                {"alert_type": "geriatric_risk_beers", "severity": "moderate", "drugs": ["Ibuprofen"]}])
    m = metrics.evaluate([(g, pred)])
    assert m["icd_top1_full"]["value"] == pytest.approx(0.5)
    assert m["icd_top1_3char"]["value"] == pytest.approx(1.0)
    assert m["ner_f1_diagnoses"]["value"] == pytest.approx(0.8)       # P 2/3, R 1
    assert m["ner_f1_drugs"]["value"] == pytest.approx(2 / 3, abs=1e-4)         # P 1, R 1/2
    # attributes: gold non-null = 8 (4 per med); TP = 4 (warfarin), FN = 4 (ibuprofen) -> F1 = 2*1*0.5/1.5
    assert m["medication_attribute_f1"]["value"] == pytest.approx(2 / 3, abs=1e-4)
    assert m["severe_alert_recall"]["value"] == pytest.approx(1.0)
    assert m["alert_precision"]["value"] == pytest.approx(0.5)


def test_fairness_gap_flags_large_differences_only_with_enough_records():
    def r(i, sex, ok):
        g = GoldRecord.model_validate({"record_id": f"f{sex}{i}", "patient_key": f"p{sex}{i}", "doctor_key": "d",
                                       "provenance": "synthetic_fixture", "strata": {"sex": sex},
                                       "text": "Dx: Essential hypertension", "diagnoses": [{"text": "Essential hypertension", "code": "I10"}]})
        sp = (g.text.index("Essential"), len(g.text))
        return g, _pred(diags=[{"span": sp, "code": "I10" if ok else "I11.9", "confidence": 0.9, "assertion": "present"}])
    pairs = [r(i, "F", True) for i in range(30)] + [r(i, "M", i % 10 != 0) for i in range(30)]   # F 100%, M 90%
    rep = metrics.stratified(pairs, min_n=30)
    gap = rep["fairness"]["sex"]["icd_top1_full"]
    assert gap["gap_points"] == pytest.approx(10.0) and gap["exceeds_target"] is True
    small = metrics.stratified(pairs[:10] + pairs[30:40], min_n=30)
    assert small["fairness"]["sex"]["icd_top1_full"]["exceeds_target"] is None   # insufficient n


# ------------------------------------------------------------------ harness (synthetic fixture)
def test_harness_on_synthetic_fixture(tmp_path):
    from src.evaluation import harness
    recs = load_records(FIXTURE)
    assert len(recs) >= 10 and all(r.provenance == "synthetic_fixture" for r in recs)
    rep = harness.run(recs, split="all")
    assert rep["is_gold_set"] is False and "NOT a gold set" in rep["warning"]
    for k in ("icd_top1_full", "icd_top1_3char", "severe_alert_recall", "alert_precision", "ner_f1_drugs",
              "ner_f1_diagnoses", "medication_attribute_f1", "ece", "latency_p95_seconds"):
        assert k in rep["metrics"], k
    assert set(rep["targets"]) >= {"icd_top1_full", "severe_alert_recall", "ece"}
    assert "sex" in rep["strata"] and "handwriting_quality" in rep["strata"]
    out = tmp_path / "rep.json"
    harness.write_report(rep, out)
    assert json.loads(out.read_text())["n_records"] == len(recs)
    assert (tmp_path / "rep.md").exists()


def test_harness_refuses_unlocked_test_split():
    from src.evaluation import harness
    with pytest.raises(splits.TestSetLockError):
        harness.run(load_records(FIXTURE), split="test", lock_path=Path("does-not-exist.json"))


def test_calibration_rows_exclude_test_split():
    from src.evaluation import harness
    recs = load_records(FIXTURE)
    assign = splits.grouped_split(recs, seed="calib")
    rows = harness.calibration_rows(recs, assign)
    assert rows and all(set(r) == {"features", "correct", "record_id"} for r in rows)
    assert not {r["record_id"] for r in rows} & {k for k, v in assign.items() if v == "test"}


def test_calibration_rows_all_records_cli(tmp_path):
    # RB-45: a corpus that is entirely dev (the robustness dev corpus) is used whole
    from src.evaluation import harness
    out = tmp_path / "rows.jsonl"
    harness.main(["calibration-rows", str(FIXTURE), "--all-records", "--out", str(out)])
    rows = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines() if l.strip()]
    assign = splits.grouped_split(load_records(FIXTURE), seed=harness.SPLIT_SEED)
    test_ids = {k for k, v in assign.items() if v == "test"}
    assert rows and (not test_ids or {r["record_id"] for r in rows} & test_ids)


def test_calibration_rows_all_records_refuses_heldout_and_synthetic_v1(tmp_path):
    from src.evaluation import harness
    recs = load_records(FIXTURE)
    held = recs[0].model_copy(update={"record_id": "rb-heldout-cardiology-1"})
    with pytest.raises(ValueError, match="held-out"):
        harness.check_calibration_source([held] + list(recs[1:]), FIXTURE)
    v1 = Path(__file__).resolve().parents[1] / "data" / "eval" / "synthetic_v1.jsonl"
    with pytest.raises(ValueError, match="synthetic_v1"):
        harness.check_calibration_source(recs, v1)
    copy = tmp_path / "renamed.jsonl"
    copy.write_bytes(v1.read_bytes())
    with pytest.raises(ValueError, match="synthetic_v1"):
        harness.check_calibration_source(recs, copy)
    harness.check_calibration_source(recs, FIXTURE)   # the fixture is allowed
