"""fixes-7 stop-condition checks: before (fixes-6) vs after dev checkpoints, note by note.
Also: info-aware alert precision, code changes per area and mechanism (from the after run's dx_flags), the
fixes-6 side changes (33 still wrong + 18 without gold) followed into fixes-7, and selected non-billable codes.

Usage: python scripts/compare_fixes7.py data/build/fixes6_before/robustness_checkpoint.jsonl \
           data/build/fixes7_before/robustness_checkpoint.jsonl data/build/robustness_checkpoint.jsonl
Dev-only analysis script for the fixes-7 stop conditions (reads checkpoints, writes nothing)."""
import json, os, re, sys
from collections import Counter, defaultdict
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); os.chdir(ROOT)
from src.evaluation.robustness import generator as G
from src.evaluation.metrics import _alert_matches, SEVERE
from src.coding import plausibility as P
from src.terminology.loader import get_icd_catalog

cat = get_icd_catalog().current
BILLABLE = dict(cat._conn().execute("SELECT code, billable FROM codes"))
OTITIS_Q = ("serous", "suppurative", "nonsuppurative", "allergic", "mucoid", "sanguinous")


def load(p):
    L = Path(p).read_text(encoding="utf-8").splitlines()
    return json.loads(L[0]), {json.loads(x)["record_id"]: json.loads(x) for x in L[1:]}


h6, B6 = load(sys.argv[1]); hb, B = load(sys.argv[2]); ha, A = load(sys.argv[3])
assert hb["corpus_hash"] == ha["corpus_hash"] == h6["corpus_hash"], "corpus hash changed"
print("corpus", ha["corpus_hash"][:12], "code fixes-5", h6["code"], "before (fixes-6)", hb["code"], "after", ha["code"],
      "notes", len(B6), len(B), len(A))
recs = {}
for s in G.corpus_specs(2000, 4101, "dev"):
    r, t = G.generate(s); recs[r.record_id] = (r, t)


def ov(a, b): return a[0] < b[1] and b[0] < a[1]


def gold_at(rec):
    return {(g.start, g.end): g.code for g in rec.diagnoses if g.start is not None and g.code and g.assertion == "present"}


def mechanism(flags):
    q = next((f for f in flags if f.startswith("ADVISORY_QUALIFIER_NOT_DOCUMENTED")), "")
    rep = [f for f in flags if f.startswith("ADVISORY_REPLACED_FROM_CATALOG")]
    reasons = re.findall(r"\(([a-z\- ]+)\)", q)
    if any(r in OTITIS_Q for r in reasons):
        return "otitis_qualifier"
    if rep:
        src = rep[0].split(":", 1)[1].split("->")[0].strip()
        if not BILLABLE.get(src, 1):
            return "nonbillable_side_resolution"
        if "laterality" in reasons:
            return "catalog_sibling_side"
        if any(r in P.SYMPTOM_QUALIFIERS for r in reasons):
            return "catalog_sibling_symptom"
        return "catalog_other"
    if "non-billable" in reasons:
        return "nonbillable_skipped"
    if "laterality" in reasons:
        return "laterality_retrieved_sibling"
    if any(r in P.SYMPTOM_QUALIFIERS for r in reasons):
        return "symptom_retrieved"
    return "other"


sev_lost, nonsev_lost, dx_lost, med_lost, viol = [], [], [], [], Counter()
top1 = defaultdict(lambda: [[0, 0], [0, 0]])
sev = [[0, 0], [0, 0]]
prec = {"before_actionable": [0, 0], "before_all": [0, 0], "after_actionable": [0, 0], "after_all": [0, 0],
        "after_info": [0, 0]}
review = [set(), set()]; flag_only = [0, 0]
reason_gain, reason_loss = Counter(), Counter()
code_changes = defaultdict(Counter); code_effect = Counter(); code_examples = defaultdict(Counter)
removed_dx, added_dx = Counter(), Counter(); changed_dx_notes = set()
nonbillable_sel = [Counter(), Counter()]; catalog_selected = Counter()

