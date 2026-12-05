"""
Reranker evaluation on synthetic_v1 (FY2027 store): three runs in fresh processes.

    python scripts/eval_reranker.py            # -> reports/reranker_eval.json (+ .md)

  1. baseline       everything off (must reproduce reports/baseline.json)
  2. embeddings     ICD_EMBEDDINGS_ENABLED
  3. emb+reranker   ICD_EMBEDDINGS_ENABLED + ICD_RERANKER_ENABLED (model/threshold from config,
                    chosen on synthetic_dev - see docs/adr/0003-reranker.md)
Does not touch reports/baseline.json.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAGS = ("paraphrase", "abbreviation", "misspelling", "rare", "combination", "control")
RUNS = [("baseline", {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "false", "CLINICAL_AGENT_ICD_RERANKER_ENABLED": "false"}),
        ("embeddings", {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true", "CLINICAL_AGENT_ICD_RERANKER_ENABLED": "false"}),
        ("emb+reranker", {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true", "CLINICAL_AGENT_ICD_RERANKER_ENABLED": "true"})]
COMPARE_EXACT = ("icd_top1_3char", "icd_top1_full", "candidate_recall_at_10", "severe_alert_recall",
                 "alert_precision", "ece", "history_zcode_recall")


def _run(env_extra: dict, out: Path) -> dict:
    env = dict(os.environ, CLINICAL_AGENT_ENVIRONMENT=os.environ.get("CLINICAL_AGENT_ENVIRONMENT", "test"), **env_extra)
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "eval_baseline.py"), "--out", str(out)],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-3000:] + r.stderr[-3000:])
        raise SystemExit(f"eval_baseline failed: {env_extra}")
    return json.loads(out.read_text(encoding="utf-8"))


def _summary(b: dict) -> dict:
    m = b["report"]["metrics"]
    return {k: b["headline"][k] for k in ("icd_top1_full", "icd_top1_3char", "candidate_recall_at_10", "ece",
                                         "severe_alert_recall", "latency_p95_seconds")} | {
        "by_tag_top1": {t: (m["by_tag"].get(t) or {}).get("icd_top1_full") for t in TAGS},
        "error_attribution": m["icd_error_attribution"]["buckets"]}


def _config() -> dict:
    code = ("from src.config import settings as s; import json; print(json.dumps({k: str(getattr(s, k)) for k in "
            "('ICD_RERANKER_MODEL','ICD_RERANKER_MIN_SCORE','ICD_RERANKER_DOC_TEXT','ICD_RERANKER_PIN_LEXICAL',"
            "'ICD_RERANKER_POOL','ICD_EMBEDDING_MIN_Z','ICD_EMBEDDING_FULL_Z')}))")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    return json.loads(r.stdout.strip().splitlines()[-1])


def main():
    with tempfile.TemporaryDirectory() as tmp:
        res = {name: _run(env, Path(tmp) / f"{i}.json") for i, (name, env) in enumerate(RUNS)}
    base = json.loads((ROOT / "reports" / "baseline.json").read_text(encoding="utf-8"))
    off = res["baseline"]
    diffs = {k: (base["headline"].get(k), off["headline"].get(k)) for k in COMPARE_EXACT
             if base["headline"].get(k) != off["headline"].get(k)}
    if base["dataset"]["sha256"] != off["dataset"]["sha256"]:
        diffs["dataset_sha256"] = (base["dataset"]["sha256"], off["dataset"]["sha256"])
    summ = {k: _summary(v) for k, v in res.items()}
    drops = {t: (summ["baseline"]["by_tag_top1"][t]["value"], summ["emb+reranker"]["by_tag_top1"][t]["value"])
             for t in ("misspelling", "rare")
             if summ["emb+reranker"]["by_tag_top1"][t]["value"] < summ["baseline"]["by_tag_top1"][t]["value"]}
    result = {"dataset": off["dataset"], "edition": off["edition"], "warning": off.get("warning"),
              "config": _config(), "off_matches_baseline": not diffs, "off_vs_baseline_differences": diffs,
              "guard_drops_misspelling_rare": drops, "runs": summ}
    out = ROOT / "reports" / "reranker_eval.json"
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")

    names = [n for n, _ in RUNS]
    num = lambda x: "-" if x is None else f"{x:.4f}"
    fmt = lambda p: "-" if not p or p.get("value") is None else f"{p['value']:.3f} ({p['k']}/{p['n']})"
    lines = ["# Reranker: baseline vs embeddings vs embeddings + reranker (FY2027, synthetic_v1)", "",
             f"> **{result['warning']}**" if result["warning"] else "", "",
             f"Config: {result['config']}", "",
             f"Baseline run reproduces reports/baseline.json: **{result['off_matches_baseline']}**"
             + (f" ({diffs})" if diffs else ""), "",
             "**Misspelling / rare drop vs baseline: " + (str(drops) if drops else "none") + "**", "",
             "| Metric | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for k in ("icd_top1_full", "icd_top1_3char", "candidate_recall_at_10", "ece", "severe_alert_recall", "latency_p95_seconds"):
        lines.append(f"| {k} | " + " | ".join(num(summ[n][k]) for n in names) + " |")
    lines += ["", "| Top-1 by tag | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for t in TAGS:
        lines.append(f"| {t} | " + " | ".join(fmt(summ[n]["by_tag_top1"][t]) for n in names) + " |")
    lines += ["", "| Error bucket | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for b in summ["baseline"]["error_attribution"]:
        lines.append(f"| {b} | " + " | ".join(str(summ[n]["error_attribution"][b]) for n in names) + " |")
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
