"""
Held-out v2 summary (docs/adr/0006-robustness-harness.md): dev (fixes-8) vs held-out v2 flags off vs
held-out v2 LLM on (ADR 0004), the Definition of Done status, the 10 most common error types with
examples, and how often each v2 phrase appears in the corpus. Reads checkpoints only; runs nothing.

    python scripts/heldout_v2_summary.py --dev-checkpoint data/build/fixes8_dev_backup/robustness_checkpoint.jsonl
    python scripts/heldout_v2_summary.py --dev-checkpoint ... --llm-sample data/eval/heldout_v2_llm_sample.json

--llm-sample: the LLM column covers only the pre-registered sample's notes (ADR 0006: 300 of 1,500), and a
paired column scores flags off on exactly the sample notes the LLM run has finished. The flags-off column
stays the full 1,500-note frozen result (the official independent number).

Inputs (git-ignored checkpoints):
  - dev (fixes-8): reports/robustness_report.json, plus the fixes-8 dev checkpoint (a backup copy) to
    re-score 3-character top-1, raw ECE and the error buckets, which the fixes-8 report did not write;
  - data/build/robustness_checkpoint_heldout_v2.jsonl (flags off);
  - data/build/robustness_checkpoint_heldout_v2_llm.jsonl (LLM on; may be partial: then the LLM column
    is INTERIM, and flags off is also scored on exactly the same finished notes, a paired comparison).
Writes reports/heldout_v2_summary.{json,md}.
"""
import argparse
import importlib.util
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
N_V2 = 1500
SAFETY_CLUSTERS = ("assertion", "rules", "extraction", "units")   # DoD-4 safety-related clusters (triage.CLUSTERS)


