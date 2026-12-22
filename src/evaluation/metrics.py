"""
Evaluation metrics for the brief's section 3 targets and FSD 9 (E2).

Inputs are (GoldRecord, prediction) pairs; a prediction is a plain dict built from a
PipelineResult by `prediction_from_result`, so the metric code is testable without the pipeline.

Matching: predicted items are aligned one-to-one with gold items by character overlap
(text records) or by token overlap >= 0.5 (scanned records, whose OCR text differs from the
reference transcript).
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from rapidfuzz.distance import Levenshtein

from src.coding.calibration import ece as _ece

# "info" (severity not graded, fixes-6) ranks below every gold min_severity: it never satisfies an expected alert.
SEVERITY_ORDER = {"info": 0, "minor": 1, "moderate": 2, "major": 3, "contraindicated": 4}
SEVERE = {"major", "contraindicated"}
ATTRIBUTES = ("dose_value", "dose_unit", "doses_per_day", "route", "duration_days")

TARGETS = {   # brief section 3 / FSD 9; direction: ">=" higher is better, "<=" lower is better
    "icd_top1_3char": (">=", 0.95),
    "icd_top1_full": (">=", 0.85),
    "severe_alert_recall": (">=", 0.95),
    "alert_precision": (">=", 0.70),
    "ece": ("<=", 0.05),
    "ocr_cer_printed": ("<=", 0.02),
    "ner_f1_drugs": (">=", 0.90),
    "ner_f1_diagnoses": (">=", 0.85),
    "medication_attribute_f1": (">=", 0.95),
    "latency_p95_text_seconds": ("<=", 15.0),
    "latency_p95_scanned_seconds": ("<=", 45.0),
    "fairness_gap_points": ("<=", 5.0),
}
FAIRNESS_METRICS = ("icd_top1_full", "severe_alert_recall", "ner_f1_drugs")


# ------------------------------------------------------------------ small statistics
def wilson(k: int, n: int, z: float = 1.96) -> Tuple[Optional[float], Optional[float]]:
    if n == 0:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0.0, c - m), 4), round(min(1.0, c + m), 4)


def ece(probs: Sequence[float], labels: Sequence[int]) -> Optional[float]:
    return _ece(list(probs), list(labels)) if probs else None


def cer(reference: str, hypothesis: str) -> float:
    ref = " ".join(reference.split())
    hyp = " ".join(hypothesis.split())
    return Levenshtein.distance(ref, hyp) / max(1, len(ref))


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    if not values:
        return None
    v = sorted(values)
    idx = min(len(v) - 1, max(0, math.ceil(q * len(v)) - 1))
    return round(v[idx], 4)


def _prop(k: int, n: int) -> Dict[str, Any]:
    lo, hi = wilson(k, n)
    return {"value": round(k / n, 4) if n else None, "k": k, "n": n, "ci95": [lo, hi]}


def _f1(tp: int, fp: int, fn: int) -> Dict[str, Any]:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f = 2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) else None
    return {"value": round(f, 4) if f is not None else None, "precision": p and round(p, 4),
            "recall": r and round(r, 4), "tp": tp, "fp": fp, "fn": fn}


# ------------------------------------------------------------------ prediction extraction
def prediction_from_result(result, raw_search: Optional[Callable[[str], List[str]]] = None,
                           checker_of: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Plain-dict view of a PipelineResult.

    raw_search(text) -> codes: the retriever's ranked candidates before the score cut-off (top 10),
    so retrieval misses can be told apart from cut-off and ranking misses. Read-only: it re-runs the
    same lookup the pipeline ran and changes nothing. checker_of maps alert id -> checker name.
    """
    diags, suggestions = [], []
    for d in result.diagnoses:
        if not d.evidence:          # drug-inferred suggestions have no documented span (BR-015)
            if "suggested_from_medication" in d.rule_flags or d.status.value == "suggested_not_documented":
                suggestions.append({"code": d.codes[0].code if d.codes else None, "status": d.status.value})
            continue
        ev = d.evidence[0]
        top = d.codes[0] if d.codes else None
        item = {"span": (ev.start, ev.end), "text": ev.text, "assertion": d.assertion.value,
                "code": top.code if top else None, "confidence": top.confidence if top else None,
                "features": dict(top.confidence_features) if top else {},
                "candidates_final": [c.code for c in d.codes],
                "additional_codes": [c.code for c in d.additional_codes]}
        if raw_search is not None:
            item["candidates_raw"] = list(raw_search(d.concept_text or d.documented_text))[:10]
        diags.append(item)
    meds = []
    for m in result.medications:
        ev = m.evidence[0] if m.evidence else None
        meds.append({"span": (ev.start, ev.end) if ev else (0, 0), "text": ev.text if ev else m.raw_text,
                     "generic_name": m.generic_name, "dose_value": m.dose.value, "dose_unit": m.dose.unit,
                     "doses_per_day": m.doses_per_day, "route": m.route, "duration_days": m.duration_days,
                     "is_prn": m.is_prn})
    alerts = [{"alert_type": a.alert_type.value, "severity": a.severity.value, "drugs": list(a.implicated_drugs),
               "title": a.title, "source_reference": a.source_reference, "action_required": a.action_required,
               **({"issue": a.issue} if getattr(a, "issue", None) else {}),
               **({"covers": [_cover(c) for c in a.covers]} if getattr(a, "covers", None) else {}),
               **({"checker": checker_of.get(a.id, "unknown")} if checker_of is not None else {})}
              for a in result.safety_alerts]
    return {"diagnoses": diags, "medications": meds, "alerts": alerts, "suggestions": suggestions,
            "overall_status": result.overall_status.value,
            "icd_edition": (getattr(result, "versions", None) or {}).get("icd")}


