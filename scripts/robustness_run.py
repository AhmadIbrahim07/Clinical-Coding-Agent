"""
Robustness scenario matrix (docs/adr/0006-robustness-harness.md). FY2027 store; flags off by default.

    python scripts/robustness_run.py                      # 2,000 dev notes, seed 4101 (resumable)
    python scripts/robustness_run.py --n 200              # quick look
    python scripts/robustness_run.py --report-only        # rebuild reports from the checkpoint
    python scripts/robustness_run.py --heldout            # old held-out set (= --profile heldout)
    python scripts/robustness_run.py --profile heldout_v2 --n 1500          # held-out v2, flags off, once
    python scripts/robustness_run.py --profile heldout_v2 --n 1500 --llm    # ADR 0004 LLM config, once
    python scripts/robustness_run.py --profile heldout_v2 --n 1500 --llm --resume   # next day: continue

Progress is checkpointed every 50 notes to data/build/robustness_checkpoint[<suffix>].jsonl
(git-ignored). For dev / old held-out an interrupted run resumes from it, and a checkpoint written
for a different corpus or pipeline code / knowledge is discarded, never mixed.

Held-out v2 and every --llm run use a STRICT checkpoint: a mismatching header (corpus, pipeline
fingerprint, n, seed, profile, LLM config) refuses to run instead of discarding anything, and a
checkpoint that already holds finished notes is continued only with --resume. A finished note is
never re-run or re-scored.

--llm runs the ADR 0004 configuration (openai/gpt-oss-120b on Groq, query rewrite + code selector,
embeddings on) for the synthetic tenant "eval-synthetic" only, with its own response cache. When the
free-tier budget runs out (LLMBudgetExhausted) or an LLM call fails, the run stops: the note in flight
is discarded (not written, not scored), the checkpoint and cache are kept, and the session's usage is
appended to the checkpoint. --partial-report writes interim reports for the notes finished so far.

Writes reports/robustness_report[<suffix>].{json,md} and reports/failure_triage[<suffix>].{json,md};
held-out v2 writes reports/heldout_v2_{flags_off,llm}[_interim].{json,md} and
reports/heldout_v2_triage_{flags_off,llm}[_interim].{json,md}.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHECKPOINT_EVERY = 50
PROFILES = {"dev": "", "heldout": "_heldout", "heldout_v2": "_heldout_v2"}
LLM_TENANT = "eval-synthetic"
LLM_MODEL = "openai/gpt-oss-120b"            # ADR 0004 chosen model
LLM_GUARD_NOTES = 10                         # no LLM call or cache hit after this many notes: stop


def llm_cache_path() -> Path:
    return ROOT / "data" / "build" / f"llm_cache_heldout_v2_{LLM_MODEL.replace('/', '_')}.json"


def configure_env(llm: bool) -> None:
    """Set the flags before src.config is imported: flags off, or ADR 0004's LLM configuration (as
    scripts/eval_llm.py sets it)."""
    env = {"CLINICAL_AGENT_ICD_RERANKER_ENABLED": "false", "CLINICAL_AGENT_VISION_LLM_ENABLED": "false"}
    if llm:
        env.update({"CLINICAL_AGENT_EXTERNAL_APIS_ENABLED": "true", "CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true",
                    "CLINICAL_AGENT_LLM_PROVIDER": "groq", "CLINICAL_AGENT_GROQ_MODEL": LLM_MODEL,
                    "CLINICAL_AGENT_LLM_QUERY_REWRITE": "true", "CLINICAL_AGENT_LLM_CODE_SELECTOR": "true",
                    "CLINICAL_AGENT_LLM_CACHE_PATH": str(llm_cache_path()),
                    "CLINICAL_AGENT_LLM_MAX_CALLS_PER_RUN": os.environ.get("CLINICAL_AGENT_LLM_MAX_CALLS_PER_RUN", "950"),
                    "CLINICAL_AGENT_ENVIRONMENT": os.environ.get("CLINICAL_AGENT_ENVIRONMENT", "test")})
    else:
        env.update({"CLINICAL_AGENT_EXTERNAL_APIS_ENABLED": "false", "CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "false"})
    os.environ.update(env)


def code_fingerprint() -> str:
    """Pipeline code + knowledge the results depend on (evaluation code excluded)."""
    h = hashlib.sha256()
    files = [p for p in sorted((ROOT / "src").rglob("*.py")) if "evaluation" not in p.relative_to(ROOT / "src").parts]
    files += sorted((ROOT / "data" / "safety_rules").glob("*.json")) + sorted((ROOT / "data" / "knowledge").glob("*.json"))
    for p in files:
        h.update(str(p.relative_to(ROOT)).replace("\\", "/").encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


def _load_checkpoint(path: Path, header: dict, strict: bool = False, with_sessions: bool = False):
    """Finished rows by record id (and, with with_sessions, the session records). A header mismatch
    discards the file, or with strict=True refuses (SystemExit) and leaves it untouched."""
    empty = ({}, []) if with_sessions else {}
    if not path.exists():
        return empty
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or json.loads(lines[0]) != header:
        if strict:
            raise SystemExit(f"checkpoint {path} was written for another corpus / pipeline fingerprint / "
                             f"config: refusing to run (it is kept; nothing is mixed or discarded)")
        print(f"checkpoint {path.name} is for another corpus/code: discarded", flush=True)
        path.unlink()
        return empty
    rows, sessions = {}, []
    for ln in lines[1:]:
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:                         # torn last line after a hard stop
            continue
        if "session" in r:
            sessions.append(r["session"])
            continue
        rows[r["record_id"]] = r
    return (rows, sessions) if with_sessions else rows


def _llm_config() -> dict:
    from src.config import settings
    return {"model": LLM_MODEL, "query_rewrite": True, "code_selector": True, "embeddings": True,
            "tenant": LLM_TENANT, "self_consistency_n": settings.LLM_SELF_CONSISTENCY_N,
            "selector_temperature": settings.LLM_SELECTOR_TEMPERATURE}


def _llm_preflight(tenant: str, records) -> None:
    """Refuse to start unless ADR 0004's configuration is active and Groq is open for this synthetic
    tenant (a closed gate would otherwise fall back silently to the deterministic order)."""
    from src.config import settings
    from src.evaluation import harness
    from src.llm import gate
    need = {"LLM_PROVIDER=groq": settings.LLM_PROVIDER == "groq", "GROQ_MODEL": settings.GROQ_MODEL == LLM_MODEL,
            "LLM_QUERY_REWRITE": settings.LLM_QUERY_REWRITE, "LLM_CODE_SELECTOR": settings.LLM_CODE_SELECTOR,
            "ICD_EMBEDDINGS_ENABLED": settings.ICD_EMBEDDINGS_ENABLED,
            "EXTERNAL_APIS_ENABLED": settings.EXTERNAL_APIS_ENABLED,
            "not production": settings.ENVIRONMENT != "production"}
    bad = [k for k, ok in need.items() if not ok]
    if bad:
        raise SystemExit(f"--llm: ADR 0004 configuration not active: {bad}")
    harness.ensure_synthetic_tenant(tenant, records)
    reason = gate.llm_block_reason(tenant)
    if reason:
        raise SystemExit(f"--llm: Groq is blocked for tenant {tenant!r}: {reason}")


def _out_names(profile: str, llm: bool, interim: bool):
    tail = "_interim" if interim else ""
    if profile == "heldout_v2":
        mode = "llm" if llm else "flags_off"
        return f"heldout_v2_{mode}{tail}", f"heldout_v2_triage_{mode}{tail}"
    s = PROFILES[profile] + ("_llm" if llm else "") + tail
    return f"robustness_report{s}", f"failure_triage{s}"


def _usage_delta(a: dict, b: dict) -> dict:
    return {k: round(b.get(k, 0) - a.get(k, 0), 3) for k in
            ("calls", "cache_hits", "prompt_tokens", "completion_tokens", "retries", "errors", "wait_seconds")}


def run(args) -> int:
    from src.evaluation import harness, metrics
    from src.evaluation.robustness import generator as G, invariants as I, known_gaps as KG, triage as TR
    from src.evaluation.robustness.__main__ import HELDOUT

    profile = args.profile
    seed = HELDOUT[profile][0].HELDOUT_SEED if profile in HELDOUT else args.seed
    sfx = PROFILES[profile] + ("_llm" if args.llm else "")
    strict = args.llm or profile == "heldout_v2"
    tenant = LLM_TENANT if args.llm else None
    specs = G.corpus_specs(args.n, seed=seed, profile=profile)
    t0 = time.time()
    notes = [(s, *G.generate(s)) for s in specs]
    chash = G.corpus_hash(specs)
    header = {"corpus_hash": chash, "code": code_fingerprint(), "n": args.n, "seed": seed, "profile": profile}
    if args.llm:
        header["llm"] = _llm_config()
    ck = ROOT / "data" / "build" / f"robustness_checkpoint{sfx}.jsonl"
    ck.parent.mkdir(parents=True, exist_ok=True)
    rows, sessions = _load_checkpoint(ck, header, strict=strict, with_sessions=True)
    if strict and rows and not (args.resume or args.report_only or args.partial_report):
        raise SystemExit(f"{ck.name} already holds {len(rows)} finished notes: pass --resume to continue "
                         f"(finished notes are never re-run) or --report-only / --partial-report")
    todo = [n for n in notes if n[1].record_id not in rows]
    print(f"corpus {chash[:12]} ({len(notes)} notes, generated in {time.time() - t0:.0f}s), fingerprint "
          f"{header['code']}; {len(rows)} done, {len(todo)} to run", flush=True)

    stop = None
    if todo and not args.report_only and not args.partial_report:
        from src.llm import gate
        from src.llm.provider import LLMBudgetExhausted, usage_snapshot
        orch = harness._orchestrator()
        if args.llm:
            _llm_preflight(tenant, [n[1] for n in notes])
        if not ck.exists():
            ck.write_text(json.dumps(header) + "\n", encoding="utf-8")
        reraise = (LLMBudgetExhausted,) if args.llm else ()
        started, u_start = datetime.now(timezone.utc).isoformat(timespec="seconds"), usage_snapshot()
        buf, t1, k, session_ids = [], time.time(), 0, []

        def flush():
            if buf:
                with ck.open("a", encoding="utf-8") as f:
                    f.write("\n".join(buf) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                buf.clear()

        try:
            for spec, rec, truth in todo:
                tok = gate.set_tenant(tenant) if args.llm else None
                try:
                    u0 = usage_snapshot()
                    try:
                        nr = I.run_note(orch, rec, tenant_id=tenant, reraise=reraise)
                    except LLMBudgetExhausted as exc:            # in-flight note: discarded, never scored
                        stop = f"LLMBudgetExhausted: {exc}"
                        break
                    if args.llm and usage_snapshot()["errors"] > u0["errors"]:
                        stop = (f"LLM call error on {rec.record_id}: note discarded; --resume re-runs it "
                                f"(cached calls are free)")
                        break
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
                        # changes to a mechanism without re-running notes (fixes-7); statuses, so a comparison
                        # can show what is confirmed (fixes-8)
                        row["dx_flags"] = [{"span": [d.evidence[0].start, d.evidence[0].end],
                                            "flags": list(d.rule_flags),
                                            "match_type": d.codes[0].match_type if d.codes else None,
                                            "status": getattr(d.status, "value", d.status),
                                            "code_status": getattr(d.codes[0].status, "value", None) if d.codes else None}
                                           for d in nr.result.diagnoses if d.evidence]
                    if args.llm:
                        d = _usage_delta(u0, usage_snapshot())
                        row["llm"] = d
                        row["latency_ex_wait"] = round(max(0.0, nr.latency - d["wait_seconds"]), 4)
                finally:
                    if tok is not None:
                        gate.reset_tenant(tok)
                rows[rec.record_id] = json.loads(json.dumps(row, default=str))
                buf.append(json.dumps(rows[rec.record_id], default=str))
                session_ids.append(rec.record_id)
                k += 1
                if args.llm and k == LLM_GUARD_NOTES:
                    u = _usage_delta(u_start, usage_snapshot())
                    if u["calls"] + u["cache_hits"] == 0:          # nothing written yet (CHECKPOINT_EVERY > 10)
                        for rid in session_ids:
                            rows.pop(rid, None)
                        buf.clear()
                        k = 0
                        stop = f"LLM not engaged: no call or cache hit in {LLM_GUARD_NOTES} notes; nothing kept"
                        break
                if len(buf) >= CHECKPOINT_EVERY or k == len(todo):
                    flush()
                    el = time.time() - t1
                    print(f"[{len(rows)}/{len(notes)}] {el / 60:.1f} min, ~{el / k * (len(todo) - k) / 60:.0f} min left",
                          flush=True)
        finally:
            flush()
            if strict:
                sess = {"started": started, "ended": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "notes_completed": k, "usage": _usage_delta(u_start, usage_snapshot()), "stopped": stop}
                sessions.append(sess)
                with ck.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"session": sess}) + "\n")
        if stop:
            print(f"STOPPED: {stop}", flush=True)

    out = ROOT / "reports"
    if len(rows) < len(notes):
        print(f"INCOMPLETE: {len(rows)}/{len(notes)} notes", flush=True)
        if args.partial_report and rows:
            done = [(s, r, t, rows[r.record_id]) for s, r, t in notes if r.record_id in rows]
            _write(done, header, sessions, profile, args.llm, True, out, chash, I, KG, TR, metrics)
        return 3 if stop and stop.startswith("LLMBudgetExhausted") else 2

    _write([(s, r, t, rows[r.record_id]) for s, r, t in notes], header, sessions, profile, args.llm, False,
           out, chash, I, KG, TR, metrics)
    return 0


def _write(items, header, sessions, profile, llm, interim, out, chash, I, KG, TR, metrics):
    rep, tri = report(items, header, KG.load(), I, KG, TR, metrics, sessions=sessions, interim=interim)
    rname, tname = _out_names(profile, llm, interim)
    (out / f"{rname}.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    (out / f"{rname}.md").write_text(to_md(rep, I), encoding="utf-8")
    (out / f"{tname}.json").write_text(json.dumps(tri, indent=2), encoding="utf-8")
    (out / f"{tname}.md").write_text(TR.to_md(tri, f"{profile} corpus {chash[:12]}"), encoding="utf-8")
    print(f"wrote reports/{rname}.* and reports/{tname}.*")
    h = rep["headline"]
    print(f"notes {h['notes']}: clean {h['notes_clean']}, known gap {h['notes_known_gap_only']}, "
          f"new failure {h['notes_new_failure']}")


def report(items, header, entries, I, KG, TR, metrics, sessions=None, interim=False):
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
    lat_ex_wait = []               # LLM runs: latency minus rate-limit waiting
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
        if "latency_ex_wait" in row:
            lat_ex_wait.append(row["latency_ex_wait"])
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
            "icd_top1": m["icd_top1_full"], "icd_top1_3char": m["icd_top1_3char"],
            "severe_alert_recall": m["severe_alert_recall"],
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
                     "icd_top1": allm["icd_top1_full"], "icd_top1_3char": allm["icd_top1_3char"],
                     "ece_raw": allm["ece"], "severe_alert_recall": allm["severe_alert_recall"],
                     "alert_precision": allm["alert_precision"],
                     "alert_precision_all_displayed": allm["alert_precision_all_displayed"],
                     "info_alerts": allm["info_alerts"], "latency_p95": allm["latency_p95_text_seconds"],
                     "latency_max": max(all_lat),
                     "latency_p95_excluding_llm_wait": metrics.percentile(lat_ex_wait, 0.95) if lat_ex_wait else None,
                     "doc_review_or_hold": metrics._prop(sum(v[2] for v in abst.values()), len(items)),
                     "review_only_flagged_lines": metrics._prop(flag_only["ALL"], len(items)),
                     "flagged_line_rate": metrics._prop(lines["ALL"]["flagged"], lines["ALL"]["total"]),
                     "ignored_line_rate": metrics._prop(lines["ALL"]["ignored"], lines["ALL"]["total"])},
        "completion": {"notes_completed": len(items), "notes_planned": header["n"], "interim": interim},
        "icd_error_attribution": allm["icd_error_attribution"],
        "llm": _llm_summary(header, sessions, items),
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


def _llm_summary(header, sessions, items):
    if "llm" not in header:
        return None
    keys = ("calls", "cache_hits", "prompt_tokens", "completion_tokens", "retries", "errors", "wait_seconds")
    total = {k: round(sum((s.get("usage") or {}).get(k, 0) for s in sessions or []), 3) for k in keys}
    scored = {k: round(sum((r.get("llm") or {}).get(k, 0) for *_, r in items), 3) for k in keys}
    return {"config": header["llm"], "sessions": sessions or [], "usage_all_sessions": total,
            "usage_scored_notes": scored}


def _pct(x):
    return "-" if not x or x.get("value") is None else f"{100 * x['value']:.1f}% (n={x['n']})"


def to_md(rep, I) -> str:
    h, c = rep["headline"], rep["corpus"]
    llm = rep.get("llm")
    comp = rep.get("completion") or {}
    mode = (f"LLM on (ADR 0004: {llm['config']['model']} on Groq, query rewrite + code selector, embeddings on; "
            f"synthetic tenant {llm['config']['tenant']}), FY2027 store." if llm else
            "Flags off (no embeddings, reranker or LLM), FY2027 store.")
    L = ["# Robustness report" + (" (INTERIM)" if comp.get("interim") else ""), ""]
    if comp.get("interim"):
        L += [f"**Interim: {comp['notes_completed']} of {comp['notes_planned']} notes finished.** The run stopped "
              f"before the end (see LLM sessions); these numbers cover the finished notes only.", ""]
    L += [
         f"Corpus `{c['corpus_hash'][:12]}` ({c['profile']}, seed {c['seed']}, {c['n']} notes), pipeline/knowledge "
         f"fingerprint `{c['code']}`. {mode}",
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
         f"ICD top-1 3-character {_pct(h.get('icd_top1_3char'))}; ECE (raw confidences) "
         f"{(h.get('ece_raw') or {}).get('value')} (n={(h.get('ece_raw') or {}).get('n')})"
         + (f"; latency P95 excluding LLM rate-limit waiting {h['latency_p95_excluding_llm_wait']:.2f}s"
            if h.get("latency_p95_excluding_llm_wait") is not None else "") + ".", "",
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
    attr = rep.get("icd_error_attribution") or {}
    if attr.get("buckets"):
        L += ["", "## ICD error buckets (present gold codes; first stage that lost the code)", "",
              "| Bucket | Codes | Share |", "|---|---:|---:|"]
        for b, n in sorted(attr["buckets"].items(), key=lambda x: -x[1]):
            L.append(f"| {b} | {n} | {100 * n / max(1, attr['n']):.1f}% |")
    if llm:
        u = llm["usage_all_sessions"]
        L += ["", "## LLM usage", "",
              f"All sessions: {int(u['calls'])} calls, {int(u['cache_hits'])} cache hits, {int(u['prompt_tokens'])} prompt "
              f"+ {int(u['completion_tokens'])} completion tokens, {int(u['retries'])} retries, {int(u['errors'])} errors, "
              f"{u['wait_seconds']:.0f} s rate-limit waiting.", "",
              "| Session start | End | Notes | Calls | Tokens | Stopped |", "|---|---|---:|---:|---:|---|"]
        for s_ in llm["sessions"]:
            us = s_.get("usage") or {}
            L.append(f"| {s_.get('started')} | {s_.get('ended')} | {s_.get('notes_completed')} | {int(us.get('calls', 0))} | "
                     f"{int(us.get('prompt_tokens', 0) + us.get('completion_tokens', 0))} | {s_.get('stopped') or '-'} |")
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


def parse_args(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=4101)
    ap.add_argument("--profile", choices=tuple(PROFILES), default="dev")
    ap.add_argument("--heldout", action="store_true", help="old held-out set (= --profile heldout)")
    ap.add_argument("--llm", action="store_true", help="ADR 0004 LLM configuration, synthetic tenant only")
    ap.add_argument("--resume", action="store_true", help="continue a strict checkpoint (finished notes never re-run)")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--partial-report", action="store_true", help="interim reports for the finished notes; runs nothing")
    a = ap.parse_args(argv)
    if a.heldout:
        a.profile = "heldout"
    return a


if __name__ == "__main__":
    _args = parse_args()
    configure_env(_args.llm)                                 # before src.config is imported
    sys.exit(run(_args))
