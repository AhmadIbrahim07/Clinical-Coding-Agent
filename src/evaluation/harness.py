"""
Evaluation harness (E2).

    python -m src.evaluation.harness run  data/eval/gold.jsonl --split dev  --out reports/dev.json
    python -m src.evaluation.harness run  data/eval/gold.jsonl --split test --lock data/eval/test_lock.json
    python -m src.evaluation.harness lock data/eval/gold.jsonl --lock data/eval/test_lock.json
    python -m src.evaluation.harness calibration-rows data/eval/gold.jsonl --out data/build/calib_rows.jsonl
    python -m src.evaluation.harness calibration-rows <dev corpus> --all-records --out rows.jsonl   # whole dev corpus
    python -m src.coding.calibration fit data/build/calib_rows.jsonl --out <file>   # train+dev only; then set CALIBRATION_PATH

Reports every section-3 / FSD-9 metric with 95% Wilson intervals, per stratum, the fairness gap
and pass/fail against targets. Records whose provenance is not "expert_gold" make the report
explicitly "not a gold set": such numbers are not evidence of clinical performance.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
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


def raw_search_for(orch, date_of_service=None, jurisdiction=None):
    """The retriever's ranked candidates (top 10) before the score cut-off, for the edition in force
    on the date of service - after reranking when the reranker is on. Read-only: the same lookup
    the pipeline runs; nothing is changed."""
    cat = orch.icd_service.select(date_of_service, jurisdiction).catalog
    if cat is None:
        return None
    return lambda text: [c["code"] for c in orch.icd_retriever.candidate_pool(cat, text)][:10]


def instrument_checkers(orch) -> Dict[str, str]:
    """Tags every alert id with the checker that raised it (ddi / allergy / dose / duplication /
    clinical). Wraps the orchestrator's checker instances only; checker code is not touched."""
    checker_of: Dict[str, str] = {}

    def wrap(obj, name, label, returns_tuple=False):
        fn = getattr(obj, name)

        def inner(*a, **kw):
            out = fn(*a, **kw)
            alerts = out[0] if returns_tuple else out
            for al in alerts:
                lab = label(al) if callable(label) else label
                checker_of.setdefault(al.id, lab)
            return out
        setattr(obj, name, inner)

    wrap(orch.ddi_checker, "check_interactions", "ddi")
    wrap(orch.allergy_checker, "check_allergies", "allergy")
    wrap(orch.dose_checker, "check_all", "dose")
    wrap(orch.clinical_checks, "run",
         lambda al: "duplication" if al.alert_type.value == "therapeutic_duplication" else "clinical",
         returns_tuple=True)
    return checker_of


def ensure_synthetic_tenant(tenant_id: str, records: Sequence[GoldRecord]) -> None:
    """Mark the evaluation tenant data_class "synthetic" so external LLM features may run for it
    (src/llm/gate.py). Refused when any record is expert gold: real (de-identified) records must never
    go to an external API. The change is audited like an admin tenant-config change."""
    bad = [r.record_id for r in records if r.provenance == "expert_gold"]
    if bad:
        raise ValueError(f"refusing to mark tenant {tenant_id!r} synthetic: {len(bad)} expert_gold record(s)")
    from src.storage.tenants import TenantSettings, get_tenant_settings, put_tenant_settings
    cur = get_tenant_settings(tenant_id)
    if cur.data_class != "synthetic":
        cfg = TenantSettings(**dict(cur.model_dump(), data_class="synthetic"))
        put_tenant_settings(tenant_id, cfg, "eval-harness")
        from src.audit.logger import get_audit_logger
        get_audit_logger().log_event("TENANT_CONFIG_UPDATED", None, {"tenant": tenant_id, "config": cfg.model_dump(),
                                                                      "reason": "synthetic evaluation tenant"},
                                     user_id="eval-harness")


LLM_WAIT_LATENCIES: List[float] = []    # per-document latency minus external-LLM rate-limit waiting