for rid, (rec, truth) in recs.items():
    b, a = B[rid], A[rid]
    for v in a["violations"]:
        viol[v["id"]] += 1
    for i, row in enumerate((b, a)):
        p = row["prediction"]
        if p["overall_status"] != "ready_for_quick_approval":
            review[i].add(rid)
        rs = row.get("routing_reasons") or []
        flag_only[i] += bool(rs) and all(x.startswith("uninterpreted_lines") for x in rs)
        for pa in p["alerts"]:
            hit = any(_alert_matches(g, pa, False) for g in rec.expected_alerts)
            tag = "before" if i == 0 else "after"
            prec[f"{tag}_all"][0] += hit; prec[f"{tag}_all"][1] += 1
            k = f"{tag}_actionable" if pa["severity"] != "info" else ("after_info" if i else None)
            if k:
                prec[k][0] += hit; prec[k][1] += 1
        for g in rec.diagnoses:
            if g.assertion != "present" or not g.code or g.start is None:
                continue
            m = [d for d in p["diagnoses"] if ov(tuple(d["span"]), (g.start, g.end))]
            top1[truth.area][i][1] += 1
            top1[truth.area][i][0] += any((d.get("code") or "") == g.code for d in m)
        for g in rec.expected_alerts:
            if g.min_severity in SEVERE:
                sev[i][1] += 1
                sev[i][0] += any(_alert_matches(g, pa, True) for pa in p["alerts"])
        for d in p["diagnoses"]:
            c = d.get("code")
            if c and not BILLABLE.get(c, 1):
                nonbillable_sel[i][c] += 1
    rb, ra = set(b.get("routing_reasons") or []), set(a.get("routing_reasons") or [])
    for x in ra - rb: reason_gain[x.split(":")[0] if not x.startswith("rule_flag") else x] += 1
    for x in rb - ra: reason_loss[x.split(":")[0] if not x.startswith("rule_flag") else x] += 1
    for g in rec.expected_alerts:
        hb_ = any(_alert_matches(g, pa, True) for pa in b["prediction"]["alerts"])
        ha_ = any(_alert_matches(g, pa, True) for pa in a["prediction"]["alerts"])
        if hb_ and not ha_:
            (sev_lost if g.min_severity in SEVERE else nonsev_lost).append((rid, g.alert_type, g.min_severity, g.drugs))
    for g in rec.diagnoses:
        fb = any(ov(tuple(d["span"]), (g.start, g.end)) and d["assertion"] == g.assertion for d in b["prediction"]["diagnoses"])
        fa = any(ov(tuple(d["span"]), (g.start, g.end)) and d["assertion"] == g.assertion for d in a["prediction"]["diagnoses"])
        if fb and not fa:
            dx_lost.append((rid, g.text, g.assertion))
    for g in rec.medications:
        fb = any(m["generic_name"].lower() == g.generic_name.lower() for m in b["prediction"]["medications"])
        fa = any(m["generic_name"].lower() == g.generic_name.lower() for m in a["prediction"]["medications"])
        if fb and not fa:
            med_lost.append((rid, g.generic_name))
    bd = {tuple(d["span"]): d for d in b["prediction"]["diagnoses"]}
    ad = {tuple(d["span"]): d for d in a["prediction"]["diagnoses"]}
    if [(d["text"], d["assertion"], d.get("code")) for d in b["prediction"]["diagnoses"]] != \
       [(d["text"], d["assertion"], d.get("code")) for d in a["prediction"]["diagnoses"]]:
        changed_dx_notes.add(rid)
    for sp in set(bd) - set(ad): removed_dx[(bd[sp]["text"][:40], bd[sp].get("code"))] += 1
    for sp in set(ad) - set(bd): added_dx[(ad[sp]["text"][:40], ad[sp].get("code"))] += 1
    flags_at = {tuple(x["span"]): x for x in a.get("dx_flags") or []}
    for sp, x in flags_at.items():
        if x.get("match_type") == "catalog_sibling":
            catalog_selected[truth.area] += 1
    ga = gold_at(rec)
    for sp, d in ad.items():
        o = bd.get(sp)
        if o is None or o.get("code") == d.get("code"):
            continue
        mech = mechanism((flags_at.get(sp) or {}).get("flags", []))
        code_changes[truth.area][mech] += 1
        gc = next((c for gs, c in ga.items() if ov(gs, sp)), None)
        code_effect[(mech, (o.get("code") == gc) if gc else None, (d.get("code") == gc) if gc else None)] += 1
        code_examples[mech][(d["text"][:40], o.get("code"), d.get("code"), gc)] += 1