# ------------------------------------------------------------------ matching
_TOK = re.compile(r"[a-z0-9]+")


def _toks(s: str) -> set:
    return set(_TOK.findall(s.lower()))


def _match(gold_items, pred_items, by_text: bool):
    cands = []
    for i, g in enumerate(gold_items):
        for j, p in enumerate(pred_items):
            if by_text:
                gt, pt = _toks(g.text), _toks(p.get("text") or "")
                score = len(gt & pt) / max(1, len(gt | pt))
                ok = score >= 0.5
            else:
                ps, pe = p["span"]
                score = min(g.end, pe) - max(g.start, ps)
                ok = score > 0
            if ok:
                cands.append((score, i, j))
    cands.sort(reverse=True)
    ug, up, pairs = set(), set(), []
    for _, i, j in cands:
        if i not in ug and j not in up:
            ug.add(i)
            up.add(j)
            pairs.append((gold_items[i], pred_items[j]))
    return pairs, [g for i, g in enumerate(gold_items) if i not in ug], [p for j, p in enumerate(pred_items) if j not in up]


def _code(c: Optional[str]) -> str:
    return (c or "").upper().replace(".", "")


def _eq(attr: str, g, p) -> bool:
    if g is None or p is None:
        return False
    if attr in ("dose_value", "doses_per_day"):
        return abs(float(g) - float(p)) < 1e-6
    if attr == "duration_days":
        return int(g) == int(p)
    return str(g).strip().lower() == str(p).strip().lower()


def _cover(c) -> Dict[str, Any]:
    return {"kind": c.kind, "alert_type": c.alert_type.value, "severity": c.severity.value, "drugs": list(c.drugs),
            "action_required": c.action_required}


def alert_hit(gold, pred, check_severity: bool) -> bool:
    """The displayed alert, or one of the alerts it covers (ADR 0007: one alert per issue lists every rule it folds),
    is the expected one. A covered alert keeps its own type, severity and drugs, so folding can neither hide a missed
    alert nor credit one that no rule raised."""
    return _alert_matches(gold, pred, check_severity) or any(_alert_matches(gold, c, check_severity)
                                                             for c in pred.get("covers", []))