def predict(records: Sequence[GoldRecord], orch=None, checker_of: Optional[Dict[str, str]] = None,
            tenant_id: Optional[str] = None):
    """Runs the pipeline. Returns (pairs, latencies by input type, cer triples).

    tenant_id is passed to process_document and also set for the candidate lookup, so external LLM
    features run only for a synthetic tenant (src/llm/gate.py)."""
    from src.llm import gate
    from src.llm.provider import usage_snapshot
    from src.ocr.processor import DocumentProcessor, sniff_file_type
    orch = orch or _orchestrator()
    proc = None
    pairs, lat, cer_pairs = [], {"text": [], "scanned": []}, []
    LLM_WAIT_LATENCIES.clear()
    for r in records:
        tok = gate.set_tenant(tenant_id)
        try:
            w0 = usage_snapshot()["wait_seconds"]
            t0 = time.perf_counter()
            if r.file:
                proc = proc or DocumentProcessor()
                data = (Path(r.base_dir or ".") / r.file).read_bytes()
                text, intake, _ = proc.extract_with_crops(data, sniff_file_type(data) or "unknown", r.file)
                result = orch.process_document(text, document_id=f"eval-{r.record_id}", date_of_service=r.date_of_service,
                                               ocr_uncertain_tokens=intake.flagged_tokens(),
                                               ocr_confidence=intake.mean_confidence, ocr_tokens=intake.tokens,
                                               tenant_id=tenant_id)
                cer_pairs.append((r.text, text, r.strata.get("handwriting_quality", "unknown")))
            else:
                result = orch.process_document(r.text, document_id=f"eval-{r.record_id}",
                                               date_of_service=r.date_of_service, tenant_id=tenant_id)
            dt = time.perf_counter() - t0
            lat[r.input_type].append(dt)       # candidate lookup below is not timed
            LLM_WAIT_LATENCIES.append(max(0.0, dt - (usage_snapshot()["wait_seconds"] - w0)))
            raw = raw_search_for(orch, result.date_of_service or r.date_of_service)
            pairs.append((r, metrics.prediction_from_result(result, raw_search=raw, checker_of=checker_of)))
        finally:
            gate.reset_tenant(tok)
    return pairs, lat, cer_pairs


def select(records: Sequence[GoldRecord], split: str, lock_path: Optional[Path] = None):
    if split == "all":
        return list(records), None
    assign = splits.grouped_split(records, seed=SPLIT_SEED)
    if split == "test":
        splits.verify_test_lock(records, assign, Path(lock_path or settings.DATA_DIR / "eval" / "test_lock.json"))
    return [r for r in records if assign[r.record_id] == split], assign


def run(records: Sequence[GoldRecord], split: str = "dev", lock_path: Optional[Path] = None,
        min_n: int = 30, orch=None, checker_of: Optional[Dict[str, str]] = None,
        tenant_id: Optional[str] = None) -> Dict:
    chosen, _ = select(records, split, lock_path)
    if tenant_id:
        ensure_synthetic_tenant(tenant_id, chosen)
    pairs, lat, cer_pairs = predict(chosen, orch, checker_of, tenant_id)
    m = metrics.evaluate(pairs, lat, cer_pairs)
    m["latency_p95_excluding_llm_wait_seconds"] = {"value": metrics.percentile(LLM_WAIT_LATENCIES, 0.95),
                                                   "n": len(LLM_WAIT_LATENCIES)}
    editions = Counter(p.get("icd_edition") or "none" for _, p in pairs)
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
        "editions_selected": dict(sorted(editions.items())),
        "tenant_id": tenant_id,
        "llm": _llm_summary(),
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


def _llm_summary() -> Dict:
    """LLM settings and per-run usage (calls, cache hits, tokens, retries, waiting). Never the key."""
    from src.llm.provider import usage_snapshot
    return {"provider": settings.LLM_PROVIDER, "model": settings.GROQ_MODEL if settings.LLM_PROVIDER == "groq" else None,
            "query_rewrite": settings.LLM_QUERY_REWRITE, "code_selector": settings.LLM_CODE_SELECTOR,
            "self_consistency_n": settings.LLM_SELF_CONSISTENCY_N, "selector_temperature": settings.LLM_SELECTOR_TEMPERATURE,
            "usage": usage_snapshot()}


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