# ---- the fixes-6 side changes (fixes6_before -> fixes7_before), followed into fixes-7
tracker = Counter(); tracker_ex = defaultdict(Counter)
for rid, (rec, truth) in recs.items():
    b6 = {tuple(d["span"]): d for d in B6[rid]["prediction"]["diagnoses"]}
    ga = gold_at(rec)
    for d in B[rid]["prediction"]["diagnoses"]:
        sp = tuple(d["span"]); o = b6.get(sp)
        if o is None or o.get("code") == d.get("code") or d.get("code") == "I83.90":
            continue                                  # fixes-6 overlay changes are not side changes
        if not (o.get("code") and P.lateral_axis_side(o["code"], cat)):
            continue
        gc = next((c for gs, c in ga.items() if ov(gs, sp)), None)
        cls = "no_gold" if gc is None else ("wrong" if d.get("code") != gc else "right")
        if cls == "right":
            continue
        now = [x for x in A[rid]["prediction"]["diagnoses"] if ov(tuple(x["span"]), sp)]
        now_codes = tuple(x.get("code") for x in now)
        if cls == "wrong":
            out = "fixed" if gc in now_codes else "still wrong"
        else:
            out = "fragment gone" if not now else ("unchanged" if now_codes == (d.get("code"),) else "changed")
        tracker[(cls, out)] += 1
        tracker_ex[(cls, out)][(d["text"][:30], o.get("code"), d.get("code"), now_codes, gc)] += 1

print("violations after:", dict(viol) or "none")
print("severe alerts lost:", len(sev_lost), sev_lost[:5])
print("non-severe expected alerts lost:", len(nonsev_lost), nonsev_lost[:5])
print(f"severe recall before {sev[0][0]}/{sev[0][1]} after {sev[1][0]}/{sev[1][1]}")
print("gold dx lost:", len(dx_lost), dx_lost[:8]); print("gold meds lost:", len(med_lost), med_lost[:5])
f = lambda k: f"{prec[k][0]}/{prec[k][1]} = {prec[k][0]/max(1,prec[k][1]):.4f}"
print("alert precision actionable before", f("before_actionable"), "after", f("after_actionable"))
print("alert precision all displayed before", f("before_all"), "after", f("after_all"),
      "| info alerts after:", prec["after_info"][1], "matching gold:", prec["after_info"][0])
print("review/hold before", len(review[0]), "after", len(review[1]), "new:", sorted(review[1]-review[0])[:10],
      "left:", sorted(review[0]-review[1])[:10])
print("review only flagged lines before", flag_only[0], "after", flag_only[1])
print("routing reasons gained (notes):", reason_gain.most_common(10))
print("routing reasons lost (notes):", reason_loss.most_common(10))
allb = [0, 0]; alla = [0, 0]
for area, (bb, aa) in sorted(top1.items()):
    allb[0] += bb[0]; allb[1] += bb[1]; alla[0] += aa[0]; alla[1] += aa[1]
    d = 100 * (aa[0] / aa[1] - bb[0] / bb[1])
    print(f"  {area:12s} top1 {100*bb[0]/bb[1]:5.1f} -> {100*aa[0]/aa[1]:5.1f} ({d:+.1f}){'  <-- DROP > 1' if d < -1 else ''}")
print(f"  ALL top1 {100*allb[0]/allb[1]:.2f} -> {100*alla[0]/alla[1]:.2f}  ({allb[0]}/{allb[1]} -> {alla[0]}/{alla[1]})")
print("notes with changed diagnoses:", len(changed_dx_notes))
print("code changes per area/mechanism:")
for area in sorted(code_changes): print("  ", area, dict(code_changes[area]))
print("code change effect (mechanism, before correct, after correct):")
for k, v in sorted(code_effect.items(), key=lambda x: -x[1]): print("  ", k, v)
for mech, c in code_examples.items():
    print("examples", mech); [print("    ", k, v) for k, v in c.most_common(8)]
print("diagnoses removed (span gone):", sum(removed_dx.values()), removed_dx.most_common(10))
print("diagnoses added (new span):", sum(added_dx.values()), added_dx.most_common(10))
print("selected codes injected from the catalog per area:", dict(catalog_selected))
print("selected non-billable codes before", sum(nonbillable_sel[0].values()), dict(nonbillable_sel[0].most_common(8)),
      "after", sum(nonbillable_sel[1].values()), dict(nonbillable_sel[1].most_common(8)))
print("fixes-6 side changes followed into fixes-7 (class, outcome):")
for k, v in sorted(tracker.items()): print("  ", k, v)
for k, c in tracker_ex.items():
    print("  examples", k); [print("      ", x, v) for x, v in c.most_common(8)]
