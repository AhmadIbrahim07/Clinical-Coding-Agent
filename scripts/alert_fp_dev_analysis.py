"""
Dev-corpus false-positive alert analysis (fixes-5, ADR 0006). Analysis only: changes nothing.

    python scripts/alert_fp_dev_analysis.py --checkpoint data/build/robustness_checkpoint.jsonl
    python scripts/alert_fp_dev_analysis.py --dump <file.json>      # re-classify a saved dump

A false positive is a displayed alert that no expected (gold) alert of the same type covers: the rule of
alert_precision in src/evaluation/metrics.py. The checkpoint does not store rule ids, messages or
evidence, so every note with a false positive is re-run (flags off) to recover them.

Each false positive gets exactly one category, and each category is decided as either
  (i)  genuinely false: the rule fires wrongly (fixed with a general rule), or
  (ii) clinically real per its source, but not planted in the generator's gold (a gold-label gap).
Writes reports/alert_fp_dev_analysis.{json,md}.
"""
import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for k in ("CLINICAL_AGENT_EXTERNAL_APIS_ENABLED", "CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED",
          "CLINICAL_AGENT_ICD_RERANKER_ENABLED", "CLINICAL_AGENT_VISION_LLM_ENABLED"):
    os.environ[k] = "false"

CATEGORIES = {
    "ddinter_ungraded": ("ii", "DDInter pair with level 'Unknown' (not graded), shown as moderate",
                         "The pair is listed in DDInter; DDInter gives no severity. Unknown -> moderate, "
                         "action required, flagged 'not graded' is the Phase B design decision "
                         "(docs/PHASE_B_SUMMARY.md). The rule reports its source faithfully; whether these "
                         "pairs are clinically significant is a pharmacist decision, not a firing error."),
    "ddinter_graded": ("ii", "DDInter pair graded Major / Moderate / Minor, not planted",
                       "Graded in DDInter (e.g. omeprazole + warfarin, clarithromycin + atorvastatin, "
                       "amlodipine + simvastatin). The generator treats background drugs as interaction-free "
                       "because no bundled curated rule covers them, but DDInter does."),
    "informational_flag": ("ii", "ISMP high-alert / controlled substance / look-alike flag (minor)",
                           "Warfarin and tramadol are on the ISMP high-alert list, tramadol is DEA Schedule IV "
                           "and on the ISMP confused-names list (tramadol / trazodone). The generator never "
                           "plants informational flags; alert_precision scores every displayed alert."),
    "second_rule_same_fact": ("ii", "Drug-disease contraindication on the fact a planted alert already covers",
                              "Metformin / spironolactone with eGFR < 30 and lisinopril in pregnancy are label "
                              "contraindications; the generator plants one alert type per fact (renal / "
                              "pregnancy). Not merged: RB-20 (BRU-4) keeps two severe rules as two alerts, "
                              "each with its own override reason."),
    "renal_not_planted": ("ii", "Renal dose adjustment for a second drug in the scenario",
                          "Lisinopril at eGFR 22: label reduces the dose at CrCl <= 30. The hyperkalaemia "
                          "scenario plants the spironolactone renal alert only."),
    "duplication_generated": ("ii", "Therapeutic duplication the generator created",
                              "Statin scenarios plus a background statin: two atorvastatin prescriptions "
                              "(same ingredient) or atorvastatin + simvastatin (ATC C10AA). Real duplicates."),
    "max_dose_wrong_route": ("i", "Max daily dose limit of another route applied",
                             "The catalog limit for nitroglycerin (5 mg/day) is for its default route "
                             "(sublingual); the note prescribes an oral 6.5 mg capsule BD. One limit per drug, "
                             "whatever the route: the rule fires wrongly."),
    "lab_line_as_medication": ("i", "Lab lines read as medications ('Cr 1.2 mg/dL')",
                               "Under a Complaints heading that acts as the diagnosis section, lab rows with "
                               "'mg/dL' were parsed as unresolved drugs 'Cr /dL' and 'RBS /dL'; the duplicate-"
                               "ingredient check then matched their shared token 'dl'."),
}


