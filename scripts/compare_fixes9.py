"""fixes-9 checks: before (frozen code) vs after dev checkpoints, note by note.

Violations, severe / non-severe expected alerts lost, gold diagnoses and medications lost, ICD top-1 per area,
review routing, line accounting, assertion changes on the same span, diagnoses added / removed, notes flagged
for instruction-like content, gold non-present diagnoses read as present, latency.

Usage: python scripts/compare_fixes9.py data/build/fixes9_before/robustness_checkpoint.jsonl \
           data/build/robustness_checkpoint.jsonl
Dev-only analysis script (reads checkpoints, writes nothing)."""
import json, os, sys
from collections import Counter, defaultdict
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); os.chdir(ROOT)
from src.evaluation.robustness import generator as G
from src.evaluation.metrics import _alert_matches, SEVERE


def load(p):
    L = Path(p).read_text(encoding="utf-8").splitlines()
    return json.loads(L[0]), {json.loads(x)["record_id"]: json.loads(x) for x in L[1:]}


def ov(a, b):
    return a[0] < b[1] and b[0] < a[1]


def p95(xs):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))] if xs else 0.0


hb, B = load(sys.argv[1]); ha, A = load(sys.argv[2])
assert hb["corpus_hash"] == ha["corpus_hash"], "corpus hash changed"
print("corpus", ha["corpus_hash"][:12], "before", hb["code"], "after", ha["code"], "notes", len(B), len(A))
recs = {}
for s in G.corpus_specs(hb["n"], hb["seed"], hb["profile"]):
    r, t = G.generate(s); recs[r.record_id] = (r, t)

viol = [Counter(), Counter()]
sev = [[0, 0], [0, 0]]; sev_lost, nonsev_lost, dx_lost, med_lost = [], [], [], []
top1 = defaultdict(lambda: [[0, 0], [0, 0]])
review = [set(), set()]; flag_only = [0, 0]; reason_gain, reason_loss = Counter(), Counter()
lines = [Counter(), Counter()]; flagged_reasons = [Counter(), Counter()]
assert_change = Counter(); assert_change_ex = defaultdict(list)
removed, added = Counter(), Counter(); removed_ex, added_ex = defaultdict(list), defaultdict(list)
injection = [set(), set()]
gold_np_present = [Counter(), Counter()]; gold_np_total = Counter()
lat = [[], []]; changed = set()

common = [rid for rid in recs if rid in B and rid in A]
if len(common) < len(recs):
    print(f"PARTIAL: {len(common)} of {len(recs)} notes in both checkpoints")
for rid in common:
    (rec, truth), b, a = recs[rid], B[rid], A[rid]
    for i, row in enumerate((b, a)):
        p = row["prediction"]
        for v in row["violations"]:
            viol[i][v["id"]] += 1
        if p["overall_status"] != "ready_for_quick_approval":
            review[i].add(rid)
        rs = row.get("routing_reasons") or []
        flag_only[i] += bool(rs) and all(x.startswith("uninterpreted_lines") for x in rs)
        lines[i].update(row.get("lines") or {})
        flagged_reasons[i].update(row.get("flagged_reasons") or {})
        if (row.get("flagged_reasons") or {}).get("instruction_like_content") or \
                any("instruction_like_content" in x for x in (row.get("review_flags") or []) + rs):
            injection[i].add(rid)
        lat[i].append(row["latency"])
        for g in rec.diagnoses:
            if g.start is None:
                continue
            m = [d for d in p["diagnoses"] if ov(tuple(d["span"]), (g.start, g.end))]
            if g.assertion == "present" and g.code:
                top1[truth.area][i][1] += 1
                top1[truth.area][i][0] += any((d.get("code") or "") == g.code for d in m)
            elif g.assertion != "present":
                gold_np_total[g.assertion] += (i == 0)
                gold_np_present[i][g.assertion] += any(d["assertion"] == "present" for d in m)
        for g in rec.expected_alerts:
            if g.min_severity in SEVERE:
                sev[i][1] += 1
                sev[i][0] += any(_alert_matches(g, pa, True) for pa in p["alerts"])
    rb, ra = set(b.get("routing_reasons") or []), set(a.get("routing_reasons") or [])
    for x in ra - rb: reason_gain[x.split(":")[0] if not x.startswith("rule_flag") else x] += 1
    for x in rb - ra: reason_loss[x.split(":")[0] if not x.startswith("rule_flag") else x] += 1
    for g in rec.expected_alerts:
        hb_ = any(_alert_matches(g, pa, True) for pa in b["prediction"]["alerts"])
        ha_ = any(_alert_matches(g, pa, True) for pa in a["prediction"]["alerts"])
        if hb_ and not ha_:
            (sev_lost if g.min_severity in SEVERE else nonsev_lost).append((rid, g.alert_type, g.min_severity, g.drugs))
    for g in rec.diagnoses:
        if g.start is None:
            continue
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
        changed.add(rid)
    for sp in set(bd) & set(ad):
        if bd[sp]["assertion"] != ad[sp]["assertion"]:
            k = (bd[sp]["assertion"], ad[sp]["assertion"])
            assert_change[k] += 1
            if len(assert_change_ex[k]) < 4:
                assert_change_ex[k].append((rid, ad[sp]["text"][:60]))
    for sp in set(bd) - set(ad):
        k = (bd[sp]["assertion"], bd[sp].get("code") is not None)
        removed[k] += 1
        if len(removed_ex[k]) < 6:
            removed_ex[k].append(bd[sp]["text"][:50])
    for sp in set(ad) - set(bd):
        k = (ad[sp]["assertion"], ad[sp].get("code") is not None)
        added[k] += 1
        if len(added_ex[k]) < 6:
            added_ex[k].append(ad[sp]["text"][:50])

