"""fixes-8 stop-condition checks: before (fixes-7) vs after dev checkpoints, note by note.
Also: selected non-billable codes before / after, RB-41 resolutions by rule (from the after run's dx_flags),
statuses of resolved / flagged diagnoses, review routing, per-area top-1 and a deterministic sample of 20
resolutions for manual review.

Usage: python scripts/compare_fixes8.py data/build/fixes8_before/robustness_checkpoint.jsonl \
           data/build/robustness_checkpoint.jsonl
Dev-only analysis script for the fixes-8 stop conditions (reads checkpoints, writes nothing)."""
import json, os, re, sys
from collections import Counter, defaultdict
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); os.chdir(ROOT)
from src.evaluation.robustness import generator as G
from src.evaluation.metrics import _alert_matches, SEVERE
from src.terminology.loader import get_icd_catalog

cat = get_icd_catalog().current
BILLABLE = dict(cat._conn().execute("SELECT code, billable FROM codes"))
RESOLVED, NEEDS = "ADVISORY_NONBILLABLE_RESOLVED", "nonbillable_needs_specificity"


def load(p):
    L = Path(p).read_text(encoding="utf-8").splitlines()
    return json.loads(L[0]), {json.loads(x)["record_id"]: json.loads(x) for x in L[1:]}


hb, B = load(sys.argv[1]); ha, A = load(sys.argv[2])
assert hb["corpus_hash"] == ha["corpus_hash"], "corpus hash changed"
print("corpus", ha["corpus_hash"][:12], "before (fixes-7)", hb["code"], "after", ha["code"], "notes", len(B), len(A))
recs = {}
for s in G.corpus_specs(2000, 4101, "dev"):
    r, t = G.generate(s); recs[r.record_id] = (r, t)


def ov(a, b): return a[0] < b[1] and b[0] < a[1]


def gold_at(rec):
    return {(g.start, g.end): g.code for g in rec.diagnoses if g.start is not None and g.code and g.assertion == "present"}


def line_of(text, sp):
    s = text.rfind("\n", 0, sp[0]) + 1
    e = text.find("\n", sp[1])
    return text[s:len(text) if e < 0 else e].strip()


sev_lost, nonsev_lost, dx_lost, med_lost, viol = [], [], [], [], Counter()
top1 = defaultdict(lambda: [[0, 0], [0, 0]])
sev = [[0, 0], [0, 0]]
review = [set(), set()]; flag_only = [0, 0]
reason_gain, reason_loss = Counter(), Counter()
nb_sel = [Counter(), Counter()]; nb_unflagged_after = Counter()
by_rule = Counter(); by_rule_code = defaultdict(Counter); rule_area = defaultdict(Counter)
effect = Counter(); statuses = defaultdict(Counter); resolutions = []
code_changes_other = Counter(); changed_notes = set(); removed_dx, added_dx = Counter(), Counter()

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
                nb_sel[i][c] += 1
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
        changed_notes.add(rid)
    for sp in set(bd) - set(ad): removed_dx[(bd[sp]["text"][:40], bd[sp].get("code"))] += 1
    for sp in set(ad) - set(bd): added_dx[(ad[sp]["text"][:40], ad[sp].get("code"))] += 1
    flags_at = {tuple(x["span"]): x for x in a.get("dx_flags") or []}
    ga = gold_at(rec)
    for sp, d in ad.items():
        fx = flags_at.get(sp) or {}
        fl = fx.get("flags", [])
        gc = next((c for gs, c in ga.items() if ov(gs, sp)), None)
        o = bd.get(sp) or {}
        res = next((f for f in fl if f.startswith(RESOLVED)), None)
        need = next((f for f in fl if f.startswith(NEEDS)), None)
        c = d.get("code")
        if c and not BILLABLE.get(c, 1) and not need:
            nb_unflagged_after[c] += 1
        if res:
            m = re.match(rf"{RESOLVED}: (.+) \((rule \d)\)$", res)
            path, rule = m.group(1).split(" -> "), m.group(2)
            by_rule[rule] += 1; by_rule_code[rule][f"{path[0]} -> {path[-1]}"] += 1; rule_area[truth.area][rule] += 1
            statuses[rule][(fx.get("status"), fx.get("code_status"))] += 1
            effect[(rule, o.get("code") == gc if gc else None, c == gc if gc else None)] += 1
            resolutions.append({"rid": rid, "area": truth.area, "text": d["text"], "line": line_of(rec.text, sp),
                                "before": o.get("code"), "after": c, "rule": rule, "path": " -> ".join(path),
                                "gold": gc, "status": fx.get("status")})
        elif need:
            by_rule["rule 3"] += 1; by_rule_code["rule 3"][c] += 1; rule_area[truth.area]["rule 3"] += 1
            statuses["rule 3"][(fx.get("status"), fx.get("code_status"))] += 1
        elif o and o.get("code") != c:
            code_changes_other[(d["text"][:40], o.get("code"), c, gc)] += 1

