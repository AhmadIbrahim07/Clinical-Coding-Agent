"""fixes-6 stop-condition checks: before (fixes-5) vs after dev checkpoints, note by note.
Also: info-aware alert precision, code changes per area and mechanism, laterality evidence sources.

Usage: python scripts/compare_fixes6.py data/build/fixes6_before/robustness_checkpoint.jsonl data/build/robustness_checkpoint.jsonl
Dev-only analysis script for the fixes-6 stop conditions (reads checkpoints, writes nothing)."""
import json, os, sys
from collections import Counter, defaultdict
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); os.chdir(ROOT)
from src.evaluation.robustness import generator as G
from src.evaluation.metrics import _alert_matches, SEVERE
from src.coding import plausibility as P
from src.terminology.loader import get_icd_catalog

cat = get_icd_catalog().current
conn = cat._conn()
TITLE = dict(conn.execute("SELECT code, title FROM codes"))


def load(p):
    L = Path(p).read_text(encoding="utf-8").splitlines()
    return json.loads(L[0]), {json.loads(x)["record_id"]: json.loads(x) for x in L[1:]}


hb, B = load(sys.argv[1]); ha, A = load(sys.argv[2])
assert hb["corpus_hash"] == ha["corpus_hash"], "corpus hash changed"
print("corpus", ha["corpus_hash"][:12], "code before", hb["code"], "after", ha["code"], "notes", len(B), len(A))
recs = {}
for s in G.corpus_specs(2000, 4101, "dev"):
    r, t = G.generate(s); recs[r.record_id] = (r, t)


def ov(a, b): return a[0] < b[1] and b[0] < a[1]


sev_lost, nonsev_lost, dx_lost, med_lost, viol = [], [], [], [], Counter()
top1 = defaultdict(lambda: [[0, 0], [0, 0]])
sev = [[0, 0], [0, 0]]
prec = {"before_all": [0, 0], "after_actionable": [0, 0], "after_all": [0, 0], "after_info": [0, 0]}
review = [set(), set()]; flag_only = [0, 0]
alert_moves = Counter()
code_changes = defaultdict(Counter)       # area -> mechanism
code_effect = Counter()                    # (mechanism, before_correct, after_correct)
code_examples = defaultdict(Counter)
lat_source = Counter(); lat_source_examples = defaultdict(list)
assert_changes = Counter(); changed_dx_notes = set()


def mechanism(bc, ac, text):
    bt = (TITLE.get(bc or "", "") or "").lower()
    if bc and ac is None and bc not in ("",):
        pass
    if ac == "I83.90":
        return "overlay_I83.90"
    if bc and P.lateral_axis_side(bc, cat):
        return "laterality"
    if any(w in bt for w in ("with pain", "with ulcer", "with inflammation")):
        return "symptom"
    if "coma" in bt:
        return "coma"
    return "other"


for rid, (rec, truth) in recs.items():
    b, a = B[rid], A[rid]
    text = rec.text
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
            if i == 0:
                prec["before_all"][0] += hit; prec["before_all"][1] += 1
            else:
                prec["after_all"][0] += hit; prec["after_all"][1] += 1
                k = "after_info" if pa["severity"] == "info" else "after_actionable"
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
    # alerts: severity moves per (type, drugs)
    kb = {(x["alert_type"], tuple(sorted(x["drugs"]))): x["severity"] for x in b["prediction"]["alerts"]}
    ka = {(x["alert_type"], tuple(sorted(x["drugs"]))): x["severity"] for x in a["prediction"]["alerts"]}
    for k in set(kb) | set(ka):
        if kb.get(k) != ka.get(k):
            alert_moves[(k[0], kb.get(k), ka.get(k))] += 1
    # diagnoses: code changes at the same span
    bd = {tuple(d["span"]): d for d in b["prediction"]["diagnoses"]}
    ad = {tuple(d["span"]): d for d in a["prediction"]["diagnoses"]}
    if [(d["text"], d["assertion"], d.get("code")) for d in b["prediction"]["diagnoses"]] != \
       [(d["text"], d["assertion"], d.get("code")) for d in a["prediction"]["diagnoses"]]:
        changed_dx_notes.add(rid)
    gold_at = {}
    for g in rec.diagnoses:
        if g.start is not None and g.code and g.assertion == "present":
            gold_at[(g.start, g.end)] = g.code
    for sp, d in ad.items():
        o = bd.get(sp)
        if o is None:
            continue
        if o["assertion"] != d["assertion"]:
            assert_changes[(o["assertion"], d["assertion"])] += 1
        bc, ac = o.get("code"), d.get("code")
        if bc != ac:
            mech = mechanism(bc, ac, text)
            code_changes[truth.area][mech] += 1
            gc = next((c for gs, c in gold_at.items() if ov(gs, sp)), None)
            code_effect[(mech, bc == gc if gc else None, ac == gc if gc else None)] += 1
            code_examples[mech][(d["text"][:40], bc, ac, gc)] += 1
    # laterality evidence sources of the final codes
    spans = [tuple(d["span"]) for d in a["prediction"]["diagnoses"]]
    for d in a["prediction"]["diagnoses"]:
        c = d.get("code")
        side = P.lateral_axis_side(c, cat) if c else None
        if side:
            sp = tuple(d["span"])
            src = P.side_documented(text, sp, [x for x in spans if x != sp], side)
            lat_source[src] += 1
            if src in ("heading", "side_cell") and len(lat_source_examples[src]) < 3:
                lat_source_examples[src].append((rid, d["text"], c))

print("violations after:", dict(viol) or "none")
print("severe alerts lost:", len(sev_lost), sev_lost[:5])
print("non-severe expected alerts lost:", len(nonsev_lost), nonsev_lost[:5])
print(f"severe recall before {sev[0][0]}/{sev[0][1]} after {sev[1][0]}/{sev[1][1]}")
print("gold dx lost:", len(dx_lost), dx_lost[:8]); print("gold meds lost:", len(med_lost), med_lost[:5])
f = lambda k: f"{prec[k][0]}/{prec[k][1]} = {prec[k][0]/max(1,prec[k][1]):.4f}"
print("alert precision before (all = actionable then):", f("before_all"))
print("alert precision after actionable:", f("after_actionable"), "| info alerts:", prec["after_info"][1],
      "matching gold:", prec["after_info"][0], "| all displayed:", f("after_all"))
print("alert moves (type, before, after):"); [print("  ", k, v) for k, v in alert_moves.most_common(12)]
print("review/hold before", len(review[0]), "after", len(review[1]), "new:", sorted(review[1]-review[0])[:10],
      "left:", sorted(review[0]-review[1])[:10])
print("review only flagged lines before", flag_only[0], "after", flag_only[1])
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
print("assertion changes at same span:", dict(assert_changes))
print("laterality evidence of final lateral codes:", dict(lat_source))
for k, v in lat_source_examples.items(): print("  ", k, v)
