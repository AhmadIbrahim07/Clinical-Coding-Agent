"""
False-positive alert analysis (explains alert precision; fixes nothing).

    python scripts/alert_fp_analysis.py            # -> reports/alert_precision_analysis.md (+ .json)

Runs the pipeline on the 14-record fixture (source of the 0.45 alert precision in
reports/baseline_fixture.md) and on data/eval/synthetic_v1.jsonl, with every alert tagged by the
checker that raised it (ddi / allergy / dose / duplication / clinical). Tagging wraps the
orchestrator's checker instances in this process only; checker code and rules are unchanged.

An alert is a false positive when no expected (gold) alert of the same type covers its drugs -
the same rule the harness uses for alert_precision. Each one gets a first-pass observation from
simple, stated patterns; whether it is an over-alert or a missing gold label is a pharmacist's call.
"""
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("CLINICAL_AGENT_ENVIRONMENT", "test")

DATASETS = [("Fixture (14 records)", "data/eval/synthetic_fixture.jsonl"),
            ("synthetic_v1 (300 records)", "data/eval/synthetic_v1.jsonl")]
CHECKERS = ("ddi", "allergy", "dose", "duplication", "clinical")


# Alert types that describe the same clinical problem for the same drug (one is redundant).
SAME_PROBLEM = [{"renal_dose_adjustment", "drug_disease_contraindication"}]


def _catalog_route(drug):
    """Default route of the drug-catalog entry that carries the single max-daily-dose limit."""
    p = ROOT / "data" / "terminologies" / "rxnorm.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    items = data if isinstance(data, list) else list(data.values()) if isinstance(data, dict) else []
    for e in items:
        if isinstance(e, dict) and str(e.get("generic_name", "")).lower() == drug.lower():
            return e.get("default_route"), e.get("max_daily_dose_mg")
    return None


def observe(fp, gold, pred_alerts):
    """(classification, observation) for one false positive, from stated patterns only."""
    from src.evaluation import metrics
    drugs = {d.lower() for d in fp["drugs"]}
    matched = [a for a in pred_alerts if a is not fp
               and any(metrics._alert_matches(g, a, False) for g in gold.expected_alerts)
               and drugs & {d.lower() for d in a["drugs"]}]
    same = [a for a in matched if {a["alert_type"], fp["alert_type"]} in SAME_PROBLEM]
    if same:
        return ("over-alert: duplicate",
                f"Same drug and same problem already raised as the expected {same[0]['alert_type']} alert "
                "(two checkers report one problem).")
    if not fp.get("action_required", True) or fp["severity"] == "minor":
        also = f" The drug also has an expected {matched[0]['alert_type']} alert." if matched else ""
        return ("informational flag",
                "Minor / no action required (e.g. ISMP high-alert, controlled substance, look-alike/sound-alike). "
                "Counted because alert_precision scores every displayed alert." + also)
    if fp["alert_type"] == "maximum_dose_exceeded":
        cat = _catalog_route(fp["drugs"][0]) if fp["drugs"] else None
        detail = (f" The catalog limit ({cat[1]} mg/day) is for the {cat[0]} route; the record prescribes an oral "
                  "form." if cat and cat[0] and cat[0] != "oral" else "")
        return ("over-alert: one limit per drug",
                "The max-dose check uses one daily limit per drug, whatever the form or route." + detail)
    if [g for g in gold.expected_alerts if g.alert_type == fp["alert_type"]]:
        return ("over-alert: extra pair",
                "An expected alert of this type exists for other drugs; this one adds a further pair/drug.")
    if "ddinter" in (fp.get("source_reference") or "").lower():
        return ("gold label possibly missing",
                "Listed only by DDInter (development source). Needs a pharmacist decision: label it or suppress it.")
    return ("needs pharmacist review", "No pattern matched; check against the record.")


