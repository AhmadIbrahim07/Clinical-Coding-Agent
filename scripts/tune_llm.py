"""
Choose the LLM configuration on the DEV set only (docs/adr/0004-llm-rewrite-selector.md).

    python scripts/tune_llm.py              # -> reports/llm_tuning.json

Grid: {rewrite only, selector only, rewrite + selector} x {large, small Groq model}, all with
embeddings on, run as the synthetic tenant "eval-synthetic". References: all off, embeddings only.
Never run on data/eval/synthetic_v1.jsonl.

Rule (fixed in advance): eligible = dev misspelling and rare top-1 >= the all-off values and
P95 <= 15 s/document; pick the highest dev icd_top1_full; ties -> the smaller model.
P95 is judged EXCLUDING free-tier rate-limit waiting (pacing for 8k tokens/min is an artefact of the
free tier, not of the pipeline); the wall-clock P95 is reported next to it.

Per model, the runs go combined -> rewrite only -> selector only, so the response cache (one file
per model under data/build/, synthetic text only) turns repeated prompts into cache hits. The two
models have separate rate limits and run in parallel. A run that hits the call cap or a daily limit
exits 3 and is marked incomplete; the model's remaining runs are skipped. Rerun later: cached
calls are free.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = "data/eval/synthetic_dev.jsonl"
MODELS = {"large": "openai/gpt-oss-120b", "small": "openai/gpt-oss-20b"}
CONFIGS = [("rewrite+selector", True, True), ("rewrite", True, False), ("selector", False, True)]
TAGS = ("paraphrase", "abbreviation", "misspelling", "rare")
P95_BUDGET = 15.0


def _run(env_extra: dict, out: Path) -> dict:
    env = dict(os.environ, CLINICAL_AGENT_ENVIRONMENT="test", **env_extra)
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "eval_baseline.py"), "--dataset", DEV,
                        "--out", str(out), "--tenant", "eval-synthetic"], cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode == 3:
        inc = json.loads(out.with_suffix(".incomplete.json").read_text(encoding="utf-8"))
        return {"complete": False, "reason": inc["reason"], "usage": inc["usage"]}
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-2000:] + r.stderr[-2000:])
        raise SystemExit("eval_baseline failed")
    b = json.loads(out.read_text(encoding="utf-8"))
    m = b["report"]["metrics"]
    tag = lambda t: ((m["by_tag"].get(t) or {}).get("icd_top1_full") or {}).get("value")
    return {"complete": True, "icd_top1_full": b["headline"]["icd_top1_full"], "icd_top1_3char": b["headline"]["icd_top1_3char"],
            "candidate_recall_at_10": b["headline"]["candidate_recall_at_10"],
            "p95_wall_s": b["headline"]["latency_p95_seconds"],
            "p95_excl_wait_s": b["headline"]["latency_p95_excluding_llm_wait_seconds"],
            "by_tag_top1": {t: tag(t) for t in TAGS}, "buckets": m["icd_error_attribution"]["buckets"],
            "usage": (b.get("llm") or {}).get("usage")}


def _llm_env(model: str, rewrite: bool, selector: bool) -> dict:
    return {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true", "CLINICAL_AGENT_LLM_PROVIDER": "groq",
            "CLINICAL_AGENT_EXTERNAL_APIS_ENABLED": "true", "CLINICAL_AGENT_GROQ_MODEL": model,
            "CLINICAL_AGENT_LLM_QUERY_REWRITE": str(rewrite).lower(), "CLINICAL_AGENT_LLM_CODE_SELECTOR": str(selector).lower(),
            "CLINICAL_AGENT_LLM_CACHE_PATH": str(ROOT / "data" / "build" / f"llm_cache_dev_{model.replace('/', '_')}.json")}


def _model_grid(size: str, tmp: Path, rows: list, lock: threading.Lock):
    model = MODELS[size]
    for name, rw, sel in CONFIGS:
        r = _run(_llm_env(model, rw, sel), tmp / f"{size}_{name}.json")
        r.update({"model_size": size, "model": model, "config": name})
        with lock:
            rows.append(r)
        print(json.dumps({k: r.get(k) for k in ("model_size", "config", "complete", "icd_top1_full", "p95_excl_wait_s",
                                                "p95_wall_s", "by_tag_top1", "usage", "reason")}), flush=True)
        if not r["complete"]:
            break                                  # daily limit / cap: resume later from the cache


def main():
    out = {"dataset": DEV, "models": MODELS, "p95_budget_s": P95_BUDGET,
           "rule": "misspelling and rare top-1 >= all-off; P95 (excluding free-tier rate-limit waits) <= 15 s/doc; "
                   "max dev icd_top1_full; ties -> smaller model"}
    rows: list = []
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        out["all_off"] = _run({"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "false"}, tmp / "off.json")
        out["embeddings_only"] = _run({"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true"}, tmp / "emb.json")
        print("all_off", json.dumps(out["all_off"]["by_tag_top1"]), out["all_off"]["icd_top1_full"], flush=True)
        lock = threading.Lock()
        threads = [threading.Thread(target=_model_grid, args=(s, tmp, rows, lock)) for s in MODELS]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    off = out["all_off"]
    for r in rows:
        r["eligible"] = bool(r["complete"] and all((r["by_tag_top1"][t] or 0) >= (off["by_tag_top1"][t] or 0)
                                                   for t in ("misspelling", "rare"))
                             and (r["p95_excl_wait_s"] or 1e9) <= P95_BUDGET)
        r["eligible_on_wall_clock_p95"] = bool(r["eligible"] and (r["p95_wall_s"] or 1e9) <= P95_BUDGET)
    elig = [r for r in rows if r["eligible"]]
    best = max(elig, key=lambda r: (r["icd_top1_full"], r["model_size"] == "small")) if elig else None
    out.update({"grid": rows, "incomplete_runs": [f"{r['model_size']}/{r['config']}" for r in rows if not r["complete"]],
                "chosen": best and {k: best[k] for k in ("model", "model_size", "config", "icd_top1_full",
                                                        "p95_excl_wait_s", "p95_wall_s")}})
    (ROOT / "reports" / "llm_tuning.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8", newline="\n")
    print("incomplete:", out["incomplete_runs"], "\nchosen:", out["chosen"])


if __name__ == "__main__":
    main()
