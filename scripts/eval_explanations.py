"""
Explanation faithfulness eval (docs/adr/0005-guideline-rag.md). Synthetic data only.

    python scripts/eval_explanations.py [--model openai/gpt-oss-120b] [--n 50]
        -> reports/explanation_eval.json, reports/explanation_review.md
    python scripts/eval_explanations.py --exclude-from reports/explanation_eval.json --suffix _round2
        -> a FRESH sample: the next N coded diagnoses from records not used in that earlier run

Runs the pipeline on data/eval/synthetic_dev.jsonl as the synthetic tenant "eval-synthetic" with
LLM_EXPLANATIONS and OCG_GUIDELINE_EVIDENCE on (rewrite and selector off: coding stays the
deterministic baseline) until N coded diagnoses have an explanation attempt, and reports:
% explanations produced, % sentences with valid citations (before dropping), % rejected, drop
reasons, calls/tokens; 5 examples; and 10 explanations side by side with the cited passages for
manual review of SUPPORT - the validator checks ids and quotes, not whether a passage supports a
sentence. Daily quota / call cap -> exit 3, reported incomplete, never scored (resume: cached).
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TENANT = "eval-synthetic"
LIMITATION = ("A valid citation does not mean the cited passage supports the sentence: the validator checks "
              "that section ids were provided and that quotes are exact substrings of the note, not entailment. "
              "Support must be judged by a human (see the side-by-side review).")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="openai/gpt-oss-120b")
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--exclude-from", default=None,
                    help="an earlier explanation_eval json: its records are skipped (fresh sample)")
    ap.add_argument("--suffix", default="", help="output name suffix, e.g. _round2")
    a = ap.parse_args(argv)
    excluded = set()
    if a.exclude_from:
        prev = json.loads((ROOT / a.exclude_from).read_text(encoding="utf-8"))
        excluded = {it["record_id"] for it in prev["items"]}

    from src.config import settings
    settings.ENVIRONMENT = "test" if settings.ENVIRONMENT == "production" else settings.ENVIRONMENT
    settings.LLM_PROVIDER = "groq"
    settings.EXTERNAL_APIS_ENABLED = True
    settings.GROQ_MODEL = a.model
    settings.LLM_EXPLANATIONS = True
    settings.OCG_GUIDELINE_EVIDENCE = True
    settings.LLM_QUERY_REWRITE = False
    settings.LLM_CODE_SELECTOR = False
    settings.LLM_CACHE_PATH = ROOT / "data" / "build" / f"llm_cache_explain_{a.model.replace('/', '_')}.json"

    from src.coding.explain import _eligible
    from src.evaluation.harness import ensure_synthetic_tenant
    from src.evaluation.schema import load_records
    from src.knowledge.guidelines import get_guideline_retriever
    from src.llm import provider as P
    from src.llm.gate import llm_block_reason
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator

    records = load_records(ROOT / "data" / "eval" / "synthetic_dev.jsonl")
    ensure_synthetic_tenant(TENANT, records)
    why = llm_block_reason(TENANT)
    if why:
        raise SystemExit(f"LLM blocked: {why}")
    retr = get_guideline_retriever()
    orch = ClinicalPipelineOrchestrator()
    items = []
    try:
        for rec in records:
            if rec.record_id in excluded:
                continue
            r = orch.process_document(rec.text, date_of_service=rec.date_of_service, tenant_id=TENANT)
            for d in r.diagnoses:
                if _eligible(d) and len(items) < a.n:
                    items.append({"record_id": rec.record_id, "diagnosis": d.documented_text,
                                  "note_span": d.evidence[0].text if d.evidence else d.documented_text,
                                  "code": d.codes[0].code, "title": d.codes[0].title,
                                  "evidence_sections": [e.section_id for e in d.guideline_evidence],
                                  "explanation": d.explanation})
            if len(items) >= a.n:
                break
    except P.LLMBudgetExhausted as exc:
        out = ROOT / "reports" / f"explanation_eval{a.suffix}.incomplete.json"
        out.write_text(json.dumps({"incomplete": True, "reason": str(exc), "done": len(items),
                                   "usage": P.usage_snapshot()}, indent=2), encoding="utf-8")
        print(f"INCOMPLETE: {exc} - rerun later (cached calls are free)")
        return 3

    usage = P.usage_snapshot()
    if usage.get("errors"):
        print(f"INCOMPLETE: {int(usage['errors'])} LLM call(s) failed - rerun")
        return 3
    n = len(items)
    status = Counter((it["explanation"] or {}).get("status", "none") for it in items)
    kept = sum(len((it["explanation"] or {}).get("sentences", [])) for it in items)
    reasons = Counter(x["reason"] for it in items for x in (it["explanation"] or {}).get("dropped", []))
    valid = kept + reasons.get("over_limit", 0)
    total = valid + sum(v for k, v in reasons.items() if k != "over_limit")
    metrics = {
        "diagnoses": n,
        "explanations_produced_pct": round(100 * status["ok"] / n, 1) if n else None,
        "rejected_pct": round(100 * status["explanation_rejected"] / n, 1) if n else None,
        "unavailable": status["explanation_unavailable"],
        "sentences_total": total,
        "sentences_valid_citation_pct": round(100 * valid / total, 1) if total else None,
        "drop_reasons": dict(reasons),
        "llm_usage": usage,
    }
    out = {"dataset": "data/eval/synthetic_dev.jsonl", "tenant": TENANT, "model": a.model,
           "excluded_records_from": a.exclude_from, "excluded_records": len(excluded),
           "limitation": LIMITATION, "metrics": metrics, "items": items}
    (ROOT / "reports" / f"explanation_eval{a.suffix}.json").write_text(json.dumps(out, indent=2, default=str) + "\n",
                                                            encoding="utf-8", newline="\n")
    (ROOT / "reports" / f"explanation_eval{a.suffix}.incomplete.json").unlink(missing_ok=True)

    produced = [it for it in items if (it["explanation"] or {}).get("status") == "ok"]
    sample = f"next {n} coded diagnoses, excluding the {len(excluded)} records of {a.exclude_from}" if excluded         else f"first {n} coded diagnoses"
    md = [f"# Explanation review ({a.model}, synthetic_dev, {sample})", "", f"> {LIMITATION}", "",
          "| Metric | Value |", "|---|---|"]
    for k in ("diagnoses", "explanations_produced_pct", "rejected_pct", "unavailable", "sentences_total",
              "sentences_valid_citation_pct"):
        md.append(f"| {k} | {metrics[k]} |")
    md.append(f"| drop reasons | {dict(reasons) or '-'} |")
    md.append(f"| LLM usage | {int(usage['calls'])} calls, {int(usage['cache_hits'])} cache hits, "
              f"{int(usage['prompt_tokens'])} + {int(usage['completion_tokens'])} tokens |")
    md += ["", "## 10 explanations side by side with the cited passages (manual support review)", ""]
    for i, it in enumerate(produced[:10], 1):
        x = it["explanation"]
        md += [f"### {i}. {it['code']} {it['title']} ({it['record_id']})", "",
               f"**Note span:** \"{it['note_span']}\"", "", "**Explanation:**", ""]
        md += [f"- {s}" for s in x["sentences"]]
        for sid in [c for c in x["citations"] if c != "note"]:
            sec = retr.section(sid, exact=True) or {}
            text = (sec.get("text") or "")
            md += ["", f"**Cited passage OCG {sid}: {sec.get('heading')} (p. {sec.get('page')})**", "",
                   "> " + (text[:900] + (" ..." if len(text) > 900 else ""))]
        md += ["", "Supported? ☐ yes ☐ partly ☐ no", ""]
    (ROOT / "reports" / f"explanation_review{a.suffix}.md").write_text("\n".join(md) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(metrics, indent=2))
    for it in produced[:5]:
        print(f"\n{it['code']} {it['title']} | note: {it['note_span']!r}")
        for s in it["explanation"]["sentences"]:
            print("  -", s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