print("violations before:", dict(viol[0]) or "none")
print("violations after: ", dict(viol[1]) or "none")
print(f"severe recall before {sev[0][0]}/{sev[0][1]} after {sev[1][0]}/{sev[1][1]}; lost:", len(sev_lost), sev_lost[:5])
print("non-severe expected alerts lost:", len(nonsev_lost), nonsev_lost[:5])
print("gold dx lost (span + assertion):", len(dx_lost), dx_lost[:10])
print("gold meds lost:", len(med_lost), med_lost[:5])
allb, alla = [0, 0], [0, 0]
for area, (bb, aa) in sorted(top1.items()):
    allb[0] += bb[0]; allb[1] += bb[1]; alla[0] += aa[0]; alla[1] += aa[1]
    dd = 100 * (aa[0] / aa[1] - bb[0] / bb[1])
    print(f"  {area:12s} top1 {100*bb[0]/bb[1]:5.1f} -> {100*aa[0]/aa[1]:5.1f} ({dd:+.1f}){'  <-- DROP > 1' if dd < -1 else ''}")
print(f"  ALL top1 {100*allb[0]/allb[1]:.2f} -> {100*alla[0]/alla[1]:.2f}  ({allb[0]}/{allb[1]} -> {alla[0]}/{alla[1]})")
print("gold non-present diagnoses read as present, before / after / total:",
      {k: (gold_np_present[0][k], gold_np_present[1][k], gold_np_total[k]) for k in sorted(gold_np_total)})
print("review/hold before", len(review[0]), "after", len(review[1]), "new:", sorted(review[1] - review[0])[:8],
      "left:", sorted(review[0] - review[1])[:8])
print("review only because of flagged lines before", flag_only[0], "after", flag_only[1])
print("routing reasons gained (notes):", reason_gain.most_common(12))
print("routing reasons lost (notes):", reason_loss.most_common(12))
for i, name in enumerate(("before", "after")):
    t = lines[i]["total"]
    print(f"lines {name}: total {t} used {lines[i]['used']} flagged {lines[i]['flagged']} ({100*lines[i]['flagged']/t:.2f}%) "
          f"ignored {lines[i]['ignored']} ({100*lines[i]['ignored']/t:.2f}%)")
print("flagged reasons before:", flagged_reasons[0].most_common(8))
print("flagged reasons after: ", flagged_reasons[1].most_common(8))
print("notes with instruction_like_content before", len(injection[0]), "after", len(injection[1]),
      "new:", sorted(injection[1] - injection[0])[:8], "left:", sorted(injection[0] - injection[1])[:8])
print("notes with changed diagnoses:", len(changed))
print("assertion changes on the same span (before -> after):")
for k, n in assert_change.most_common():
    print(f"  {k[0]} -> {k[1]}: {n}", assert_change_ex[k])
print("diagnoses removed (assertion, coded):")
for k, n in removed.most_common():
    print(f"  {k}: {n}", removed_ex[k])
print("diagnoses added (assertion, coded):")
for k, n in added.most_common():
    print(f"  {k}: {n}", added_ex[k])
print(f"latency P95 / max before {p95(lat[0]):.2f} / {max(lat[0]):.2f} s after {p95(lat[1]):.2f} / {max(lat[1]):.2f} s")
