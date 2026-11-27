"""
Evaluation harness (E2).

    python -m src.evaluation.harness run  data/eval/gold.jsonl --split dev  --out reports/dev.json
    python -m src.evaluation.harness run  data/eval/gold.jsonl --split test --lock data/eval/test_lock.json
    python -m src.evaluation.harness lock data/eval/gold.jsonl --lock data/eval/test_lock.json
    python -m src.evaluation.harness calibration-rows data/eval/gold.jsonl --out data/build/calib_rows.jsonl
    python -m src.coding.calibration fit data/build/calib_rows.jsonl     # fit on train+dev only

Reports every section-3 / FSD-9 metric with 95% Wilson intervals, per stratum, the fairness gap
and pass/fail against targets. Records whose provenance is not "expert_gold" make the report
explicitly "not a gold set": such numbers are not evidence of clinical performance.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from src.config import settings
from src.evaluation import metrics, splits
from src.evaluation.schema import GoldRecord, load_records

SPLIT_SEED = "e2-v1"


def _orchestrator():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    return ClinicalPipelineOrchestrator()


def predict(records: Sequence[GoldRecord], orch=None):
    """Runs the pipeline. Returns (pairs, latencies by input type, cer triples)."""
    from src.ocr.processor import DocumentProcessor, sniff_file_type
    orch = orch or _orchestrator()
    proc = None
    pairs, lat, cer_pairs = [], {"text": [], "scanned": []}, []
    for r in records:
        t0 = time.perf_counter()
        if r.file:
            proc = proc or DocumentProcessor()
            data = (Path(r.base_dir or ".") / r.file).read_bytes()
            text, intake, _ = proc.extract_with_crops(data, sniff_file_type(data) or "unknown", r.file)
            result = orch.process_document(text, document_id=f"eval-{r.record_id}", date_of_service=r.date_of_service,
                                           ocr_uncertain_tokens=intake.flagged_tokens(), ocr_confidence=intake.mean_confidence,
                                           ocr_tokens=intake.tokens)
            cer_pairs.append((r.text, text, r.strata.get("handwriting_quality", "unknown")))
        else:
            result = orch.process_document(r.text, document_id=f"eval-{r.record_id}", date_of_service=r.date_of_service)
        lat[r.input_type].append(time.perf_counter() - t0)
        pairs.append((r, metrics.prediction_from_result(result)))
    return pairs, lat, cer_pairs


def select(records: Sequence[GoldRecord], split: str, lock_path: Optional[Path] = None):
    if split == "all":
        return list(records), None
    assign = splits.grouped_split(records, seed=SPLIT_SEED)
    if split == "test":
        splits.verify_test_lock(records, assign, Path(lock_path or settings.DATA_DIR / "eval" / "test_lock.json"))
    return [r for r in records if assign[r.record_id] == split], assign


def run(records: Sequence[GoldRecord], split: str = "dev", lock_path: Optional[Path] = None,
        min_n: int = 30, orch=None) -> Dict:
    chosen, _ = select(records, split, lock_path)
    pairs, lat, cer_pairs = predict(chosen, orch)
    m = metrics.evaluate(pairs, lat, cer_pairs)
    strat = metrics.stratified(pairs, min_n=min_n)
    is_gold = bool(chosen) and all(r.provenance == "expert_gold" for r in chosen)
    adjudicated = sum(r.adjudicated for r in chosen)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "split": split,
        "n_records": len(chosen),
        "is_gold_set": is_gold,
        "warning": None if is_gold else
            "NOT a gold set: records are not expert-annotated gold; these numbers are not evidence of clinical performance.",
        "adjudicated_records": adjudicated,
        "versions": {"pipeline": settings.PIPELINE_VERSION, "rules": settings.RULES_VERSION},
        "metrics": m,
        "targets": metrics.check_targets(m, strat["fairness"]),
        "strata": strat["strata"],
        "fairness": strat["fairness"],
        "min_n_per_stratum": min_n,
        "not_measured_here": {
            "BO-1 handling time": "needs time-and-motion data from the pilot",
            "BO-6 uptime": "needs production monitoring",
            "BO-7 human decision coverage": "computed from the review table: GET /v1/feedback/dashboard",
        },
    }


def calibration_rows(records: Sequence[GoldRecord], assignment: Dict[str, str], orch=None) -> List[Dict]:
    """(features, correct) rows for calibration fitting, from train + dev only (never test)."""
    use = [r for r in records if assignment.get(r.record_id) in ("train", "dev")]
    pairs, _, _ = predict(use, orch)
    rows = []
    for gold, pred in pairs:
        dpairs, _, _ = metrics._match(gold.diagnoses, pred["diagnoses"], gold.file is not None)
        for g, p in dpairs:
            if g.assertion == "present" and g.code and p.get("code"):
                rows.append({"record_id": gold.record_id, "features": p.get("features") or {},
                             "correct": int(metrics._code(p["code"]) == metrics._code(g.code))})
    return rows


def _md(rep: Dict) -> str:
    lines = [f"# Evaluation report ({rep['split']}, {rep['n_records']} records)", ""]
    if rep["warning"]:
        lines += [f"> **{rep['warning']}**", ""]
    lines += ["| Metric | Value | Target | Met |", "|---|---|---|---|"]
    for k, v in rep["targets"].items():
        met = {True: "yes", False: "NO", None: "not measured"}[v["met"]]
        lines.append(f"| {k} | {v['value'] if v['value'] is not None else '-'} | {v['target']} | {met} |")
    lines += ["", "Fairness gaps are computed only for strata with at least "
              f"{rep['min_n_per_stratum']} records; smaller groups are reported as not measured."]
    return "\n".join(lines) + "\n"


def write_report(rep: Dict, out: Path) -> None:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
    out.with_suffix(".md").write_text(_md(rep), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.evaluation.harness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("dataset")
    r.add_argument("--split", choices=["train", "dev", "test", "all"], default="dev")
    r.add_argument("--lock", default=None)
    r.add_argument("--min-n", type=int, default=30)
    r.add_argument("--out", default="reports/eval_report.json")
    lk = sub.add_parser("lock")
    lk.add_argument("dataset")
    lk.add_argument("--lock", required=True)
    c = sub.add_parser("calibration-rows")
    c.add_argument("dataset")
    c.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    recs = load_records(Path(a.dataset))
    if a.cmd == "run":
        rep = run(recs, a.split, Path(a.lock) if a.lock else None, a.min_n)
        write_report(rep, Path(a.out))
        print(_md(rep))
    elif a.cmd == "lock":
        body = splits.lock_test_set(recs, splits.grouped_split(recs, seed=SPLIT_SEED), Path(a.lock))
        print(f"locked {body['n_test']} test records ({body['lock_sha256'][:12]})")
    else:
        rows = calibration_rows(recs, splits.grouped_split(recs, seed=SPLIT_SEED))
        Path(a.out).write_text("\n".join(json.dumps(x) for x in rows) + "\n", encoding="utf-8")
        print(f"wrote {len(rows)} rows (train+dev only)")


if __name__ == "__main__":
    main()
