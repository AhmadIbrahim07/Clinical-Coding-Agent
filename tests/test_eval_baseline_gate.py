"""
Baseline + CI regression gate (scripts/eval_baseline.py, src/evaluation/baseline.py).

The gate fails when icd_top1_full or severe_alert_recall fall more than 2 points below the
committed baseline, when the dataset changed (stale baseline) or when the backend differs (a stub
run is never compared with a store baseline). Latency is reported but never gated.
"""
import json
from pathlib import Path

import pytest

from src.evaluation import baseline

ROOT = Path(__file__).resolve().parents[1]


def _rep(top1=0.70, sev=0.95, sha="abc", backend="stub", latency=1.0):
    return {"backend": backend, "dataset": {"sha256": sha, "n_records": 300},
            "headline": {"icd_top1_full": top1, "severe_alert_recall": sev, "icd_top1_3char": 0.8,
                         "candidate_recall_at_10": 0.8, "alert_precision": 0.5, "ece": 0.1,
                         "latency_p95_seconds": latency}}


def test_within_tolerance_passes():
    assert baseline.compare(_rep(top1=0.685, sev=0.94), _rep()) == []
    assert baseline.compare(_rep(top1=0.75, latency=99.0), _rep()) == []       # better / slower: not gated


def test_drop_of_more_than_two_points_fails():
    fails = baseline.compare(_rep(top1=0.675), _rep())
    assert len(fails) == 1 and "icd_top1_full" in fails[0]
    fails = baseline.compare(_rep(sev=0.90), _rep())
    assert len(fails) == 1 and "severe_alert_recall" in fails[0]


def test_missing_value_fails():
    assert baseline.compare(_rep(top1=None), _rep())


def test_stale_dataset_or_other_backend_fails():
    assert any("dataset" in f for f in baseline.compare(_rep(sha="other"), _rep()))
    assert any("backend" in f for f in baseline.compare(_rep(backend="store"), _rep()))


def test_dataset_hash_ignores_line_endings(tmp_path):
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_bytes(b'{"x": 1}\n{"y": 2}\n')
    b.write_bytes(b'{"x": 1}\r\n{"y": 2}\r\n')
    assert baseline.dataset_sha256(a) == baseline.dataset_sha256(b)


def test_headline_from_harness_report():
    rep = {"metrics": {"icd_top1_full": {"value": 0.7}, "icd_top1_3char": {"value": 0.8},
                       "candidate_recall_at_10": {"value": 0.9}, "severe_alert_recall": {"value": 1.0},
                       "alert_precision": {"value": 0.4}, "ece": {"value": 0.08},
                       "latency_p95_seconds": {"value": 2.5}, "history_zcode_recall": {"value": 0.25}}}
    h = baseline.headline(rep)
    assert h == {"icd_top1_3char": 0.8, "icd_top1_full": 0.7, "candidate_recall_at_10": 0.9,
                 "severe_alert_recall": 1.0, "alert_precision": 0.4, "ece": 0.08, "latency_p95_seconds": 2.5,
                 "history_zcode_recall": 0.25, "latency_p95_excluding_llm_wait_seconds": None}
    assert "history_zcode_recall" not in baseline.GATED                    # reported, not gated (yet)


def test_wrong_edition_is_refused():
    with pytest.raises(baseline.EditionMismatch):
        baseline.check_editions({"ICD-10-CM FY2027": 299, "ICD-10-CM FY2026-APR": 1}, "FY2027")
    baseline.check_editions({"ICD-10-CM FY2027": 300}, "FY2027")


def test_committed_stub_baseline_is_well_formed():
    p = ROOT / "reports" / "baseline_stub.json"
    assert p.exists(), "run: python scripts/eval_baseline.py --backend stub --out reports/baseline_stub.json"
    b = json.loads(p.read_text(encoding="utf-8"))
    assert b["backend"] == "stub" and b["dataset"]["sha256"] == baseline.dataset_sha256(ROOT / b["dataset"]["path"])
    for k in baseline.GATED:
        assert b["headline"][k] is not None


def test_committed_store_baseline_is_fy2027():
    p = ROOT / "reports" / "baseline.json"
    assert p.exists(), "run: python scripts/eval_baseline.py --out reports/baseline.json"
    b = json.loads(p.read_text(encoding="utf-8"))
    assert b["backend"] == "store" and b["edition"] == "FY2027"
    assert set(b["editions_selected"]) == {"ICD-10-CM FY2027"}