def analyse(path):
    from src.evaluation import harness, metrics
    from src.evaluation.schema import load_records
    recs = load_records(ROOT / path)
    orch = harness._orchestrator()
    checker_of = harness.instrument_checkers(orch)
    pairs, _, _ = harness.predict(recs, orch, checker_of)
    raised, hits, fps = Counter(), Counter(), []
    for gold, pred in pairs:
        for a in pred["alerts"]:
            ok = any(metrics._alert_matches(g, a, False) for g in gold.expected_alerts)
            raised[a["checker"]] += 1
            hits[a["checker"]] += ok
            if not ok:
                cls, obs = observe(a, gold, pred["alerts"])
                fps.append({"record_id": gold.record_id, **{k: a.get(k) for k in (
                    "checker", "alert_type", "severity", "drugs", "title", "source_reference", "action_required")},
                    "classification": cls, "observation": obs})
    n, k = sum(raised.values()), sum(hits.values())
    mod = [(a, any(metrics._alert_matches(g, a, False) for g in gold.expected_alerts))
           for gold, pred in pairs for a in pred["alerts"]
           if metrics.SEVERITY_ORDER[a["severity"]] >= metrics.SEVERITY_ORDER["moderate"]]
    return {"dataset": path, "records": len(recs), "alerts": n, "true_positive": k,
            "precision": round(k / n, 4) if n else None,
            "precision_moderate_plus": round(sum(h for _, h in mod) / len(mod), 4) if mod else None,
            "moderate_plus_alerts": len(mod),
            "by_checker": {c: {"raised": raised[c], "true_positive": hits[c], "false_positive": raised[c] - hits[c]}
                           for c in CHECKERS + tuple(sorted(set(raised) - set(CHECKERS)))},
            "false_positives": fps}


def _md(results):
    from src.terminology.loader import get_icd_catalog
    out = ["# Alert precision analysis", "",
           f"Generated by `scripts/alert_fp_analysis.py` (terminology backend: {get_icd_catalog().backend}). "
           "**No fixes are made here.** This document lists every false-positive alert so the 0.45 alert "
           "precision can be explained before anything is changed.", "",
           "- A *false positive* is a displayed alert that no expected (gold) alert of the same type covers. "
           "This is the same rule as `alert_precision` in `src/evaluation/metrics.py`.",
           "- `alert_precision` scores **every displayed alert**, including minor or informational flags "
           "(high-alert medication, look-alike/sound-alike, Beers). `alert_precision_moderate_plus` scores only "
           "moderate-or-worse alerts.",
           "- Classifications are a first pass from simple, stated patterns. Deciding whether a false positive "
           "is an over-alert or a missing gold label is a pharmacist's call. The gold labels are "
           "engineer-constructed and not clinically reviewed.", ""]
    for title, r in results:
        out += [f"## {title}", "",
                f"{r['alerts']} alerts, {r['true_positive']} matched an expected alert: "
                f"**precision {r['precision']}** (moderate+ only: {r['precision_moderate_plus']} over "
                f"{r['moderate_plus_alerts']} alerts).", "",
                "| Checker | Raised | True positive | False positive |", "|---|---|---|---|"]
        for c, v in r["by_checker"].items():
            out.append(f"| {c} | {v['raised']} | {v['true_positive']} | {v['false_positive']} |")
        cls = Counter(f["classification"] for f in r["false_positives"])
        out += ["", "False positives by classification: " + (", ".join(f"{k} {v}" for k, v in cls.most_common()) or "none"), ""]
        by_checker = defaultdict(list)
        for f in r["false_positives"]:
            by_checker[f["checker"]].append(f)
        for c in [x for x in r["by_checker"] if by_checker.get(x)]:
            out += [f"### {c} ({len(by_checker[c])} false positives)", "",
                    "| Alert | Severity | Drugs | Records | Source | Classification | Observation |",
                    "|---|---|---|---|---|---|---|"]
            groups = defaultdict(list)
            for f in by_checker[c]:
                key = (f["alert_type"], f["severity"], ", ".join(f["drugs"]), f["source_reference"] or "",
                       f["classification"], f["observation"], f["title"])
                groups[key].append(f["record_id"])
            for (at, sev, drugs, src, cl, obs, ttl), ids in sorted(groups.items(), key=lambda x: (-len(x[1]), x[0])):
                out.append(f"| {at}<br>{ttl} | {sev} | {drugs} | {len(ids)}: {', '.join(ids)} | {src[:90]} | {cl} | {obs} |")
            out.append("")
    return "\n".join(out) + "\n"


def main():
    results = [(t, analyse(p)) for t, p in DATASETS]
    out = ROOT / "reports" / "alert_precision_analysis.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_md(results), encoding="utf-8", newline="\n")
    out.with_suffix(".json").write_text(json.dumps(dict((p, r) for (_, p), (_, r) in zip(DATASETS, results)),
                                                   indent=2) + "\n", encoding="utf-8", newline="\n")
    for t, r in results:
        print(f"{t}: {r['alerts']} alerts, precision {r['precision']}, FP {r['alerts'] - r['true_positive']}")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
