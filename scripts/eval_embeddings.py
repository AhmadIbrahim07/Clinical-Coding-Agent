"""
Embedding channel: flag off vs on on the FY2027 store (synthetic_v1). Does not touch reports/baseline.json.

    python scripts/eval_embeddings.py          # -> reports/embeddings_eval.json (+ .md)

Runs scripts/eval_baseline.py twice in fresh processes (the flag is read at start-up): once with
CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED=false and once with =true, into a temporary directory.
It also checks that the flag-off run reproduces reports/baseline.json (same metrics, same dataset).
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAGS = ("paraphrase", "abbreviation", "misspelling", "rare", "combination", "control")
COMPARE_EXACT = ("icd_top1_3char", "icd_top1_full", "candidate_recall_at_10", "severe_alert_recall",
                 "alert_precision", "ece", "history_zcode_recall")


def _run(flag: bool, out: Path) -> dict:
    env = dict(os.environ, CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED="true" if flag else "false",
               CLINICAL_AGENT_ENVIRONMENT=os.environ.get("CLINICAL_AGENT_ENVIRONMENT", "test"))
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "eval_baseline.py"), "--out", str(out)],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-3000:] + r.stderr[-3000:])
        raise SystemExit(f"eval_baseline failed (flag {'on' if flag else 'off'})")
    return json.loads(out.read_text(encoding="utf-8"))


def _status(flag: bool) -> str:
    env = dict(os.environ, CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED="true" if flag else "false")
    code = ("from src.terminology.loader import get_icd_catalog\n"
            "from src.coding.hybrid import get_embedding_retriever\n"
            "svc = get_icd_catalog(); er = get_embedding_retriever()\n"
            "print(' | '.join(f'{e.edition}: {er.status(e)}' for e in svc.editions))")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    return (r.stdout.strip() or r.stderr.strip()[-300:])


def _summary(b: dict) -> dict:
    m = b["report"]["metrics"]
    return {
        "icd_top1_full": b["headline"]["icd_top1_full"],
        "candidate_recall_at_10": b["headline"]["candidate_recall_at_10"],
        "icd_top1_3char": b["headline"]["icd_top1_3char"],
        "ece": b["headline"]["ece"],
        "severe_alert_recall": b["headline"]["severe_alert_recall"],
        "latency_p95_seconds": b["headline"]["latency_p95_seconds"],
        "by_tag_top1": {t: (m["by_tag"].get(t) or {}).get("icd_top1_full") for t in TAGS},
        "by_tag_recall_at_10": {t: (m["by_tag"].get(t) or {}).get("candidate_recall_at_10") for t in TAGS},
        "error_attribution": m["icd_error_attribution"]["buckets"],
    }


def _fmt(p):
    return "-" if not p or p.get("value") is None else f"{p['value']:.3f} ({p['k']}/{p['n']})"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        off = _run(False, Path(tmp) / "off.json")
        on = _run(True, Path(tmp) / "on.json")
    base = json.loads((ROOT / "reports" / "baseline.json").read_text(encoding="utf-8"))
    diffs = {k: (base["headline"].get(k), off["headline"].get(k)) for k in COMPARE_EXACT
             if base["headline"].get(k) != off["headline"].get(k)}
    if base["dataset"]["sha256"] != off["dataset"]["sha256"]:
        diffs["dataset_sha256"] = (base["dataset"]["sha256"], off["dataset"]["sha256"])
    result = {
        "dataset": off["dataset"], "edition": off["edition"], "backend": off["backend"],
        "warning": off.get("warning"),
        "embedding_status": {"off": _status(False), "on": _status(True)},
        "off_matches_baseline": not diffs, "off_vs_baseline_differences": diffs,
        "off": _summary(off), "on": _summary(on),
    }
    out = ROOT / "reports" / "embeddings_eval.json"
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")

    a, b = result["off"], result["on"]
    num = lambda x: "-" if x is None else f"{x:.4f}"
    lines = ["# Embedding channel: flag off vs on (ICD-10-CM FY2027 store, synthetic_v1)", "",
             f"> **{result['warning']}**" if result["warning"] else "", "",
             f"Flag-off run reproduces reports/baseline.json: **{result['off_matches_baseline']}**"
             + (f" (differences: {diffs})" if diffs else ""), "",
             f"Embedding status with the flag on: {result['embedding_status']['on']}", "",
             "| Metric | Off | On | Change |", "|---|---|---|---|"]
    for k in ("icd_top1_full", "candidate_recall_at_10", "icd_top1_3char", "ece", "severe_alert_recall",
              "latency_p95_seconds"):
        d = None if a[k] is None or b[k] is None else b[k] - a[k]
        lines.append(f"| {k} | {num(a[k])} | {num(b[k])} | {'-' if d is None else f'{d:+.4f}'} |")
    lines += ["", "| Tag | Top-1 off | Top-1 on | Recall@10 off | Recall@10 on |", "|---|---|---|---|---|"]
    for t in TAGS:
        lines.append(f"| {t} | {_fmt(a['by_tag_top1'][t])} | {_fmt(b['by_tag_top1'][t])} | "
                     f"{_fmt(a['by_tag_recall_at_10'][t])} | {_fmt(b['by_tag_recall_at_10'][t])} |")
    lines += ["", "| Error bucket | Off | On |", "|---|---|---|"]
    for k in a["error_attribution"]:
        lines.append(f"| {k} | {a['error_attribution'][k]} | {b['error_attribution'][k]} |")
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
