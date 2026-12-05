"""
ONE evaluation of the chosen LLM configuration on synthetic_v1 (FY2027 store).

    python scripts/eval_llm.py --model openai/gpt-oss-20b --config rewrite+selector
        -> reports/llm_eval.json (+ .md)

Runs, each in a fresh process, as the synthetic tenant "eval-synthetic":
  1. baseline       everything off (must reproduce reports/baseline.json)
  2. embeddings     ICD_EMBEDDINGS_ENABLED
  3. emb+llm        embeddings + the chosen LLM config (from reports/llm_tuning.json, dev only)
A run that hits the call cap / daily limit exits 3 -> reported incomplete, never scored.
Does not touch reports/baseline.json.
"""
import argparse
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
CONFIGS = {"rewrite+selector": (True, True), "rewrite": (True, False), "selector": (False, True)}


def _run(env_extra: dict, out: Path, tenant: bool) -> dict:
    env = dict(os.environ, CLINICAL_AGENT_ENVIRONMENT=os.environ.get("CLINICAL_AGENT_ENVIRONMENT", "test"), **env_extra)
    cmd = [sys.executable, str(ROOT / "scripts" / "eval_baseline.py"), "--out", str(out)]
    if tenant:
        cmd += ["--tenant", "eval-synthetic"]
    r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode == 3:
        return {"incomplete": json.loads(out.with_suffix(".incomplete.json").read_text(encoding="utf-8"))}
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-3000:] + r.stderr[-3000:])
        raise SystemExit(f"eval_baseline failed: {env_extra}")
    return json.loads(out.read_text(encoding="utf-8"))


def _summary(b: dict) -> dict:
    m = b["report"]["metrics"]
    keys = ("icd_top1_full", "icd_top1_3char", "candidate_recall_at_10", "ece", "severe_alert_recall",
            "latency_p95_seconds", "latency_p95_excluding_llm_wait_seconds")
    return {k: b["headline"].get(k) for k in keys} | {
        "by_tag_top1": {t: (m["by_tag"].get(t) or {}).get("icd_top1_full") for t in TAGS},
        "error_attribution": m["icd_error_attribution"]["buckets"],
        "llm_usage": (b.get("llm") or {}).get("usage")}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--config", required=True, choices=sorted(CONFIGS))
    a = ap.parse_args(argv)
    rw, sel = CONFIGS[a.config]
    llm_env = {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true", "CLINICAL_AGENT_LLM_PROVIDER": "groq",
               "CLINICAL_AGENT_EXTERNAL_APIS_ENABLED": "true", "CLINICAL_AGENT_GROQ_MODEL": a.model,
               "CLINICAL_AGENT_LLM_QUERY_REWRITE": str(rw).lower(), "CLINICAL_AGENT_LLM_CODE_SELECTOR": str(sel).lower(),
               "CLINICAL_AGENT_LLM_CACHE_PATH": str(ROOT / "data" / "build" / f"llm_cache_v1_{a.model.replace('/', '_')}.json")}
    runs = [("baseline", {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "false"}, False),
            ("embeddings", {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true"}, False),
            ("emb+llm", llm_env, True)]
    with tempfile.TemporaryDirectory() as tmp:
        res = {name: _run(env, Path(tmp) / f"{i}.json", tenant) for i, (name, env, tenant) in enumerate(runs)}
    if "incomplete" in res["emb+llm"]:
        out = ROOT / "reports" / "llm_eval.incomplete.json"
        out.write_text(json.dumps({"model": a.model, "config": a.config, **res["emb+llm"]}, indent=2), encoding="utf-8")
        print(f"INCOMPLETE: {res['emb+llm']['incomplete']['reason']} - rerun later (cached calls are free)")
        return 3
    base = json.loads((ROOT / "reports" / "baseline.json").read_text(encoding="utf-8"))
    off = res["baseline"]
    diffs = {k: (base["headline"].get(k), off["headline"].get(k)) for k in COMPARE_EXACT
             if base["headline"].get(k) != off["headline"].get(k)}
    summ = {k: _summary(v) for k, v in res.items()}
    drops = {t: (summ["baseline"]["by_tag_top1"][t]["value"], summ["emb+llm"]["by_tag_top1"][t]["value"])
             for t in ("misspelling", "rare")
             if summ["emb+llm"]["by_tag_top1"][t]["value"] < summ["baseline"]["by_tag_top1"][t]["value"]}
    result = {"dataset": off["dataset"], "edition": off["edition"], "warning": off.get("warning"),
              "llm_config": {"model": a.model, "config": a.config, "tenant": "eval-synthetic"},
              "off_matches_baseline": not diffs, "off_vs_baseline_differences": diffs,
              "guard_drops_misspelling_rare": drops, "runs": summ}
    out = ROOT / "reports" / "llm_eval.json"
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")

    names = [n for n, _, _ in runs]
    num = lambda x: "-" if x is None else f"{x:.4f}"
    fmt = lambda p: "-" if not p or p.get("value") is None else f"{p['value']:.3f} ({p['k']}/{p['n']})"
    u = summ["emb+llm"]["llm_usage"] or {}
    lines = [f"# LLM ({a.model}, {a.config}) on synthetic_v1, FY2027", "",
             f"> **{result['warning']}**" if result["warning"] else "", "",
             f"Baseline run reproduces reports/baseline.json: **{result['off_matches_baseline']}**"
             + (f" ({diffs})" if diffs else ""), "",
             "**Misspelling / rare drop vs baseline: " + (str(drops) if drops else "none") + "**", "",
             f"LLM usage (emb+llm run): {int(u.get('calls', 0))} calls, {int(u.get('cache_hits', 0))} cache hits, "
             f"{int(u.get('prompt_tokens', 0))} prompt + {int(u.get('completion_tokens', 0))} completion tokens, "
             f"{int(u.get('retries', 0))} retries, {u.get('wait_seconds', 0):.0f} s rate-limit waiting", "",
             "| Metric | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for k in ("icd_top1_full", "icd_top1_3char", "candidate_recall_at_10", "ece", "severe_alert_recall",
              "latency_p95_seconds", "latency_p95_excluding_llm_wait_seconds"):
        lines.append(f"| {k} | " + " | ".join(num(summ[n][k]) for n in names) + " |")
    lines += ["", "| Top-1 by tag | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for t in TAGS:
        lines.append(f"| {t} | " + " | ".join(fmt(summ[n]["by_tag_top1"][t]) for n in names) + " |")
    lines += ["", "| Error bucket | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for b in summ["baseline"]["error_attribution"]:
        lines.append(f"| {b} | " + " | ".join(str(summ[n]["error_attribution"][b]) for n in names) + " |")
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