def unfold(pred, issues: bool) -> List[Dict[str, Any]]:
    """The alerts a displayed alert stands for. issues=False: only the ISMP high-alert flags folded into it are taken
    out again (precision without the D4 fold). issues=True: every folded alert on its own, which is the scoring used
    before Phase 2."""
    covers = pred.get("covers", [])
    high = [c for c in covers if c["kind"] == "high_alert"]
    parts = [c for c in covers if c["kind"] == "issue"]
    return (parts if issues and parts else [pred]) + high


def _alert_matches(gold, pred, check_severity: bool) -> bool:
    if gold.alert_type != pred["alert_type"]:
        return False
    if check_severity and SEVERITY_ORDER[pred["severity"]] < SEVERITY_ORDER[gold.min_severity]:
        return False
    pd = {d.lower() for d in pred.get("drugs", [])}
    return all(any(g.lower() == d or g.lower() in _toks(d) for d in pd) for g in gold.drugs)


ATTRIBUTION_BUCKETS = ("correct", "ner_miss", "assertion_wrong", "retrieval_miss", "cutoff_drop",
                       "ranking_miss", "abstained", "wrong_code_unattributed")


def _attribute(g, p) -> str:
    """The first pipeline stage that lost a present gold code (exactly one bucket per code)."""
    gc = _code(g.code)
    if p is None:
        return "ner_miss"
    if p.get("assertion") != g.assertion:
        return "assertion_wrong"
    if _code(p.get("code")) == gc:
        return "correct"
    if "candidates_raw" not in p:              # no candidate information (e.g. older predictions)
        return "abstained" if not p.get("code") else "wrong_code_unattributed"
    if gc not in {_code(c) for c in p["candidates_raw"]}:
        return "retrieval_miss"
    if gc not in {_code(c) for c in p.get("candidates_final", [])}:
        return "cutoff_drop"
    return "ranking_miss" if p.get("code") else "abstained"