print("violations after:", dict(viol) or "none")
print("severe alerts lost:", len(sev_lost), sev_lost[:5])
print("non-severe expected alerts lost:", len(nonsev_lost), nonsev_lost[:5])
print(f"severe recall before {sev[0][0]}/{sev[0][1]} after {sev[1][0]}/{sev[1][1]}")
print("gold dx lost:", len(dx_lost), dx_lost[:8]); print("gold meds lost:", len(med_lost), med_lost[:5])
print("review/hold before", len(review[0]), "after", len(review[1]), "new:", sorted(review[1] - review[0])[:10],
      "left:", sorted(review[0] - review[1])[:10])
print("review only flagged lines before", flag_only[0], "after", flag_only[1])
print("routing reasons gained (notes):", reason_gain.most_common(10))
print("routing reasons lost (notes):", reason_loss.most_common(10))
allb = [0, 0]; alla = [0, 0]
for area, (bb, aa) in sorted(top1.items()):
    allb[0] += bb[0]; allb[1] += bb[1]; alla[0] += aa[0]; alla[1] += aa[1]
    dd = 100 * (aa[0] / aa[1] - bb[0] / bb[1])
    print(f"  {area:12s} top1 {100*bb[0]/bb[1]:5.1f} -> {100*aa[0]/aa[1]:5.1f} ({dd:+.1f}){'  <-- DROP > 1' if dd < -1 else ''}")
print(f"  ALL top1 {100*allb[0]/allb[1]:.2f} -> {100*alla[0]/alla[1]:.2f}  ({allb[0]}/{allb[1]} -> {alla[0]}/{alla[1]})")
print("notes with changed diagnoses:", len(changed_notes))
print("selected non-billable before", sum(nb_sel[0].values()), dict(nb_sel[0].most_common(12)))
print("selected non-billable after ", sum(nb_sel[1].values()), dict(nb_sel[1].most_common(12)))
print("selected non-billable after WITHOUT the rule-3 flag:", sum(nb_unflagged_after.values()), dict(nb_unflagged_after))
print("RB-41 by rule:", dict(by_rule))
for r_ in sorted(by_rule_code): print("  ", r_, dict(by_rule_code[r_].most_common(15)))
print("RB-41 by area:", {k: dict(v) for k, v in sorted(rule_area.items())})
print("statuses (diagnosis, selected code) per rule:", {k: dict(v) for k, v in statuses.items()})
print("resolution effect (rule, before correct, after correct):", dict(effect))
print("other code changes (not RB-41):", sum(code_changes_other.values()), code_changes_other.most_common(10))
print("diagnoses removed (span gone):", sum(removed_dx.values()), removed_dx.most_common(10))
print("diagnoses added (new span):", sum(added_dx.values()), added_dx.most_common(10))

# deterministic sample of 20 resolutions, stratified by source -> target, round robin, then by record id
groups = defaultdict(list)
for x in sorted(resolutions, key=lambda x: x["rid"]):
    groups[(x["path"].split(" -> ")[0], x["after"])].append(x)
order = sorted(groups, key=lambda k: (-len(groups[k]), k))
sample, k = [], 0
while len(sample) < 20 and any(groups[g] for g in order):
    g = order[k % len(order)]
    if groups[g]:
        sample.append(groups[g].pop(0))
    k += 1
print("\nSAMPLE of", len(sample), "resolutions (note | area | diagnosis text | line | before -> after | rule | path | gold | status)")
for x in sample:
    print(f"  {x['rid']} | {x['area']} | {x['text']!r} | {x['line'][:70]!r} | {x['before']} -> {x['after']} | "
          f"{x['rule']} | {x['path']} | {x['gold']} | {x['status']}")
