"""
Guideline retrieval eval (docs/adr/0005-guideline-rag.md).

    python scripts/eval_ocg_retrieval.py   -> reports/ocg_retrieval_eval.json (+ .md)

data/eval/ocg_queries.jsonl: 40 queries written from the FY2027 OCG outline (not from eval records),
each with gold section ids fixed before any retriever was run. Metrics per channel (BM25 only,
embeddings only, fused): recall@3 (a gold id in the top 3) and MRR@10.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MODES = ("bm25", "embedding", "fused")


def main():
    from src.knowledge.guidelines import GuidelineRetriever
    r = GuidelineRetriever()
    if r.mode() != "fused":
        raise SystemExit(f"needs the store and the embedding index: {r.status()}")
    qs = [json.loads(l) for l in (ROOT / "data" / "eval" / "ocg_queries.jsonl").read_text(encoding="utf-8").splitlines() if l]
    res = {m: {"recall_at_3": 0, "mrr_at_10": 0.0, "misses_at_3": []} for m in MODES}
    per_query = []
    for q in qs:
        row = {"id": q["id"], "query": q["query"], "gold": q["gold"]}
        for m in MODES:
            ranked = [h["section_id"] for h in r.search(q["query"], k=10, mode=m)]
            rank = next((i for i, sid in enumerate(ranked, 1) if sid in q["gold"]), None)
            res[m]["recall_at_3"] += bool(rank and rank <= 3)
            res[m]["mrr_at_10"] += 1.0 / rank if rank else 0.0
            if not (rank and rank <= 3):
                res[m]["misses_at_3"].append(q["id"])
            row[m] = {"top3": ranked[:3], "rank": rank}
        per_query.append(row)
    n = len(qs)
    for m in MODES:
        res[m]["recall_at_3"] = round(res[m]["recall_at_3"] / n, 4)
        res[m]["mrr_at_10"] = round(res[m]["mrr_at_10"] / n, 4)
    out = {"queries": n, "store": {k: r.entry.get(k) for k in ("edition", "count", "db_sha256", "source_sha256")},
           "caveat": "Queries and gold were written by the engineer from the same guideline document that is "
                     "searched; this measures findability of known sections, not clinical usefulness.",
           "metrics": res, "per_query": per_query}
    (ROOT / "reports" / "ocg_retrieval_eval.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8", newline="\n")
    lines = [f"# OCG retrieval eval ({n} queries, FY2027 guidelines, {r.entry.get('count')} sections)", "",
             f"> {out['caveat']}", "", "| Channel | recall@3 | MRR@10 | misses@3 |", "|---|---|---|---|"]
    for m in MODES:
        lines.append(f"| {m} | {res[m]['recall_at_3']:.3f} | {res[m]['mrr_at_10']:.3f} | {', '.join(res[m]['misses_at_3']) or '-'} |")
    lines += ["", "| Query | gold | fused top-3 |", "|---|---|---|"]
    for row in per_query:
        if not (row["fused"]["rank"] and row["fused"]["rank"] <= 3):
            lines.append(f"| {row['query']} | {', '.join(row['gold'])} | {', '.join(row['fused']['top3'])} |")
    (ROOT / "reports" / "ocg_retrieval_eval.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