def _rr():
    spec = importlib.util.spec_from_file_location("robustness_run", ROOT / "scripts" / "robustness_run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rows(path: Path):
    if not path.exists():
        return None, {}, []
    lines = path.read_text(encoding="utf-8").splitlines()
    header, rows, sessions = json.loads(lines[0]), {}, []
    for ln in lines[1:]:
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if "session" in r:
            sessions.append(r["session"])
        else:
            rows[r["record_id"]] = r
    return header, rows, sessions


def _score(RR, notes, rows, header, sessions=None, ids=None, planned=None):
    from src.evaluation import metrics
    from src.evaluation.robustness import invariants as I, known_gaps as KG, triage as TR
    items = [(s, r, t, rows[r.record_id]) for s, r, t in notes
             if r.record_id in rows and (ids is None or r.record_id in ids)]
    if not items:
        return None, []
    planned = planned or len(notes)
    rep, _ = RR.report(items, header, KG.load(), I, KG, TR, metrics, sessions=sessions,
                       interim=len(items) < planned, planned=planned)
    return rep, items


def _v(x):
    return None if not x else x.get("value")


def _metrics_row(rep):
    if rep is None:
        return None
    h = rep["headline"]
    inv_new = sum(d["new_failure"] for d in rep["invariants"].values())
    inv_gap = sum(d["known_gap"] for d in rep["invariants"].values())
    return {
        "notes": h["notes"], "notes_clean": h["notes_clean"], "notes_new_failure": h["notes_new_failure"],
        "invariant_violations_new": inv_new, "invariant_violations_known_gap": inv_gap,
        "icd_top1": _v(h["icd_top1"]), "icd_top1_n": (h["icd_top1"] or {}).get("n"),
        "icd_top1_3char": _v(h.get("icd_top1_3char")),
        "severe_alert_recall": _v(h["severe_alert_recall"]),
        "severe_alert_n": (h["severe_alert_recall"] or {}).get("n"),
        "alert_precision_actionable": _v(h["alert_precision"]),
        "alert_precision_all_displayed": _v(h.get("alert_precision_all_displayed")),
        "info_alerts": (h.get("info_alerts") or {}).get("count"),
        "ece_raw": _v(h.get("ece_raw")),
        "doc_review_or_hold": _v(h.get("doc_review_or_hold")),
        "latency_p95": _v(h["latency_p95"]) if isinstance(h["latency_p95"], dict) else h["latency_p95"],
        "latency_p95_excluding_llm_wait": h.get("latency_p95_excluding_llm_wait"),
        "areas_top1": {a: _v(d["icd_top1"]) for a, d in rep["areas"].items()},
        "error_buckets": (rep.get("icd_error_attribution") or {}).get("buckets"),
        "invariants_new": {i: d["new_failure"] for i, d in rep["invariants"].items() if d["new_failure"]},
    }


def _error_types(items):
    """Every error event with an example: ICD (first stage that lost the code), missed severe alert,
    actionable false-positive alert, invariant violation."""
    from src.evaluation import metrics as M
    ev = defaultdict(list)
    for spec, rec, truth, row in items:
        pred = row.get("prediction")
        for v in row["violations"]:
            ev[f"invariant {v['id']}"].append({"record_id": rec.record_id, "area": truth.area, "detail": v["detail"][:160]})
        if pred is None:
            continue
        p = dict(pred)
        p["diagnoses"] = [dict(d, span=tuple(d["span"])) for d in pred["diagnoses"]]
        pairs, _, _ = M._match(rec.diagnoses, p["diagnoses"], False)
        matched = {id(g): d for g, d in pairs}
        for g in rec.diagnoses:
            if g.assertion != "present" or not g.code:
                continue
            d = matched.get(id(g))
            b = M._attribute(g, d)
            if b == "correct":
                continue
            got = (d or {}).get("code")
            if b in ("ranking_miss", "wrong_code_unattributed", "cutoff_drop", "retrieval_miss") and got:
                b += " (same 3-char category)" if M._code(got)[:3] == M._code(g.code)[:3] else " (other category)"
            ev[f"ICD {b}"].append({"record_id": rec.record_id, "area": truth.area, "text": g.text,
                                   "gold": g.code, "predicted": got})
        for ga in rec.expected_alerts:
            if ga.min_severity in M.SEVERE and not any(M._alert_matches(ga, pa, True) for pa in pred["alerts"]):
                ev[f"severe alert missed: {ga.alert_type}"].append(
                    {"record_id": rec.record_id, "area": truth.area, "drugs": list(ga.drugs)})
        for pa in pred["alerts"]:
            if pa["severity"] == "info":
                continue
            if not any(M._alert_matches(ga, pa, False) for ga in rec.expected_alerts):
                ev[f"actionable alert not expected: {pa.get('alert_type')}"].append(
                    {"record_id": rec.record_id, "area": truth.area, "drugs": pa.get("drugs"),
                     "severity": pa["severity"], "title": (pa.get("title") or "")[:100]})
    ranked = sorted(ev.items(), key=lambda kv: -len(kv[1]))
    return [{"type": k, "count": len(v), "examples": v[:2]} for k, v in ranked]


def _phrase_counts(notes):
    from src.evaluation.robustness import phrases_heldout_v2 as V, scenarios as SC
    scen_texts = {t for sc in SC.SCENARIOS for t, _ in sc["dx"]}
    out = {}
    for area, rows_ in V.DX.items():
        by_code = {c: t for t, c, _ in rows_}
        assert len(by_code) == len(rows_), f"{area}: codes must be unique within an area to count phrases"
        present, not_active = Counter(), Counter()
        for s, rec, truth in notes:
            if truth.area != area:
                continue
            for g in rec.diagnoses:
                if g.code in by_code and g.assertion == "present" and g.text not in scen_texts:
                    present[by_code[g.code]] += 1
            for na in truth.not_active:
                for t in by_code.values():
                    if t in na["text"]:
                        not_active[t] += 1
        out[area] = {"phrases": len(rows_),
                     "counts": [{"phrase": t, "code": c, "present": present[t], "not_active": not_active[t]}
                                for t, c, _ in rows_]}
    return out


def _pct(x):
    return "-" if x is None else f"{100 * x:.1f}%"


def _num(x, nd=3):
    return "-" if x is None else f"{x:.{nd}f}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev-checkpoint", type=Path, required=True,
                    help="backup copy of the fixes-8 dev checkpoint (re-scored, never modified)")
    ap.add_argument("--llm-sample", type=Path, default=None,
                    help="pre-registered sample file: the LLM column covers only its record ids")
    a = ap.parse_args(argv)
    RR = _rr()
    from src.evaluation.robustness import generator as G, phrases_heldout_v2 as V

    # ---- dev (fixes-8)
    dev_rep_file = json.loads((ROOT / "reports" / "robustness_report.json").read_text(encoding="utf-8"))
    dh, drows, _ = _rows(a.dev_checkpoint)
    dev_notes = [(s, *G.generate(s)) for s in G.corpus_specs(dh["n"], seed=dh["seed"], profile=dh["profile"])]
    dev_rep, _ = _score(RR, dev_notes, drows, dh)
    dev = _metrics_row(dev_rep)
    dev["fingerprint"] = dh["code"]
    dev["report_file_top1"] = _v(dev_rep_file["headline"]["icd_top1"])

    # ---- held-out v2
    v2_notes = [(s, *G.generate(s)) for s in G.corpus_specs(N_V2, seed=V.HELDOUT_SEED, profile="heldout_v2")]
    fh, frows, fsess = _rows(ROOT / "data" / "build" / "robustness_checkpoint_heldout_v2.jsonl")
    lh, lrows, lsess = _rows(ROOT / "data" / "build" / "robustness_checkpoint_heldout_v2_llm.jsonl")
    sample = None
    if a.llm_sample:
        sample = json.loads(a.llm_sample.read_text(encoding="utf-8"))
        if sample["corpus_hash"] != G.corpus_hash([s for s, _, _ in v2_notes]):
            raise SystemExit(f"{a.llm_sample} was drawn from another corpus")
    scope = set(sample["ids"]) if sample else None
    llm_planned = len(scope) if scope else N_V2
    off_rep, off_items = _score(RR, v2_notes, frows, fh, fsess) if fh else (None, [])
    llm_rep, llm_items = _score(RR, v2_notes, lrows, lh, lsess, ids=scope, planned=llm_planned) if lh else (None, [])
    llm_ids = {r.record_id for _, r, _, _ in llm_items}
    paired_rep, _ = _score(RR, v2_notes, frows, fh, fsess, ids=llm_ids, planned=len(llm_ids)) \
        if (fh and llm_ids) else (None, [])
    off, llm, paired = _metrics_row(off_rep), _metrics_row(llm_rep), _metrics_row(paired_rep)
    llm_done = len(llm_ids)
    usage = (llm_rep or {}).get("llm") or {}

    # ---- DoD
    def dod4(m, planned=N_V2):
        if not m:
            return None
        below = {k: v for k, v in m["areas_top1"].items() if v is not None and v < 0.90}
        return {"met": not below and m["notes"] == N_V2, "areas_below_0_90": below,
                "scope": "all notes" if planned == N_V2 else f"sample of {planned} (an estimate; DoD-4 needs every note)"}
    from src.evaluation.robustness import known_gaps as KG
    reg = KG.load()
    safety_gaps = [e["id"] for e in reg if e.get("cluster") in SAFETY_CLUSTERS]
    dod = {
        "DoD-1": {"dev": dev["invariant_violations_new"] == 0 and dev["invariant_violations_known_gap"] == 0,
                  "old_heldout": "not re-run by instruction (sealed set partly seen in fixes-2; last result "
                                 "2026-12-09: 129 notes with new failures)",
                  "heldout_v2_flags_off": None if not off else (off["invariant_violations_new"] == 0
                                                                and off["invariant_violations_known_gap"] == 0),
                  "heldout_v2_llm": None if not llm else (llm["invariant_violations_new"] == 0
                                                          and llm["invariant_violations_known_gap"] == 0)},
        "DoD-2": {"dev": dev["severe_alert_recall"] == 1.0,
                  "heldout_v2_flags_off": None if not off else off["severe_alert_recall"] == 1.0,
                  "heldout_v2_llm": None if not llm else llm["severe_alert_recall"] == 1.0},
        "DoD-3": {"dev": "I14" not in dev["invariants_new"],
                  "heldout_v2_flags_off": None if not off else "I14" not in off["invariants_new"],
                  "heldout_v2_llm": None if not llm else "I14" not in llm["invariants_new"]},
        "DoD-4": {"heldout_v2_flags_off": dod4(off), "heldout_v2_llm": dod4(llm, llm_planned),
                  "registry_safety_clusters_empty": not safety_gaps},
        "DoD-5": True,
    }

    errors_off = _error_types(off_items) if off_items else []
    errors_llm = _error_types(llm_items) if llm_items else []
    phrases = _phrase_counts(v2_notes)
    out = {"dev_fixes8": dev, "heldout_v2_flags_off": off, "heldout_v2_llm": llm,
           "heldout_v2_flags_off_on_llm_notes": paired, "llm_notes_completed": llm_done, "llm_notes_planned": llm_planned,
           "llm_sample": None if not sample else {k: sample[k] for k in ("sample_seed", "size", "method", "per_area")},
           "llm_usage": usage, "corpus": {"flags_off": fh, "llm": lh}, "dod": dod,
           "top_error_types_flags_off": errors_off[:10], "top_error_types_llm": errors_llm[:10],
           "all_error_types_flags_off": [{k: e[k] for k in ("type", "count")} for e in errors_off],
           "phrase_counts": phrases}
    (ROOT / "reports" / "heldout_v2_summary.json").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    (ROOT / "reports" / "heldout_v2_summary.md").write_text(to_md(out), encoding="utf-8")
    print("wrote reports/heldout_v2_summary.{json,md}")
    return 0


