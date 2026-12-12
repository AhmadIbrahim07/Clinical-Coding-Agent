"""
Robustness scenario matrix (docs/adr/0006-robustness-harness.md). Flags off, FY2027 store.

    python scripts/robustness_run.py                      # 2,000 dev notes, seed 4101 (resumable)
    python scripts/robustness_run.py --n 200              # quick look
    python scripts/robustness_run.py --report-only        # rebuild reports from the checkpoint
    python scripts/robustness_run.py --heldout            # held-out set: ONLY at the end of a phase

Progress is checkpointed every 50 notes to data/build/robustness_checkpoint[_heldout].jsonl
(git-ignored). An interrupted run resumes from it; a checkpoint written for a different corpus or
different pipeline code / knowledge is discarded, never mixed.

Writes reports/robustness_report[_heldout].{json,md} and reports/failure_triage[_heldout].{json,md}.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for k, v in (("CLINICAL_AGENT_EXTERNAL_APIS_ENABLED", "false"), ("CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED", "false"),
             ("CLINICAL_AGENT_ICD_RERANKER_ENABLED", "false"), ("CLINICAL_AGENT_VISION_LLM_ENABLED", "false")):
    os.environ[k] = v                                        # flags off, before src.config is imported

CHECKPOINT_EVERY = 50


def code_fingerprint() -> str:
    """Pipeline code + knowledge the results depend on (evaluation code excluded)."""
    h = hashlib.sha256()
    files = [p for p in sorted((ROOT / "src").rglob("*.py")) if "evaluation" not in p.relative_to(ROOT / "src").parts]
    files += sorted((ROOT / "data" / "safety_rules").glob("*.json")) + sorted((ROOT / "data" / "knowledge").glob("*.json"))
    for p in files:
        h.update(str(p.relative_to(ROOT)).replace("\\", "/").encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


def _load_checkpoint(path: Path, header: dict) -> dict:
    if not path.exists():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or json.loads(lines[0]) != header:
        print(f"checkpoint {path.name} is for another corpus/code: discarded", flush=True)
        path.unlink()
        return {}
    rows = {}
    for ln in lines[1:]:
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:                         # torn last line after a hard stop
            continue
        rows[r["record_id"]] = r
    return rows


def run(args) -> int:
    from src.evaluation import harness, metrics
    from src.evaluation.robustness import generator as G, invariants as I, known_gaps as KG, triage as TR
    from src.evaluation.robustness import phrases_heldout as H

    profile = "heldout" if args.heldout else "dev"
    seed = H.HELDOUT_SEED if args.heldout else args.seed
    sfx = "_heldout" if args.heldout else ""
    specs = G.corpus_specs(args.n, seed=seed, profile=profile)
    t0 = time.time()
    notes = [(s, *G.generate(s)) for s in specs]
    chash = G.corpus_hash(specs)
    header = {"corpus_hash": chash, "code": code_fingerprint(), "n": args.n, "seed": seed, "profile": profile}
    ck = ROOT / "data" / "build" / f"robustness_checkpoint{sfx}.jsonl"
    ck.parent.mkdir(parents=True, exist_ok=True)
    rows = _load_checkpoint(ck, header)
    todo = [n for n in notes if n[1].record_id not in rows]
    print(f"corpus {chash[:12]} ({len(notes)} notes, generated in {time.time() - t0:.0f}s); "
          f"{len(rows)} done, {len(todo)} to run", flush=True)

    if todo and not args.report_only:
        orch = harness._orchestrator()
        if not ck.exists():
            ck.write_text(json.dumps(header) + "\n", encoding="utf-8")
        buf, t1 = [], time.time()
        for k, (spec, rec, truth) in enumerate(todo, 1):
            nr = I.run_note(orch, rec)
            vs = I.check(rec, truth, nr)
            row = {"record_id": rec.record_id, "latency": round(nr.latency, 4), "error": nr.error,
                   "violations": [v.to_json() for v in vs]}
            if nr.result is not None:
                raw = harness.raw_search_for(orch, nr.result.date_of_service or rec.date_of_service)
                row["prediction"] = metrics.prediction_from_result(nr.result, raw_search=raw)
                row["labs"] = {k2: v2 for k2, v2 in nr.result.vitals_labs.items()
                               if isinstance(v2, (int, float, str)) or v2 is None}
                row["review_flags"] = list(nr.result.review_flags)
                row["routing_reasons"] = list(nr.result.routing_reasons)
                la = nr.result.line_accounting
                row["lines"] = {"total": len(la), **Counter(x.status for x in la)}
                row["flagged_reasons"] = dict(Counter(x.reason for x in la if x.status == "flagged"))
                # per-diagnosis rule flags and selected match type, so a comparison can attribute code
                # changes to a mechanism without re-running notes (fixes-7); statuses, so a comparison can
                # show what is confirmed (fixes-8)
                row["dx_flags"] = [{"span": [d.evidence[0].start, d.evidence[0].end], "flags": list(d.rule_flags),
                                    "match_type": d.codes[0].match_type if d.codes else None,
                                    "status": getattr(d.status, "value", d.status),
                                    "code_status": getattr(d.codes[0].status, "value", None) if d.codes else None}
                                   for d in nr.result.diagnoses if d.evidence]
            rows[rec.record_id] = json.loads(json.dumps(row, default=str))
            buf.append(json.dumps(rows[rec.record_id], default=str))
            if len(buf) >= CHECKPOINT_EVERY or k == len(todo):
                with ck.open("a", encoding="utf-8") as f:
                    f.write("\n".join(buf) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                buf = []
                el = time.time() - t1
                print(f"[{len(rows)}/{len(notes)}] {el / 60:.1f} min, ~{el / k * (len(todo) - k) / 60:.0f} min left",
                      flush=True)
    if len(rows) < len(notes):
        print(f"INCOMPLETE: {len(rows)}/{len(notes)} notes; not reported", flush=True)
        return 2

    rep, tri = report([(s, r, t, rows[r.record_id]) for s, r, t in notes], header, KG.load(), I, KG, TR, metrics)
    out = ROOT / "reports"
    (out / f"robustness_report{sfx}.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    (out / f"robustness_report{sfx}.md").write_text(to_md(rep, I), encoding="utf-8")
    (out / f"failure_triage{sfx}.json").write_text(json.dumps(tri, indent=2), encoding="utf-8")
    (out / f"failure_triage{sfx}.md").write_text(TR.to_md(tri, f"{profile} corpus {chash[:12]}"), encoding="utf-8")
    print(f"wrote reports/robustness_report{sfx}.* and reports/failure_triage{sfx}.*")
    h = rep["headline"]
    print(f"notes {h['notes']}: clean {h['notes_clean']}, known gap {h['notes_known_gap_only']}, "
          f"new failure {h['notes_new_failure']}")
    return 0


def report(items, header, entries, I, KG, TR, metrics):
    inv = {i: Counter() for i in I.INVARIANTS}                # pass / known_gap / new_failure
    area = defaultdict(Counter)
    gap_hits = Counter()
    new_examples = defaultdict(list)
    pairs_by_area = defaultdict(list)
    lat_by_area = defaultdict(list)
    abst = defaultdict(lambda: [0, 0, 0, 0])                  # dx abstained, dx total, doc review/hold, docs
    lines = defaultdict(Counter)                              # total / used / ignored / flagged lines
    flag_only = Counter()          # notes sent to review ONLY because lines were flagged (uninterpreted_lines)
    masked = Counter()             # routing invariants (I10) that pass only because of that
    tri_notes = []
    all_lat = []
    for spec, rec, truth, row in items:
        a = truth.area
        tags = rec.tags
        vs = [I.Violation(v["id"], v["detail"], v["cluster_hint"]) for v in row["violations"]]
        ids = KG.classify(vs, tags, a, entries)
        for v, gid in zip(vs, ids):
            if gid:
                gap_hits[gid] += 1
        for row_v, gid in zip(row["violations"], ids):
            row_v["known_gap"] = gid
            ent = next((e for e in entries if e["id"] == gid), None)
            if ent:
                row_v["cluster"] = ent["cluster"]
        per_inv = defaultdict(set)
        for v, gid in zip(vs, ids):
            per_inv[v.id].add("known_gap" if gid else "new_failure")
        for i in I.INVARIANTS:
            if i == "I12":
                continue
            st = "new_failure" if "new_failure" in per_inv[i] else "known_gap" if per_inv[i] else "pass"
            inv[i][st] += 1
            if st == "new_failure" and len(new_examples[i]) < 3:
                new_examples[i].append({"record_id": rec.record_id,
                                        "detail": next(v.detail for v, g in zip(vs, ids) if v.id == i and not g)})
        note_state = "new_failure" if any(g is None for g in ids) else "known_gap" if ids else "pass"
        area[a][note_state] += 1
        area["ALL"][note_state] += 1
        all_lat.append(row["latency"])
        lat_by_area[a].append(row["latency"])
        pred = row.get("prediction")
        if pred is not None:
            p = dict(pred)
            p["diagnoses"] = [dict(d, span=tuple(d["span"])) for d in pred["diagnoses"]]
            p["medications"] = [dict(m, span=tuple(m["span"])) for m in pred["medications"]]
            pairs_by_area[a].append((rec, p))
            for d in p["diagnoses"]:
                if d["assertion"] == "present":
                    abst[a][1] += 1
                    abst[a][0] += not d.get("code")
            abst[a][2] += pred["overall_status"] != "ready_for_quick_approval"
            reasons = row.get("routing_reasons")
            if reasons is not None:
                only = bool(reasons) and all(r.startswith("uninterpreted_lines") for r in reasons)
                flag_only[a] += only
                flag_only["ALL"] += only
                if only and truth.contradiction_spans and "I10" not in per_inv:
                    masked["I10"] += 1
        for k, v in (row.get("lines") or {}).items():
            lines[a][k] += v
            lines["ALL"][k] += v
        abst[a][3] += 1
        tri_notes.append({"record": rec, "truth": truth, "row": row})

    v12 = I.latency_violation(all_lat)
    inv["I12"]["new_failure" if v12 else "pass"] += 1
    per_area = {}
    for a in sorted(lat_by_area):
        m = metrics.evaluate(pairs_by_area[a], {"text": lat_by_area[a], "scanned": []})
        per_area[a] = {
            "notes": sum(area[a].values()), "pass": area[a]["pass"], "known_gap": area[a]["known_gap"],
            "new_failure": area[a]["new_failure"],
            "icd_top1": m["icd_top1_full"], "severe_alert_recall": m["severe_alert_recall"],
            "alert_precision": m["alert_precision"], "assertion_accuracy": m["assertion_accuracy"],
            "dx_abstention": metrics._prop(abst[a][0], abst[a][1]),
            "doc_review_or_hold": metrics._prop(abst[a][2], abst[a][3]),
            "review_only_flagged_lines": metrics._prop(flag_only[a], abst[a][3]),
            "flagged_line_rate": metrics._prop(lines[a]["flagged"], lines[a]["total"]),
            "ignored_line_rate": metrics._prop(lines[a]["ignored"], lines[a]["total"]),
            "latency_p95": metrics.percentile(lat_by_area[a], 0.95), "latency_max": max(lat_by_area[a]),
        }
    allm = metrics.evaluate([x for v in pairs_by_area.values() for x in v], {"text": all_lat, "scanned": []})
    stale = [e["id"] for e in entries if not gap_hits[e["id"]] and e.get("backend", "store") == "store"]
    rep = {
        "corpus": header,
        "registry_sha256": KG.registry_digest(),
        "headline": {"notes": len(items), "notes_clean": area["ALL"]["pass"],
                     "notes_known_gap_only": area["ALL"]["known_gap"], "notes_new_failure": area["ALL"]["new_failure"],
                     "icd_top1": allm["icd_top1_full"], "severe_alert_recall": allm["severe_alert_recall"],
                     "alert_precision": allm["alert_precision"],
                     "alert_precision_all_displayed": allm["alert_precision_all_displayed"],
                     "info_alerts": allm["info_alerts"], "latency_p95": allm["latency_p95_text_seconds"],
                     "latency_max": max(all_lat),
                     "doc_review_or_hold": metrics._prop(sum(v[2] for v in abst.values()), len(items)),
                     "review_only_flagged_lines": metrics._prop(flag_only["ALL"], len(items)),
                     "flagged_line_rate": metrics._prop(lines["ALL"]["flagged"], lines["ALL"]["total"]),
                     "ignored_line_rate": metrics._prop(lines["ALL"]["ignored"], lines["ALL"]["total"])},
        "masked_by_flagged_lines": dict(masked),
        "invariants": {i: {"description": d, "pass": inv[i]["pass"], "known_gap": inv[i]["known_gap"],
                           "new_failure": inv[i]["new_failure"], "new_failure_examples": new_examples[i]}
                       for i, d in I.INVARIANTS.items()},
        "areas": per_area,
        "known_gaps": [{"id": e["id"], "invariant": e["invariant"], "backlog": e["backlog"], "hits": gap_hits[e["id"]],
                        "backend": e.get("backend", "store"),
                        "summary": e.get("summary", "")} for e in entries],
        "stale_registry_entries": stale,
        "latency_violation": v12.detail if v12 else None,
    }
    return rep, TR.build(tri_notes)


def _pct(x):
    return "-" if not x or x.get("value") is None else f"{100 * x['value']:.1f}% (n={x['n']})"


def to_md(rep, I) -> str:
    h, c = rep["headline"], rep["corpus"]
    L = ["# Robustness report", "",
         f"Corpus `{c['corpus_hash'][:12]}` ({c['profile']}, seed {c['seed']}, {c['n']} notes), pipeline/knowledge "
         f"fingerprint `{c['code']}`. Flags off (no embeddings, reranker or LLM), FY2027 store.",
         "Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.", "",
         "**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked "
         "to a BACKLOG item, and are shown next to passes so they never read as successes.", "",
         "| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |",
         "|---:|---:|---:|---:|---:|",
         f"| {h['notes']} | {h['notes_clean']} | **{h['notes_known_gap_only']}** | **{h['notes_new_failure']}** | "
         f"{100 * h['notes_clean'] / max(1, h['notes']):.1f}% |", "",
         f"ICD top-1 {_pct(h['icd_top1'])}; severe alert recall {_pct(h['severe_alert_recall'])}; alert precision "
         f"{_pct(h['alert_precision'])} (actionable alerts); latency P95 {h['latency_p95']['value']:.2f}s, "
         f"max {h['latency_max']:.2f}s.", "",
         f"Informational alerts (listed, severity not graded; not in alert precision): "
         f"{(h.get('info_alerts') or {}).get('count', 0)}, of which matching an expected alert: "
         f"{(h.get('info_alerts') or {}).get('matching_gold', 0)}. All displayed alerts: "
         f"{_pct(h.get('alert_precision_all_displayed'))}.", "",
         "**Review load** (a fix that only sends more notes to review is not an improvement):", "",
         f"- documents routed to review or hold: {_pct(h.get('doc_review_or_hold'))}",
         f"- of which ONLY because lines were flagged as not interpreted: {_pct(h.get('review_only_flagged_lines'))}",
         f"- lines flagged: {_pct(h.get('flagged_line_rate'))}; lines ignored with a reason: "
         f"{_pct(h.get('ignored_line_rate'))}",
         f"- routing invariants passing ONLY because of flagged lines (masked, not fixed): "
         f"{rep.get('masked_by_flagged_lines') or 'none'}", "",
         "## Invariants (notes)", "",
         "| Id | Invariant | Pass | **Known gap (xfail)** | **New failure** | Pass rate |",
         "|---|---|---:|---:|---:|---:|"]
    for i, d in rep["invariants"].items():
        n = d["pass"] + d["known_gap"] + d["new_failure"]
        L.append(f"| {i} | {d['description']} | {d['pass']} | **{d['known_gap']}** | **{d['new_failure']}** | "
                 f"{100 * d['pass'] / max(1, n):.1f}% |")
    L += ["", "## Areas (notes)", "",
          "| Area | Notes | Clean | **Known gap** | **New failure** | ICD top-1 | Severe alert recall | Alert precision "
          "| Dx abstention | Doc review/hold | Review only (flagged lines) | Lines flagged | Lines ignored | P95 s |",
          "|---|---:|---:|---:|---:|---|---|---|---|---|---|---|---|---:|"]
    for a, d in rep["areas"].items():
        L.append(f"| {a} | {d['notes']} | {d['pass']} | **{d['known_gap']}** | **{d['new_failure']}** | "
                 f"{_pct(d['icd_top1'])} | {_pct(d['severe_alert_recall'])} | {_pct(d['alert_precision'])} | "
                 f"{_pct(d['dx_abstention'])} | {_pct(d['doc_review_or_hold'])} | "
                 f"{_pct(d.get('review_only_flagged_lines'))} | {_pct(d.get('flagged_line_rate'))} | "
                 f"{_pct(d.get('ignored_line_rate'))} | {d['latency_p95']:.2f} |")
    L += ["", "## Known-gap registry", "", "| Entry | Invariant | Hits (store) | Backlog | Root cause |", "|---|---|---:|---|---|"]
    for g in rep["known_gaps"]:
        hits = g["hits"] if g.get("backend", "store") == "store" else "stub only (CI)"
        L.append(f"| {g['id']} | {g['invariant']} | {hits} | {g['backlog']} | {g['summary']} |")
    if rep["stale_registry_entries"]:
        L += ["", f"**Stale registry entries (no hits; remove):** {', '.join(rep['stale_registry_entries'])}"]
    news = [(i, e) for i, d in rep["invariants"].items() for e in d["new_failure_examples"]]
    if news:
        L += ["", "## New failures (examples)", ""] + [f"- {i} `{e['record_id']}`: {e['detail']}" for i, e in news]
    L += ["", "See reports/failure_triage.md for every failure by cluster."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=4101)
    ap.add_argument("--heldout", action="store_true")
    ap.add_argument("--report-only", action="store_true")
    sys.exit(run(ap.parse_args()))