# ------------------------------------------------------------------ main evaluation
def evaluate(pairs: Sequence[Tuple[Any, Dict]], latencies: Optional[Dict[str, List[float]]] = None,
             cer_pairs: Optional[List[Tuple[str, str, str]]] = None) -> Dict[str, Any]:
    c3 = cf = n_icd = abstain = 0
    dx = [0, 0, 0]
    rx = [0, 0, 0]
    attr = defaultdict(lambda: [0, 0, 0])
    assert_ok = assert_n = 0
    norm_ok = norm_n = 0
    sev_found = sev_n = 0
    pred_alerts = pred_alerts_ok = 0
    all_alerts = all_alerts_ok = 0          # every displayed alert, INFO included (pre-fixes-6 definition)
    info_alerts = info_ok = 0
    pred_mod = pred_mod_ok = 0
    alt_precision = {"without_high_alert_fold": [0, 0], "unfolded": [0, 0]}
    probs, labels = [], []
    buckets = {b: 0 for b in ATTRIBUTION_BUCKETS}
    rec10 = [0, 0]
    recfin = [0, 0]
    by_class = defaultdict(lambda: [0, 0])
    tag_top1 = defaultdict(lambda: [0, 0])
    tag_rec10 = defaultdict(lambda: [0, 0])
    tag_assert = defaultdict(lambda: [0, 0])
    tag_alert = defaultdict(lambda: [0, 0])
    tag_records: Dict[str, int] = defaultdict(int)
    sugg_found = sugg_n = sugg_unexpected = sugg_leak = 0
    hz_found = hz_n = hz_active = 0
    false_positives: List[Dict[str, Any]] = []
    for gold, pred in pairs:
        by_text = gold.file is not None
        for t in gold.tags:
            tag_records[t] += 1
        dpairs, d_fn, d_fp = _match(gold.diagnoses, pred["diagnoses"], by_text)
        dx[0] += len(dpairs)
        dx[1] += len(d_fp)
        dx[2] += len(d_fn)
        matched = {id(g): p for g, p in dpairs}
        for g in gold.diagnoses:
            p = matched.get(id(g))
            if p is not None:
                assert_n += 1
                ok = p["assertion"] == g.assertion
                assert_ok += ok
                by_class[g.assertion][0] += ok
                by_class[g.assertion][1] += 1
                if g.tag:
                    tag_assert[g.tag][0] += ok
                    tag_assert[g.tag][1] += 1
            if g.assertion == "historical" and g.code:
                # personal-history Z code expected as a secondary code on a non-active mention
                hz_n += 1
                if p is not None and _code(g.code) in {_code(c) for c in
                                                       p.get("candidates_final", []) + p.get("additional_codes", [])}:
                    if p.get("assertion") == "present":
                        hz_active += 1          # right code, but the mention was coded as active
                    else:
                        hz_found += 1
            if g.assertion != "present" or not g.code:
                continue
            n_icd += 1
            gc = _code(g.code)
            hit = p is not None and _code(p.get("code")) == gc
            buckets[_attribute(g, p)] += 1
            if g.tag:
                tag_top1[g.tag][0] += hit
                tag_top1[g.tag][1] += 1
            if p is not None and "candidates_raw" in p:
                found = gc in {_code(c) for c in p["candidates_raw"]}
                rec10[0] += found
                rec10[1] += 1
                recfin[0] += gc in {_code(c) for c in p.get("candidates_final", [])}
                recfin[1] += 1
                if g.tag:
                    tag_rec10[g.tag][0] += found
                    tag_rec10[g.tag][1] += 1
            if p is None or not p.get("code"):
                abstain += p is not None
                continue
            cf += hit
            c3 += _code(p["code"])[:3] == gc[:3]
            if p.get("confidence") is not None:
                probs.append(float(p["confidence"]))
                labels.append(int(hit))

        # drug-inferred suggestions (BR-015): expected ones found, unexpected ones, and any that
        # lost the suggested_not_documented status (a leak into the active coded set)
        pred_sugg = pred.get("suggestions", [])
        got = {_code(x.get("code")) for x in pred_sugg}
        want = {_code(c) for c in gold.expected_suggestions}
        sugg_n += len(want)
        sugg_found += len(want & got)
        sugg_unexpected += len(got - want)
        sugg_leak += sum(1 for x in pred_sugg if x.get("status") != "suggested_not_documented")

        mpairs, m_fn, m_fp = _match(gold.medications, pred["medications"], by_text)
        rx[0] += len(mpairs)
        rx[1] += len(m_fp)
        rx[2] += len(m_fn)
        for g, p in mpairs:
            norm_n += 1
            norm_ok += g.generic_name.lower() == (p.get("generic_name") or "").lower()
            for a in ATTRIBUTES:
                gv, pv = getattr(g, a), p.get(a)
                if gv is not None and _eq(a, gv, pv):
                    attr[a][0] += 1
                else:
                    if gv is not None:
                        attr[a][2] += 1
                    if pv is not None:
                        attr[a][1] += 1
        for g in m_fn:
            for a in ATTRIBUTES:
                if getattr(g, a) is not None:
                    attr[a][2] += 1

        for ga in gold.expected_alerts:
            if ga.min_severity in SEVERE:
                sev_n += 1
                sev_found += any(alert_hit(ga, pa, True) for pa in pred["alerts"])
        for pa in pred["alerts"]:
            hit = any(alert_hit(ga, pa, False) for ga in gold.expected_alerts)
            for how, issues in (("without_high_alert_fold", False), ("unfolded", True)):
                for u in unfold(pa, issues):
                    if u["severity"] != "info":
                        alt_precision[how][1] += 1
                        alt_precision[how][0] += any((alert_hit if u is pa else _alert_matches)(ga, u, False)
                                                     for ga in gold.expected_alerts)
            all_alerts += 1
            all_alerts_ok += hit
            if pa["severity"] == "info":            # informational, not actionable: reported separately
                info_alerts += 1
                info_ok += hit
                continue
            pred_alerts += 1
            pred_alerts_ok += hit
            for t in gold.tags:
                tag_alert[t][0] += hit
                tag_alert[t][1] += 1
            if not hit:
                false_positives.append({"record_id": gold.record_id, **{k: pa.get(k) for k in
                                        ("alert_type", "severity", "drugs", "checker", "title", "source_reference")
                                        if k in pa}})
            if SEVERITY_ORDER[pa["severity"]] >= SEVERITY_ORDER["moderate"]:
                pred_mod += 1
                pred_mod_ok += hit

    tp = sum(v[0] for v in attr.values())
    fp = sum(v[1] for v in attr.values())
    fn = sum(v[2] for v in attr.values())
    out: Dict[str, Any] = {
        "icd_top1_full": _prop(cf, n_icd),
        "icd_top1_3char": _prop(c3, n_icd),
        "icd_abstention_rate": _prop(abstain, n_icd),
        "ner_f1_diagnoses": _f1(*dx),
        "ner_f1_drugs": _f1(*rx),
        "assertion_accuracy": _prop(assert_ok, assert_n),
        "drug_normalization_accuracy": _prop(norm_ok, norm_n),
        "medication_attribute_f1": dict(_f1(tp, fp, fn), by_attribute={a: _f1(*attr[a]) for a in ATTRIBUTES}),
        "severe_alert_recall": _prop(sev_found, sev_n),
        "alert_precision": dict(_prop(pred_alerts_ok, pred_alerts),
                                scope="actionable alerts: every displayed alert except INFO (severity not graded), "
                                      "minor flags included (fixes-6)"),
        "alert_precision_without_high_alert_fold": dict(
            _prop(*alt_precision["without_high_alert_fold"]), scope="as alert_precision, with ISMP high-alert flags "
            "shown inside another alert counted as alerts of their own (ADR 0007, D4)"),
        "alert_precision_unfolded": dict(
            _prop(*alt_precision["unfolded"]), scope="every rule alert counted on its own, whatever alert it is shown "
            "in: the scoring before Phase 2"),
        "alert_precision_all_displayed": dict(_prop(all_alerts_ok, all_alerts),
                                              scope="every displayed alert, INFO included (definition before fixes-6)"),
        "info_alerts": {"count": info_alerts, "matching_gold": info_ok,
                        "scope": "INFO alerts (listed, severity not graded); not in alert_precision"},
        "alert_precision_moderate_plus": dict(_prop(pred_mod_ok, pred_mod), scope="alerts of moderate severity or worse"),
        "ece": {"value": round(ece(probs, labels), 4) if probs else None, "n": len(probs)},
        # per-stage view: where each present gold code was lost
        "candidate_recall_at_10": dict(_prop(*rec10), scope="present gold codes whose mention NER found; "
                                       "raw retriever top-10 before the score cut-off"),
        "candidate_recall_final": dict(_prop(*recfin), scope="same mentions; candidates left after the "
                                       "cut-off, plausibility and assertion gating"),
        "icd_error_attribution": {"n": n_icd, "buckets": buckets},
        "assertion_accuracy_by_class": {k: _prop(*v) for k, v in sorted(by_class.items())},
        "inferred_suggestion_recall": _prop(sugg_found, sugg_n),
        "inferred_unexpected_suggestions": sugg_unexpected,
        "inferred_leak_count": sugg_leak,
        "history_zcode_recall": dict(_prop(hz_found, hz_n), scope="expected history Z codes (Z86/Z87 "
                                     "personal history, Z90 status) found among the codes of a mention "
                                     "not asserted present"),
        "history_zcode_as_active": hz_active,
        "by_tag": {t: {"records": tag_records.get(t, 0), "alerts_raised": tag_alert[t][1] if t in tag_alert else 0,
                       "icd_top1_full": _prop(*tag_top1[t]) if t in tag_top1 else None,
                       "candidate_recall_at_10": _prop(*tag_rec10[t]) if t in tag_rec10 else None,
                       "assertion_accuracy": _prop(*tag_assert[t]) if t in tag_assert else None,
                       "alert_precision": _prop(*tag_alert[t]) if t in tag_alert else None}
                   for t in sorted(set(tag_top1) | set(tag_rec10) | set(tag_assert) | set(tag_alert) | set(tag_records))},
        "alert_false_positives": false_positives,
    }
    lat = latencies or {}
    out["latency_p95_seconds"] = {"value": percentile([x for v in lat.values() for x in v], 0.95),
                                  "by_input": {k: {"p95": percentile(v, 0.95), "n": len(v)} for k, v in lat.items()}}
    out["latency_p95_text_seconds"] = {"value": percentile(lat.get("text", []), 0.95), "n": len(lat.get("text", []))}
    out["latency_p95_scanned_seconds"] = {"value": percentile(lat.get("scanned", []), 0.95), "n": len(lat.get("scanned", []))}
    printed = [cer(r, h) for r, h, q in (cer_pairs or []) if q == "printed"]
    out["ocr_cer_printed"] = {"value": round(sum(printed) / len(printed), 4) if printed else None, "n": len(printed)}
    hand = [cer(r, h) for r, h, q in (cer_pairs or []) if q != "printed"]
    out["ocr_cer_handwritten"] = {"value": round(sum(hand) / len(hand), 4) if hand else None, "n": len(hand)}
    return out


