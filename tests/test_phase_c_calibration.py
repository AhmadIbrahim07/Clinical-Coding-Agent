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


def test_isotonic_pools_tied_scores():
    # RB-45: raw scores sit on a few discrete levels; rows with the same score must get ONE fitted value
    # (their pooled accuracy), not be split across blocks by label order
    xs = [0.99] * 10 + [0.83] * 10
    ys = [1] * 9 + [0] + [1] * 5 + [0] * 5
    cal = C.fit(xs, ys, "isotonic")
    assert cal.predict(0.99) == pytest.approx(0.9)
    assert cal.predict(0.83) == pytest.approx(0.5)
    assert len(cal.xs) == len(set(cal.xs)) == 2
    assert C.ece([cal.predict(x) for x in xs], ys) == pytest.approx(0.0, abs=1e-9)   # in-sample


def test_isotonic_is_constant_inside_a_block():
    # a pooled block spanning several scores predicts its pooled accuracy at every score inside it
    xs = [0.75] * 10 + [0.88] * 10 + [0.91] * 10 + [0.98] * 10
    ys = [0] * 10 + [1] * 10 + [0] * 10 + [1] * 10
    cal = C.fit(xs, ys, "isotonic")
    assert cal.predict(0.75) == 0.0
    for x in (0.88, 0.90, 0.91):                                 # 0.88 (all right) pooled with 0.91 (all wrong)
        assert cal.predict(x) == pytest.approx(0.5)
    assert cal.predict(0.98) == 1.0
    assert 0.5 < cal.predict(0.95) < 1.0                         # linear only between blocks
    assert C.ece([cal.predict(x) for x in xs], ys) == pytest.approx(0.0, abs=1e-9)


def test_isotonic_merges_equal_blocks():
    cal = C.fit([0.1, 0.2, 0.3, 0.4], [1, 1, 1, 1], "isotonic")
    assert cal.xs == [0.1, 0.4] and cal.ys == [1.0, 1.0] and cal.predict(0.05) == 1.0 and cal.predict(0.9) == 1.0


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


def test_no_calibrator_by_default(monkeypatch):
    # RB-45: the dev-fitted calibrator did not transfer to synthetic_v1; every run stays raw until a
    # calibrator fitted on real labelled data is configured explicitly
    from src.config import Settings
    monkeypatch.delenv("CLINICAL_AGENT_CALIBRATION_PATH", raising=False)
    assert Settings(_env_file=None).CALIBRATION_PATH is None
    monkeypatch.setattr(settings, "CALIBRATION_PATH", None)
    assert C.active_calibrator() is None and C.calibration_label() == "uncalibrated"


def test_pipeline_uncalibrated_by_default(monkeypatch):
    monkeypatch.setattr(settings, "CALIBRATION_PATH", None)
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


FLAGS = ("LLM_QUERY_REWRITE", "LLM_CODE_SELECTOR", "ICD_EMBEDDINGS_ENABLED", "ICD_RERANKER_ENABLED")
NOTE = "Allergies: NKDA\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5mg OD"


def _scoped_calibrator(tmp_path, monkeypatch, backend, edition):
    """A calibrator that maps every raw score to 0.5, scoped to (backend, edition, flags off)."""
    p = tmp_path / "calibration.json"
    C.save(C.IsotonicCalibrator([0.0, 1.0], [0.5, 0.5]), p, {"n": 10, "ece_after": 0.01},
           applies_to=C.applies_to(backend, edition))
    monkeypatch.setattr(settings, "CALIBRATION_PATH", p)
    for f in FLAGS:
        monkeypatch.setattr(settings, f, False)
    return p


def _run_note():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    orch = ClinicalPipelineOrchestrator()
    return orch, orch.process_document(NOTE)


def test_applies_to_records_scope_and_flags(tmp_path, monkeypatch):
    p = _scoped_calibrator(tmp_path, monkeypatch, "store", "ICD-10-CM FY2027")
    d = json.loads(p.read_text())
    assert d["applies_to"] == {"backend": "store", "icd_edition": "ICD-10-CM FY2027",
                               "config": {f: False for f in FLAGS}}


def test_calibrator_applied_only_on_matching_backend_and_edition(tmp_path, monkeypatch):
    orch, _ = _run_note()
    backend, edition = orch.icd_service.backend, orch.icd_service.select(None, None).label
    _scoped_calibrator(tmp_path, monkeypatch, backend, edition)
    _, r = _run_note()
    c = r.diagnoses[0].codes[0]
    assert c.confidence_calibrated and c.confidence == 0.5
    assert r.versions["calibration"].startswith("isotonic")

    _scoped_calibrator(tmp_path, monkeypatch, backend, "ICD-10-CM FY1999")   # another edition
    _, r = _run_note()
    c = r.diagnoses[0].codes[0]
    assert not c.confidence_calibrated and c.confidence != 0.5
    assert r.versions["calibration"] == "uncalibrated"

    _scoped_calibrator(tmp_path, monkeypatch, "other-backend", edition)      # e.g. stub vs store
    _, r = _run_note()
    assert not r.diagnoses[0].codes[0].confidence_calibrated
    assert r.versions["calibration"] == "uncalibrated"


@pytest.mark.parametrize("flag", FLAGS)
def test_calibrator_not_applied_on_config_mismatch(tmp_path, monkeypatch, flag):
    orch, _ = _run_note()
    _scoped_calibrator(tmp_path, monkeypatch, orch.icd_service.backend, orch.icd_service.select(None, None).label)
    monkeypatch.setattr(settings, flag, True)
    assert C.scope_status(C.active_calibrator(), orch.icd_service.select(None, None).label,
                          orch.icd_service.backend) == "config_mismatch"
    cands = [type("Cand", (), {"confidence": 0.9, "confidence_features": {}, "match_type": "exact_index",
                               "confidence_calibrated": None})()]
    C.apply(cands, icd_edition=orch.icd_service.select(None, None).label, backend=orch.icd_service.backend)
    assert cands[0].confidence == 0.9 and cands[0].confidence_calibrated is False
    assert C.calibration_label(orch.icd_service.select(None, None).label,
                               orch.icd_service.backend) == "uncalibrated (config mismatch)"


def test_pipeline_reports_config_mismatch(tmp_path, monkeypatch):
    orch, _ = _run_note()
    _scoped_calibrator(tmp_path, monkeypatch, orch.icd_service.backend, orch.icd_service.select(None, None).label)
    monkeypatch.setattr(settings, "LLM_QUERY_REWRITE", True)   # no provider/tenant: the LLM gate stays closed
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    r = ClinicalPipelineOrchestrator().process_document(NOTE)
    assert r.versions["calibration"] == "uncalibrated (config mismatch)"
    assert all(not c.confidence_calibrated for d in r.diagnoses for c in d.codes)


def test_cli_fit(tmp_path):
    xs, ys = _synthetic(400)
    gold = tmp_path / "gold.jsonl"
    gold.write_text("\n".join(json.dumps({"features": {"retrieval": x}, "correct": y}) for x, y in zip(xs, ys)))
    out = tmp_path / "cal.json"
    report = C.main(["fit", str(gold), "--method", "isotonic", "--out", str(out)])
    assert out.exists() and report["ece_after"] < report["ece_before"]
