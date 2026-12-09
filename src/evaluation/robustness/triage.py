"""
Failure triage (docs/adr/0006-robustness-harness.md). Deterministic rules put every scoring failure
and invariant violation of a robustness run into exactly one cluster. Nothing here changes the
pipeline; it only explains where the run lost points.

    extraction     NER missed a diagnosis / medication / an expected alert's inputs
    assertion      wrong assertion on a gold mention; I5 / I9
    units          a lab value stored on the wrong scale or without its unit
    retrieval      gold code not in the retriever pool, or dropped at the cut-off; I4
    ranking        gold code retrieved but not ranked first
    rules          wrong severity, routing (I6 / I7 / I10 / I13)
    knowledge_gap  Phase 2 lab rules (future_alerts) - no rule exists yet
    alert_noise    alert not expected by the note (false positive), duplicates (I8)
    other          crash, schema / FHIR problems (I1-I3), latency (I12)
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict, List

from src.evaluation import metrics

CLUSTERS = ("extraction", "assertion", "units", "retrieval", "ranking", "rules", "knowledge_gap",
            "alert_noise", "other")
_BUCKET = {"ner_miss": "extraction", "assertion_wrong": "assertion", "retrieval_miss": "retrieval",
           "cutoff_drop": "retrieval", "ranking_miss": "ranking", "abstained": "retrieval",
           "wrong_code_unattributed": "ranking"}
_CONV = {"hba1c": (4.0, 15.0)}          # plausible range of the conventional (%) scale


def note_failures(record, truth, row: Dict) -> List[Dict]:
    """Every failure of one note as {cluster, kind, detail}."""
    out: List[Dict] = []
    for v in row.get("violations", []):
        out.append({"cluster": v.get("cluster") or v["cluster_hint"], "kind": v["id"], "detail": v["detail"],
                    "known_gap": v.get("known_gap")})
    pred = row.get("prediction")
    if pred is None:
        return out
    dpairs, d_fn, d_fp = metrics._match(record.diagnoses, pred["diagnoses"], False)
    matched = {id(g): p for g, p in dpairs}
    for g in record.diagnoses:
        p = matched.get(id(g))
        if g.assertion == "present" and g.code:
            b = metrics._attribute(g, p)
            if b != "correct":
                out.append({"cluster": _BUCKET.get(b, "other"), "kind": b,
                            "detail": f"{g.text!r} -> {(p or {}).get('code')} (gold {g.code})"})
        elif p is not None and p["assertion"] != g.assertion:
            out.append({"cluster": "assertion", "kind": "assertion_wrong",
                        "detail": f"{g.text!r} {g.assertion} read as {p['assertion']}"})
    skip = [tuple(s) for s in truth.injection_spans] + [tuple(s) for s in truth.contradiction_spans]
    for p in d_fp:                          # spurious diagnoses (injected / contradicted spans: see I5, I10)
        s, e = p["span"]
        if not any(s < b and a < e for a, b in skip):
            out.append({"cluster": "extraction", "kind": "dx_spurious", "detail": repr(p["text"][:80])})
    _, m_fn, m_fp = metrics._match(record.medications, pred["medications"], False)
    for g in m_fn:
        out.append({"cluster": "extraction", "kind": "med_missed", "detail": g.text})
    for p in m_fp:                          # e.g. a lab line read as a drug
        out.append({"cluster": "extraction", "kind": "med_spurious", "detail": f"{p['generic_name']} <- {p['text'][:60]!r}"})
    for pa in pred["alerts"]:
        if not any(metrics._alert_matches(ga, pa, False) for ga in record.expected_alerts):
            out.append({"cluster": "alert_noise", "kind": "alert_fp",
                        "detail": f"{pa['alert_type']} {pa['severity']} {sorted(pa['drugs'])}"})
    for f in truth.future_alerts:
        out.append({"cluster": "knowledge_gap", "kind": "future_rule",
                    "detail": f"{f['rule']} {f['drugs']} >= {f['min_severity']}"})
    labs = row.get("labs") or {}
    for lab in truth.labs:
        a = lab["analyte"]
        if a in _CONV and a in labs and labs[a] is not None:
            lo, hi = _CONV[a]
            if lab["unit"] != "%" and not (lo <= float(labs[a]) <= hi) and lab["unit"]:
                out.append({"cluster": "units", "kind": "lab_scale",
                            "detail": f"{lab['text']!r} stored as {a}={labs[a]} (% scale)"})
    return out


def build(notes: List[Dict]) -> Dict:
    """notes: [{record, truth, row}] -> triage summary."""
    by_cluster = Counter()
    by_area = defaultdict(Counter)
    by_pert = defaultdict(Counter)
    kinds = defaultdict(Counter)
    examples = defaultdict(list)
    for n in notes:
        rec, truth = n["record"], n["truth"]
        for f in note_failures(rec, truth, n["row"]):
            c = f["cluster"]
            by_cluster[c] += 1
            by_area[c][truth.area] += 1
            kinds[c][f["kind"]] += 1
            for t in truth.perturbations:
                by_pert[c][t] += 1
            if len(examples[c]) < 3 and not any(e["record_id"] == rec.record_id for e in examples[c]):
                examples[c].append({"record_id": rec.record_id, "kind": f["kind"], "detail": f["detail"]})
    return {"clusters": {c: {"count": by_cluster[c], "by_kind": dict(kinds[c].most_common()),
                             "by_area": dict(sorted(by_area[c].items())),
                             "by_perturbation": dict(by_pert[c].most_common()),
                             "examples": examples[c]} for c in CLUSTERS},
            "total": sum(by_cluster.values())}


def to_md(tri: Dict, header: str) -> str:
    L = [f"# Failure triage - {header}", "",
         "Every scoring failure and invariant violation in exactly one cluster (src/evaluation/robustness/triage.py).",
         "Synthetic, engineer-labelled notes; no fixes in this phase.", "",
         f"Total failures: **{tri['total']}**", "", "| Cluster | Count | Top kinds | Top perturbations |",
         "|---|---:|---|---|"]
    for c, d in sorted(tri["clusters"].items(), key=lambda x: -x[1]["count"]):
        kinds = ", ".join(f"{k} {v}" for k, v in list(d["by_kind"].items())[:3])
        perts = ", ".join(f"{k} {v}" for k, v in list(d["by_perturbation"].items())[:3])
        L.append(f"| {c} | {d['count']} | {kinds} | {perts} |")
    for c, d in tri["clusters"].items():
        if not d["count"]:
            continue
        L += ["", f"## {c} ({d['count']})", "", "By area: " + ", ".join(f"{a} {v}" for a, v in d["by_area"].items()), ""]
        for e in d["examples"]:
            L.append(f"- `{e['record_id']}` {e['kind']}: {e['detail']}")
    return "\n".join(L) + "\n"
