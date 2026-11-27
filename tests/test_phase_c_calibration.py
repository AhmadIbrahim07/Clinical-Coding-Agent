"""C5: confidence feature combination, isotonic/logistic calibration, ECE."""
import json
import random

import pytest

from src.coding import calibration as C
from src.config import settings


def _synthetic(n=3000, seed=7):
    rnd = random.Random(seed)
    xs, ys = [], []
    for _ in range(n):
        s = rnd.random()
        xs.append(s)
        ys.append(1 if rnd.random() < 0.5 * s + 0.1 else 0)  # raw score is over-confident
    return xs, ys


def test_ece_perfect_and_bad():
    assert C.ece([1.0, 0.0], [1, 0]) == 0
    assert C.ece([0.9] * 10, [0] * 10) == pytest.approx(0.9)


@pytest.mark.parametrize("method", ["isotonic", "logistic"])
def test_calibrators_reduce_ece(method):
    xs, ys = _synthetic()
    cal = C.fit(xs, ys, method=method)
    before, after = C.ece(xs, ys), C.ece([cal.predict(x) for x in xs], ys)
    assert after < before and after <= 0.05
    preds = [cal.predict(x / 100) for x in range(101)]
    assert all(b >= a - 1e-9 for a, b in zip(preds, preds[1:]))  # monotone


def test_round_trip(tmp_path):
    xs, ys = _synthetic(500)
    cal = C.fit(xs, ys, "isotonic")
    p = tmp_path / "cal.json"
    C.save(cal, p, {"n": 500})
    loaded = C.load(p)
    assert all(abs(loaded.predict(x) - cal.predict(x)) < 1e-9 for x in (0.1, 0.5, 0.9))


def test_feature_combination():
    assert C.combine({"retrieval": 0.9}) == pytest.approx(0.9)
    assert C.combine({"retrieval": 0.9, "self_consistency": 0.4}) < 0.9
    assert C.combine({"retrieval": 0.9, "ocr_mean_confidence": 0.6}) < 0.9


def test_pipeline_uncalibrated_by_default():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    r = ClinicalPipelineOrchestrator().process_document("Allergies: NKDA\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5mg OD")
    assert r.versions["calibration"] == "uncalibrated"
    assert all(not c.confidence_calibrated for d in r.diagnoses for c in d.codes)


def test_pipeline_applies_fitted_calibrator(tmp_path, monkeypatch):
    xs, ys = _synthetic(800)
    p = tmp_path / "calibration.json"
    C.save(C.fit(xs, ys, "isotonic"), p, {"n": 800, "ece_after": 0.01})
    monkeypatch.setattr(settings, "CALIBRATION_PATH", p)
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    r = ClinicalPipelineOrchestrator().process_document("Allergies: NKDA\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5mg OD")
    c = r.diagnoses[0].codes[0]
    assert c.confidence_calibrated and "retrieval" in c.confidence_features
    assert r.versions["calibration"].startswith("isotonic")


def test_cli_fit(tmp_path):
    xs, ys = _synthetic(400)
    gold = tmp_path / "gold.jsonl"
    gold.write_text("\n".join(json.dumps({"features": {"retrieval": x}, "correct": y}) for x, y in zip(xs, ys)))
    out = tmp_path / "cal.json"
    report = C.main(["fit", str(gold), "--method", "isotonic", "--out", str(out)])
    assert out.exists() and report["ece_after"] < report["ece_before"]