def stratified(pairs: Sequence[Tuple[Any, Dict]], min_n: int = 30, dimensions=None) -> Dict[str, Any]:
    """Per-stratum metrics and the fairness gap (max - min, in percentage points) per dimension."""
    from src.evaluation.schema import STRATA_DIMENSIONS
    dims = dimensions or STRATA_DIMENSIONS
    strata: Dict[str, Dict[str, Any]] = {}
    fairness: Dict[str, Dict[str, Any]] = {}
    for dim in dims:
        groups: Dict[str, list] = defaultdict(list)
        for g, p in pairs:
            groups[g.strata.get(dim, "unknown")].append((g, p))
        per = {k: {"n_records": len(v), **{m: evaluate(v)[m] for m in FAIRNESS_METRICS}} for k, v in groups.items()}
        strata[dim] = per
        fairness[dim] = {}
        for m in FAIRNESS_METRICS:
            vals = {k: v[m]["value"] for k, v in per.items()
                    if k != "unknown" and v[m]["value"] is not None and v["n_records"] >= min_n}
            if len(vals) < 2:
                fairness[dim][m] = {"gap_points": None, "exceeds_target": None, "groups_with_min_n": len(vals)}
            else:
                gap = round((max(vals.values()) - min(vals.values())) * 100, 2)
                fairness[dim][m] = {"gap_points": gap, "exceeds_target": gap > TARGETS["fairness_gap_points"][1],
                                    "groups_with_min_n": len(vals)}
    return {"strata": strata, "fairness": fairness, "min_n": min_n}


def check_targets(m: Dict[str, Any], fairness: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, (op, t) in TARGETS.items():
        if k == "fairness_gap_points":
            gaps = [v["gap_points"] for d in fairness.values() for v in d.values() if v["gap_points"] is not None]
            val = max(gaps) if gaps else None
        else:
            val = m.get(k, {}).get("value")
        ok = None if val is None else (val >= t if op == ">=" else val <= t)
        out[k] = {"target": f"{op} {t}", "value": val, "met": ok}
    return out