def to_md(o) -> str:
    dev, off, llm, paired = o["dev_fixes8"], o["heldout_v2_flags_off"], o["heldout_v2_llm"], o["heldout_v2_flags_off_on_llm_notes"]
    k, n = o["llm_notes_completed"], o["llm_notes_planned"]
    smp = o.get("llm_sample")
    interim = llm is not None and k < n
    scope = f"sample of {n}" if smp else ""
    tags = [t for t in (scope, f"INTERIM {k}/{n}" if interim else "") if t]
    llm_h = "Held-out v2 LLM on" + (f" ({', '.join(tags)})" if tags else "")
    pair_h = f"Held-out v2 flags off, same {k} notes" if (interim or smp) else None
    cols = [("Dev (fixes-8)", dev), ("Held-out v2 flags off", off), (llm_h, llm)]
    if pair_h:
        cols.append((pair_h, paired))
    L = ["# Held-out v2 result", "",
         "Synthetic notes with engineer-written labels; not clinical gold and not evidence of clinical performance. "
         "Code frozen at the pipeline fingerprint in the corpus header; each configuration run once.", "",
         "**Held-out v2 is spent (2026-12-18).** The flags-off result on all 1,500 notes (frozen fingerprint "
         "`e0ec5f8033264848`) is the official independent number. Any later run on these notes with changed code is "
         "labelled \"post-fix, not independent\" and written to separate `_postfix` files.", ""]
    if smp:
        L += [f"**The LLM column covers a pre-registered simple random sample of {smp['size']} of the 1,500 notes** "
              f"(seed {smp['sample_seed']}; ids in ADR 0006 and `data/eval/heldout_v2_llm_sample.json`), on the same frozen "
              f"code. The paired column scores flags off on exactly the {k} sample notes the LLM run has finished, so the "
              f"two are comparable; the full flags-off column is not.", ""]
    if interim:
        L += [f"**The LLM run is interim: {k} of {n} notes finished before the Groq free-tier budget stopped it.** "
              f"It resumes on later days (`--resume`); the paired column scores flags off on exactly those {k} notes.", ""]
    L += ["| Metric | " + " | ".join(c for c, _ in cols) + " |", "|---|" + "---:|" * len(cols)]
    rows = [("Notes", "notes", str), ("Notes with a new invariant failure", "notes_new_failure", str),
            ("I1-I14 violations (new / known gap)", None, None),
            ("ICD top-1 (full code)", "icd_top1", _pct), ("ICD top-1 (3-char)", "icd_top1_3char", _pct),
            ("Severe-alert recall", "severe_alert_recall", _pct),
            ("Alert precision, actionable", "alert_precision_actionable", _pct),
            ("Alert precision, all displayed", "alert_precision_all_displayed", _pct),
            ("INFO alerts", "info_alerts", str), ("ECE (raw)", "ece_raw", _num),
            ("Docs to review/hold", "doc_review_or_hold", _pct), ("P95 latency s (wall)", "latency_p95", lambda x: _num(x, 2)),
            ("P95 latency s (excl. LLM waits)", "latency_p95_excluding_llm_wait", lambda x: _num(x, 2))]
    for label, key, fmt in rows:
        cells = []
        for _, m in cols:
            if m is None:
                cells.append("not run")
            elif key is None:
                cells.append(f"{m['invariant_violations_new']} / {m['invariant_violations_known_gap']}")
            else:
                cells.append(fmt(m.get(key)) if m.get(key) is not None else "-")
        L.append(f"| {label} | " + " | ".join(cells) + " |")
    areas = sorted((dev or {}).get("areas_top1", {}))
    L += ["", "## ICD top-1 per area", "", "| Area | " + " | ".join(c for c, _ in cols) + " |",
          "|---|" + "---:|" * len(cols)]
    for a in areas:
        L.append(f"| {a} | " + " | ".join("not run" if m is None else _pct(m["areas_top1"].get(a)) for _, m in cols) + " |")
    u = (o.get("llm_usage") or {}).get("usage_all_sessions")
    if u:
        L += ["", f"LLM usage, all sessions: {int(u['calls'])} calls, {int(u['cache_hits'])} cache hits, "
                  f"{int(u['prompt_tokens'])} prompt + {int(u['completion_tokens'])} completion tokens, "
                  f"{int(u['retries'])} retries, {int(u['errors'])} errors, {u['wait_seconds']:.0f} s rate-limit waiting."]
        for s_ in (o.get("llm_usage") or {}).get("sessions", []):
            L.append(f"- session {s_.get('started')} to {s_.get('ended')}: {s_.get('notes_completed')} notes; "
                     f"stopped: {s_.get('stopped') or 'finished'}")
    d = o["dod"]

    def yn(x):
        return "not run" if x is None else ("met" if x is True else "NOT met" if x is False else str(x))
    d4o, d4l = d["DoD-4"]["heldout_v2_flags_off"], d["DoD-4"]["heldout_v2_llm"]
    L += ["", "## Definition of Done", "", "| Item | Status | Evidence |", "|---|---|---|",
          f"| DoD-1 zero I1-I14 violations | dev {yn(d['DoD-1']['dev'])}; held-out v2 flags off "
          f"{yn(d['DoD-1']['heldout_v2_flags_off'])}; LLM {yn(d['DoD-1']['heldout_v2_llm'])}"
          f"{' (interim)' if interim else ''}; old held-out not re-run | {d['DoD-1']['old_heldout']} |",
          f"| DoD-2 severe-alert recall 1.0 | dev {yn(d['DoD-2']['dev'])}; v2 flags off "
          f"{yn(d['DoD-2']['heldout_v2_flags_off'])}; LLM {yn(d['DoD-2']['heldout_v2_llm'])} | see table |",
          f"| DoD-3 every line accounted for (I14) | dev {yn(d['DoD-3']['dev'])}; v2 flags off "
          f"{yn(d['DoD-3']['heldout_v2_flags_off'])}; LLM {yn(d['DoD-3']['heldout_v2_llm'])} | I14 new failures |",
          f"| DoD-4 per-area top-1 >= 0.90 on held-out | flags off {yn(None if d4o is None else d4o['met'])}; "
          f"LLM {yn(None if d4l is None else d4l['met'])}{' (' + d4l['scope'] + ')' if d4l and smp else ' (interim, cannot be met before 1,500)' if interim else ''}; "
          f"registry empty for safety clusters: {yn(d['DoD-4']['registry_safety_clusters_empty'])} | areas below 0.90 "
          f"(flags off): {', '.join(f'{a} {_pct(v)}' for a, v in sorted((d4o or {}).get('areas_below_0_90', {}).items())) or 'none'} |",
          "| DoD-5 check-note | met | robustness-fixes-1 |"]
    for title, key in (("flags off", "top_error_types_flags_off"), ("LLM on" + (" (interim)" if interim else ""), "top_error_types_llm")):
        if not o.get(key):
            continue
        L += ["", f"## 10 most common error types on held-out v2, {title}", "", "| # | Error type | Count | Examples |",
              "|---:|---|---:|---|"]
        for i, e in enumerate(o[key], 1):
            ex = "; ".join(", ".join(f"{k2}={v2}" for k2, v2 in x.items()) for x in e["examples"])
            L.append(f"| {i} | {e['type']} | {e['count']} | {ex.replace('|', '/')} |")
    L += ["", "## Phrases per area and how often each appears (1,500 notes)", "",
          "Present = documented as an active diagnosis (any form: full, abbreviation, typo); not active = inside a "
          "negated / historical / family / possible template.", ""]
    for area, pc in o["phrase_counts"].items():
        L.append(f"- **{area}** ({pc['phrases']} phrases): " + "; ".join(
            f"{c['phrase']} {c['present']}/{c['not_active']}" for c in pc["counts"]))
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.exit(main())
