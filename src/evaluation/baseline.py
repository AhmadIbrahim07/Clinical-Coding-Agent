"""
Evaluation baseline and CI regression gate.

    python scripts/eval_baseline.py                                   # FY2027 store -> reports/baseline.json
    python scripts/eval_baseline.py --backend stub --out reports/baseline_stub.json
    python scripts/eval_baseline.py --backend stub --out reports/ci_eval.json --check reports/baseline_stub.json

Two baselines are committed: reports/baseline.json is the measurement (ICD-10-CM FY2027 store,
generated locally - the stores are not in the repository), reports/baseline_stub.json is what CI
compares against (bundled stub catalogs). A stub run is never compared with a store baseline.

The gate fails when icd_top1_full or severe_alert_recall drop more than `tolerance` (default 0.02,
i.e. 2 points) below the baseline, when the dataset changed since the baseline was written, or
when the backend differs. Latency is reported, never gated (it depends on the machine).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from src.config import settings

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = "data/eval/synthetic_v1.jsonl"
HEADLINE = ("icd_top1_3char", "icd_top1_full", "candidate_recall_at_10", "severe_alert_recall",
            "alert_precision", "ece", "latency_p95_seconds", "history_zcode_recall",
            "latency_p95_excluding_llm_wait_seconds")
GATED = ("icd_top1_full", "severe_alert_recall")
DEFAULT_TOLERANCE = 0.02
STORE_EDITION = "FY2027"            # client decision 2026-12-04: FY2027 everywhere


class EditionMismatch(RuntimeError):
    pass


def dataset_sha256(path: Path) -> str:
    """Hash of the dataset text with line endings normalised (git may check it out with CRLF)."""
    text = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(text).hexdigest()


def headline(report: Dict) -> Dict[str, Optional[float]]:
    m = report["metrics"]
    return {k: (m.get(k) or {}).get("value") for k in HEADLINE}


def check_editions(selected: Dict[str, int], edition: str) -> None:
    want = f"ICD-10-CM {edition}"
    other = {k: v for k, v in selected.items() if k != want}
    if other:
        raise EditionMismatch(f"every record must be coded with {want}; got {other}")


def compare(current: Dict, base: Dict, tolerance: float = DEFAULT_TOLERANCE) -> List[str]:
    """Reasons the current run fails the gate (empty list = pass)."""
    fails = []
    if current.get("backend") != base.get("backend"):
        fails.append(f"backend {current.get('backend')!r} differs from the baseline's {base.get('backend')!r}")
    if current["dataset"]["sha256"] != base["dataset"]["sha256"]:
        fails.append("dataset changed since the baseline was written: regenerate the baseline in the same change")
    for k in GATED:
        cur, ref = current["headline"].get(k), base["headline"].get(k)
        if ref is None:
            continue
        if cur is None:
            fails.append(f"{k}: not measured (baseline {ref})")
        elif cur < ref - tolerance - 1e-9:
            fails.append(f"{k}: {cur:.4f} is more than {tolerance * 100:.0f} points below the baseline {ref:.4f}")
    return fails


def build(dataset: Path, report: Dict) -> Dict:
    from src.terminology.loader import get_icd_catalog
    svc = get_icd_catalog()
    try:
        rel = str(Path(dataset).resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        rel = str(dataset)
    editions = sorted({e.edition for e in svc.editions})
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "backend": svc.backend,
        "edition": STORE_EDITION if svc.backend == "store" else ",".join(editions),
        "editions_selected": report.get("editions_selected", {}),
        "dataset": {"path": rel, "sha256": dataset_sha256(dataset), "n_records": report["n_records"]},
        "versions": report.get("versions", {}),
        "warning": report.get("warning"),
        "headline": headline(report),
        "gate": {"metrics": list(GATED), "tolerance": DEFAULT_TOLERANCE,
                 "note": "latency is never gated; history_zcode_recall is reported, not gated yet"},
        "tenant_id": report.get("tenant_id"),
        "llm": report.get("llm"),
        "per_stage": {k: report["metrics"].get(k) for k in (
            "ner_f1_diagnoses", "ner_f1_drugs", "assertion_accuracy", "assertion_accuracy_by_class",
            "candidate_recall_at_10", "candidate_recall_final", "icd_top1_full", "icd_error_attribution",
            "inferred_suggestion_recall", "inferred_unexpected_suggestions", "inferred_leak_count",
            "history_zcode_recall", "history_zcode_as_active")},
        "report": report,
    }


def _md(b: Dict, fails: Optional[List[str]] = None) -> str:
    from src.evaluation.harness import _stage_md
    lines = [f"# Evaluation baseline ({b['backend']}, {b['edition']})", "",
             f"Dataset `{b['dataset']['path']}` ({b['dataset']['n_records']} records, sha256 "
             f"`{b['dataset']['sha256'][:12]}`), generated {b['generated_at'][:19]}Z.", ""]
    if b.get("warning"):
        lines += [f"> **{b['warning']}**", ""]
    lines += ["| Metric | Value | Gated |", "|---|---|---|"]
    for k, v in b["headline"].items():
        lines.append(f"| {k} | {'-' if v is None else v} | {'yes' if k in GATED else ''} |")
    lines += _stage_md(b["report"]["metrics"])
    if fails is not None:
        lines += ["", "## Gate", ""] + ([f"- FAIL: {f}" for f in fails] or ["- pass"])
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python scripts/eval_baseline.py")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--backend", choices=["auto", "store", "stub"], default="auto",
                    help="terminology backend; set by the script wrapper before anything is imported")
    ap.add_argument("--out", default="reports/baseline.json")
    ap.add_argument("--check", default=None, help="baseline JSON to gate against")
    ap.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE)
    ap.add_argument("--tenant", default=None, help="run as this tenant (marked synthetic; needed for external LLM "
                                                   "features, src/llm/gate.py); refused for expert_gold records")
    a = ap.parse_args(argv)
    if a.backend != "auto" and settings.TERMINOLOGY_BACKEND != a.backend:
        raise SystemExit(f"--backend {a.backend} but TERMINOLOGY_BACKEND={settings.TERMINOLOGY_BACKEND}; "
                         "run through scripts/eval_baseline.py")

    from src.evaluation import harness
    from src.evaluation.schema import load_records
    from src.terminology.loader import get_icd_catalog
    dataset = Path(a.dataset)
    if not dataset.is_absolute():
        dataset = ROOT / dataset
    from src.llm.provider import LLMBudgetExhausted, usage_snapshot
    try:
        report = harness.run(load_records(dataset), split="all", min_n=30, tenant_id=a.tenant)
        if usage_snapshot()["errors"]:
            # a failed call silently fell back to the deterministic order: the run is not a fair score
            raise LLMBudgetExhausted(f"{int(usage_snapshot()['errors'])} LLM call(s) failed; rerun (cached calls are free)")
    except LLMBudgetExhausted as exc:
        # never score a half-run: report it incomplete; cached calls make a later resume free
        print(f"INCOMPLETE: {exc}; usage {usage_snapshot()}", file=sys.stderr)
        Path(a.out).with_suffix(".incomplete.json").write_text(
            json.dumps({"incomplete": True, "reason": str(exc), "usage": usage_snapshot()}, indent=2), encoding="utf-8")
        return 3
    if get_icd_catalog().backend == "store":
        check_editions(report["editions_selected"], STORE_EDITION)
    b = build(dataset, report)

    fails = None
    if a.check:
        base = json.loads(Path(a.check).read_text(encoding="utf-8"))
        fails = compare(b, base, a.tolerance)
        b["gate_result"] = {"baseline": a.check, "failures": fails}
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(b, indent=2, default=str) + "\n", encoding="utf-8", newline="\n")
    out.with_suffix(".md").write_text(_md(b, fails), encoding="utf-8", newline="\n")
    print(_md(b, fails))
    if fails:
        print("EVAL GATE FAILED:\n  " + "\n  ".join(fails), file=sys.stderr)
        return 1
    return 0