def _ddinter_level(conn, rule_id):
    ids = re.findall(r"DDInter\d+", rule_id or "")
    if len(ids) != 2:
        return None
    r = conn.execute("SELECT level FROM interactions WHERE (ddinter_id_a=? AND ddinter_id_b=?) OR "
                     "(ddinter_id_a=? AND ddinter_id_b=?)", (ids[0], ids[1], ids[1], ids[0])).fetchone()
    return r[0] if r else None


def _limit_routes():
    k = json.loads((ROOT / "data" / "knowledge" / "drug_knowledge.json").read_text(encoding="utf-8"))
    return {e["ingredients"][0]: e.get("default_route") for e in k["entries"] if len(e["ingredients"]) == 1}


def categorize(note, a, conn) -> str:
    t, rid = a["alert_type"], a.get("rule_id") or ""
    if t == "drug_drug_interaction":
        if rid.startswith("ddinter:"):
            return "ddinter_ungraded" if _ddinter_level(conn, rid) == "Unknown" else "ddinter_graded"
        return "unclassified"
    if t in ("high_alert_medication", "look_alike_sound_alike"):
        return "informational_flag"
    if t == "drug_disease_contraindication":
        return "second_rule_same_fact"
    if t == "renal_dose_adjustment":
        return "renal_not_planted"
    if t == "therapeutic_duplication":
        meds = {m["generic"].lower(): m for m in note["meds"]}
        conc = re.compile(r"(?i)\d\s*(?:mg|g|mmol|[uµ]mol|meq)\s*/\s*d?l(?![a-z])")   # a lab concentration
        if any(d.lower() in meds and conc.search(meds[d.lower()]["raw"]) for d in a["drugs"]):
            return "lab_line_as_medication"
        return "duplication_generated"
    if t == "maximum_dose_exceeded":
        meds = {m["generic"].lower(): m for m in note["meds"]}
        m = meds.get(a["drugs"][0].lower()) if a["drugs"] else None
        limit_route = _limit_routes().get(a["drugs"][0].lower()) if a["drugs"] else None
        if m and m.get("route") and limit_route and m["route"] != limit_route:
            return "max_dose_wrong_route"
    return "unclassified"


def dump_notes(checkpoint: Path):
    from src.evaluation import harness
    from src.evaluation.metrics import _alert_matches
    from src.evaluation.robustness import generator as G
    lines = checkpoint.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    rows = {json.loads(x)["record_id"]: json.loads(x) for x in lines[1:]}
    notes = {}
    for s in G.corpus_specs(header["n"], seed=header["seed"], profile=header["profile"]):
        rec, truth = G.generate(s)
        notes[rec.record_id] = (rec, truth)
    todo = [rid for rid, r in rows.items() if r.get("prediction") and any(
        not any(_alert_matches(g, a, False) for g in notes[rid][0].expected_alerts) for a in r["prediction"]["alerts"])]
    orch = harness._orchestrator()
    out = []
    for i, rid in enumerate(todo, 1):
        rec, truth = notes[rid]
        res = orch.process_document(rec.text, document_id=f"rb-{rid}", date_of_service=rec.date_of_service)
        meds = [{"generic": m.generic_name, "raw": m.raw_text, "route": m.route, "rxcui": m.rxnorm_cui} for m in res.medications]
        alerts = []
        for a in res.safety_alerts:
            pa = {"alert_type": a.alert_type.value, "severity": a.severity.value, "drugs": list(a.implicated_drugs)}
            alerts.append({**pa, "fp": not any(_alert_matches(g, pa, False) for g in rec.expected_alerts),
                           "rule_id": a.rule_id, "title": a.title, "message": a.message,
                           "conditions": list(a.implicated_conditions), "source": a.source_reference})
        out.append({"record_id": rid, "area": truth.area, "scenario": truth.scenario_id, "patient": truth.patient,
                    "meds": meds, "alerts": alerts,
                    "gold_alerts": [{"alert_type": g.alert_type, "drugs": list(g.drugs)} for g in rec.expected_alerts]})
        if i % 100 == 0:
            print(f"{i}/{len(todo)}", flush=True)
    return header, out


