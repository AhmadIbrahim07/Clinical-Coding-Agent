"""
Choose the cross-encoder reranker model, document text and threshold on the DEV set only.

    python scripts/tune_reranker.py            # -> reports/reranker_tuning.json

Never run on data/eval/synthetic_v1.jsonl (that set measures the result). Embeddings are on
(the tuned MIN_Z 4.0 / FULL_Z 5.5) in every reranker run.

Order (laptop-friendly, decided with the user 2026-12-05):
  1. dev, everything off (guard reference)
  2. MiniLM-L-6, enriched document text, T grid (first run uncached -> P95; the rest reuse the cache)
  3. MiniLM-L-6, title-only document text, same T grid (enriched vs title comparison for ADR 0003)
  4. bge-reranker-base: P95 on the first 20 dev records; if > 5 s/document -> "rejected: latency";
     otherwise its T grid with enriched text.
Selection rule (fixed before running): among settings with P95 <= 5 s/document whose dev
misspelling and rare top-1 are not below the all-off run, the highest dev icd_top1_full; ties ->
smaller model, then higher T. Enriched is used unless title-only is strictly better.

The score cache holds synthetic dev text only and is deleted afterwards.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "data" / "eval" / "synthetic_dev.jsonl"
T_GRID = [0.01, 0.05, 0.1, 0.3, 0.5, 0.7, 0.9]
MINILM, BGE = "Xenova/ms-marco-MiniLM-L-6-v2", "BAAI/bge-reranker-base"
SIZE = {MINILM: 0.08, BGE: 1.04}
LATENCY_BUDGET = 5.0
TAGS = ("paraphrase", "abbreviation", "misspelling", "rare")


def run(dataset: Path, env_extra: dict, out: Path) -> dict:
    env = dict(os.environ, CLINICAL_AGENT_ENVIRONMENT="test", **env_extra)
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "eval_baseline.py"), "--dataset", str(dataset),
                        "--out", str(out)], cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-2000:] + r.stderr[-2000:])
        raise SystemExit("eval_baseline failed")
    b = json.loads(out.read_text(encoding="utf-8"))
    m = b["report"]["metrics"]
    tag = lambda t: ((m["by_tag"].get(t) or {}).get("icd_top1_full") or {}).get("value")
    return {"icd_top1_full": b["headline"]["icd_top1_full"], "icd_top1_3char": b["headline"]["icd_top1_3char"],
            "candidate_recall_at_10": b["headline"]["candidate_recall_at_10"],
            "latency_p95_seconds": b["headline"]["latency_p95_seconds"],
            "by_tag_top1": {t: tag(t) for t in TAGS}, "buckets": m["icd_error_attribution"]["buckets"]}


def reranker_env(model, mode, t, cache):
    return {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true", "CLINICAL_AGENT_ICD_RERANKER_ENABLED": "true",
            "CLINICAL_AGENT_ICD_RERANKER_MODEL": model, "CLINICAL_AGENT_ICD_RERANKER_DOC_TEXT": mode,
            "CLINICAL_AGENT_ICD_RERANKER_MIN_SCORE": str(t), "CLINICAL_AGENT_ICD_RERANKER_CACHE_PATH": str(cache)}


def grid(model, mode, tmp: Path, log: list, dataset: Path = DEV):
    cache = tmp / f"cache_{model.replace('/', '_')}_{mode}.json"
    rows, p95 = [], None
    for i, t in enumerate(T_GRID):
        r = run(dataset, reranker_env(model, mode, t, cache), tmp / "r.json")
        if i == 0:
            p95 = r["latency_p95_seconds"]           # uncached run: the real latency
        r.update({"model": model, "doc_text": mode, "min_score": t, "p95_uncached": p95})
        rows.append(r)
        log.append(r)
        print(json.dumps(r), flush=True)
    return rows


def main():
    out = {"dataset": str(DEV.relative_to(ROOT)).replace("\\", "/"), "t_grid": T_GRID, "latency_budget_s": LATENCY_BUDGET}
    rows: list = []
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        off = run(DEV, {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "false", "CLINICAL_AGENT_ICD_RERANKER_ENABLED": "false"},
                  tmp / "off.json")
        emb = run(DEV, {"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true", "CLINICAL_AGENT_ICD_RERANKER_ENABLED": "false"},
                  tmp / "emb.json")
        out["all_off"], out["embeddings_only"] = off, emb
        print("off", json.dumps(off), "\nemb", json.dumps(emb), flush=True)
        grid(MINILM, "enriched", tmp, rows)
        grid(MINILM, "title", tmp, rows)

        # bge-reranker-base: latency screen on the first 20 dev records
        first20 = tmp / "dev_first20.jsonl"
        first20.write_text("\n".join(DEV.read_text(encoding="utf-8").splitlines()[:20]) + "\n", encoding="utf-8")
        screen = run(first20, reranker_env(BGE, "enriched", 0.5, tmp / "cache_bge_screen.json"), tmp / "s.json")
        out["bge_screen"] = {"records": 20, "p95_seconds": screen["latency_p95_seconds"]}
        if screen["latency_p95_seconds"] > LATENCY_BUDGET:
            out["bge_screen"]["decision"] = "rejected: latency"
        else:
            out["bge_screen"]["decision"] = "within budget; grid run"
            grid(BGE, "enriched", tmp, rows)
        print("bge screen", json.dumps(out["bge_screen"]), flush=True)

    guard_ok = lambda r: all((r["by_tag_top1"][t] or 0) >= (off["by_tag_top1"][t] or 0) for t in ("misspelling", "rare"))
    for r in rows:
        r["eligible"] = r["p95_uncached"] <= LATENCY_BUDGET and guard_ok(r)
    best_by_mode = {}
    for mode in ("enriched", "title"):
        cand = [r for r in rows if r["model"] == MINILM and r["doc_text"] == mode and r["eligible"]]
        best_by_mode[mode] = max(cand, key=lambda r: (r["icd_top1_full"], r["min_score"]))["icd_top1_full"] if cand else None
    mode = "title" if (best_by_mode["title"] or 0) > (best_by_mode["enriched"] or 0) else "enriched"
    elig = [r for r in rows if r["eligible"] and (r["doc_text"] == mode or r["model"] != MINILM)]
    best = max(elig, key=lambda r: (r["icd_top1_full"], -SIZE[r["model"]], r["min_score"])) if elig else None
    out.update({"grid": rows, "minilm_best_by_doc_text": best_by_mode, "doc_text_chosen": mode,
                "rule": "P95 <= 5 s/doc; dev misspelling and rare top-1 >= all-off; max dev icd_top1_full; "
                        "ties -> smaller model, then higher T; enriched unless title strictly better",
                "chosen": best and {k: best[k] for k in ("model", "doc_text", "min_score", "icd_top1_full",
                                                        "p95_uncached")}})
    (ROOT / "reports" / "reranker_tuning.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8", newline="\n")
    print("chosen:", out["chosen"])


if __name__ == "__main__":
    main()