HELDOUT_PREFIX = "rb-heldout-"
EVAL_SET = settings.DATA_DIR / "eval" / "synthetic_v1.jsonl"


def check_calibration_source(records: Sequence[GoldRecord], dataset: Path) -> None:
    """RB-45: a whole corpus may be used for calibration only if it is a dev corpus. Refuses robustness
    held-out records and synthetic_v1 (the evaluation set; compared by content, not by name)."""
    held = [r.record_id for r in records if r.record_id.startswith(HELDOUT_PREFIX)]
    if held:
        raise ValueError(f"refusing to calibrate on held-out records ({len(held)}, e.g. {held[0]})")
    from src.evaluation.baseline import dataset_sha256
    if EVAL_SET.exists() and dataset_sha256(Path(dataset)) == dataset_sha256(EVAL_SET):
        raise ValueError("refusing to calibrate on synthetic_v1: it is the evaluation set")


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
    lines += _stage_md(rep["metrics"])
    return "\n".join(lines) + "\n"


def _fmt(p) -> str:
    if not p or p.get("value") is None:
        return "-"
    return f"{p['value']:.3f} ({p['k']}/{p['n']})"


def _stage_md(m: Dict) -> List[str]:
    """Per-stage section: where each present gold code was lost, and metrics per challenge tag."""
    if "icd_error_attribution" not in m:
        return []
    att = m["icd_error_attribution"]
    out = ["", "## Per-stage", "",
           f"- NER F1 diagnoses: {m['ner_f1_diagnoses']['value']}, drugs: {m['ner_f1_drugs']['value']}",
           f"- Assertion accuracy: {_fmt(m['assertion_accuracy'])}; by class: "
           + ", ".join(f"{k} {_fmt(v)}" for k, v in m["assertion_accuracy_by_class"].items()),
           f"- Candidate recall@10 (raw retriever): {_fmt(m['candidate_recall_at_10'])}",
           f"- Candidate recall after cut-off: {_fmt(m['candidate_recall_final'])}",
           f"- Final top-1 (full code): {_fmt(m['icd_top1_full'])}",
           f"- Drug-inferred suggestions: recall {_fmt(m['inferred_suggestion_recall'])}, "
           f"unexpected {m['inferred_unexpected_suggestions']}, leaked into active codes {m['inferred_leak_count']}",
           f"- History Z codes (secondary, non-active): recall {_fmt(m.get('history_zcode_recall'))}, "
           f"coded as active instead {m.get('history_zcode_as_active', 0)}",
           "", f"ICD error attribution ({att['n']} present gold codes; first stage that lost the code):", "",
           "| Bucket | Count |", "|---|---|"]
    out += [f"| {k} | {v} |" for k, v in att["buckets"].items()]
    out += ["", "Tags: diagnosis-level tags slice the ICD and assertion columns; record-level tags slice records "
            "and alerts (a diagnosis tag is also a record tag).", "",
            "| Tag | Records | ICD top-1 full | Recall@10 | Assertion acc. | Alerts raised | Alert precision |",
            "|---|---|---|---|---|---|---|"]
    for t, v in m["by_tag"].items():
        out.append(f"| {t} | {v['records']} | {_fmt(v['icd_top1_full'])} | {_fmt(v['candidate_recall_at_10'])} | "
                   f"{_fmt(v['assertion_accuracy'])} | {v['alerts_raised']} | {_fmt(v['alert_precision'])} |")
    return out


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
    c.add_argument("--all-records", action="store_true",
                   help="use every record (the dataset is entirely a dev corpus); refused for held-out records "
                        "and synthetic_v1")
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
        if a.all_records:
            check_calibration_source(recs, Path(a.dataset))
            assign = {r.record_id: "dev" for r in recs}
        else:
            assign = splits.grouped_split(recs, seed=SPLIT_SEED)
        rows = calibration_rows(recs, assign)
        Path(a.out).write_text("\n".join(json.dumps(x) for x in rows) + "\n", encoding="utf-8")
        print(f"wrote {len(rows)} rows ({'all records, dev corpus' if a.all_records else 'train+dev only'})")


if __name__ == "__main__":
    main()