def build(header, dump):
    conn = sqlite3.connect(str(ROOT / "data" / "build" / "ddinter_202611.sqlite"))
    cats = defaultdict(list)
    by_rule = Counter()
    total = tp = 0
    for n in dump:
        for a in n["alerts"]:
            total += 1
            if not a["fp"]:
                tp += 1
                continue
            c = categorize(n, a, conn)
            cats[c].append((n, a))
            by_rule[(a["alert_type"], a["severity"], (a.get("rule_id") or "").split(":")[0],
                     " + ".join(sorted(d.lower() for d in a["drugs"])))] += 1
    fp = sum(len(v) for v in cats.values())
    rep = {"corpus": header, "false_positives": fp, "categories": []}
    for c, items in sorted(cats.items(), key=lambda kv: -len(kv[1])):
        kind, label, evidence = CATEGORIES.get(c, ("?", c, "not classified"))
        ex = []
        seen = set()
        for n, a in items:
            key = (a["title"], n["scenario"])
            if key in seen:
                continue
            seen.add(key)
            ex.append({"record_id": n["record_id"], "alert_type": a["alert_type"], "severity": a["severity"],
                       "rule_id": a.get("rule_id"), "title": a["title"], "reason": (a["message"] or "")[:200],
                       "gold": n["gold_alerts"]})
            if len(ex) == 3:
                break
        rep["categories"].append({"id": c, "decision": kind, "label": label, "count": len(items),
                                  "by_type": dict(Counter(a["alert_type"] for _, a in items)),
                                  "evidence": evidence, "examples": ex})
    rep["by_rule"] = [{"alert_type": k[0], "severity": k[1], "source": k[2], "drugs": k[3], "count": v}
                      for k, v in by_rule.most_common()]
    return rep


def to_md(rep) -> str:
    c = rep["corpus"]
    L = ["# Dev false-positive alert analysis (fixes-5)", "",
         f"Corpus `{c['corpus_hash'][:12]}` ({c['profile']}, seed {c['seed']}, {c['n']} notes), pipeline fingerprint "
         f"`{c['code']}`, flags off. Generated by `scripts/alert_fp_dev_analysis.py`; analysis only.", "",
         f"**{rep['false_positives']} false-positive alerts.** (i) = the rule fires wrongly (fixed with a general "
         "rule); (ii) = real per its source but not planted in the generator's gold (gold-label gap, not changed; "
         "the generator and corpus hash are unchanged).", "",
         "| Category | Decision | Count | Share | Alert types |", "|---|:-:|---:|---:|---|"]
    for k in rep["categories"]:
        L.append(f"| {k['label']} | ({k['decision']}) | {k['count']} | {100 * k['count'] / rep['false_positives']:.1f}% | "
                 + ", ".join(f"{t} {n}" for t, n in k["by_type"].items()) + " |")
    for k in rep["categories"]:
        L += ["", f"## {k['label']} ({k['count']}, decision ({k['decision']}))", "", k["evidence"], ""]
        for e in k["examples"]:
            L.append(f"- `{e['record_id']}` {e['alert_type']} / {e['severity']} / rule `{e['rule_id']}`: "
                     f"{e['title']}. Reason: {e['reason']} Gold: "
                     + (", ".join(f"{g['alert_type']} {'+'.join(g['drugs'])}" for g in e["gold"]) or "none"))
    L += ["", "## By alert type, severity, source and drugs", "", "| Type | Severity | Source | Drugs | Count |",
          "|---|---|---|---|---:|"]
    L += [f"| {r['alert_type']} | {r['severity']} | {r['source']} | {r['drugs']} | {r['count']} |" for r in rep["by_rule"]]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", default=str(ROOT / "data" / "build" / "robustness_checkpoint.jsonl"))
    ap.add_argument("--dump", help="classify a saved dump instead of re-running the notes")
    ap.add_argument("--save-dump", help="write the re-run dump here")
    ap.add_argument("--out", default=str(ROOT / "reports" / "alert_fp_dev_analysis"))
    args = ap.parse_args()
    if args.dump:
        d = json.loads(Path(args.dump).read_text(encoding="utf-8"))
        header, dump = d["header"], d["notes"]
    else:
        header, dump = dump_notes(Path(args.checkpoint))
        if args.save_dump:
            Path(args.save_dump).write_text(json.dumps({"header": header, "notes": dump}), encoding="utf-8")
    rep = build(header, dump)
    Path(args.out + ".json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    Path(args.out + ".md").write_text(to_md(rep), encoding="utf-8")
    print(f"{rep['false_positives']} false positives; " +
          "; ".join(f"{k['id']} {k['count']}" for k in rep["categories"]))
