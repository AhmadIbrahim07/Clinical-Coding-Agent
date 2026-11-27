"""
Deterministic extraction of CANDIDATE knowledge rules (Phase I3). No LLM, no guessing:

- every candidate carries the source sentence(s) as evidence with a link and version;
- a value is proposed only when the source gives exactly one; when sources disagree or give no
  number, `proposed` is None and the distinct values are listed in `options` for the pharmacist;
- nothing produced here affects a patient result until a pharmacist approves it (src/knowledge/store.py).

Candidate shape:
  {"kind", "drug_rxcui", "drug_name", "subject", "context", "proposed", "options", "evidence", "note"}
kinds: max_daily_dose, renal, ddi, contraindication, indication, pregnancy, lactation.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from src.nlp.text_utils import find_term, has_term

ONC_PATH = Path(__file__).resolve().parents[2] / "data" / "knowledge" / "sources" / "onc_high_priority_ddi_2012.json"
LABEL_SOURCE = "FDA prescribing information (openFDA / DailyMed)"
SNIPPET = 600

_NUM = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
_UNIT = r"(mg|mcg|µg|micrograms?|grams?|g)\b"
_PER_DAY = r"(?:per\s+day|daily|a\s+day|/\s*day|in\s+(?:a\s+)?24[- ]hours?|per\s+24\s+hours|once\s+daily)"
# Weight- or body-surface-based amounts ("75 mg/kg", "0.61 mg per kg") are never read as a flat mg limit.
_NOT_PER_KG = r"(?!\s*(?:/|per)\s*(?:kg|m\s*2|m²|square|body))"
_DOSE_PATTERNS = [
    # "maximum (recommended) (total) daily dose/dosage (is|of) 2,550 mg"
    re.compile(rf"maximum\s+(?:recommended\s+)?(?:total\s+)?daily\s+dos(?:e|age)\s+(?:\w+\s+){{0,4}}?{_NUM}\s*{_UNIT}{_NOT_PER_KG}", re.I),
    # "not to exceed 3,750 mg per day"
    re.compile(rf"(?:not|never)\s+(?:to\s+)?exceed\s+(?:a\s+total\s+of\s+)?{_NUM}\s*{_UNIT}{_NOT_PER_KG}\s*{_PER_DAY}", re.I),
    # "maximum dose 10 mg once daily", "the maximum dose is 10 mg once daily", "up to a maximum of 2000 mg once daily"
    re.compile(rf"maximum\s+(?:recommended\s+)?(?:total\s+)?(?:dose|dosage)?\s*(?:is\s+|of\s+)?{_NUM}\s*{_UNIT}{_NOT_PER_KG}\s*{_PER_DAY}", re.I),
]
# A sentence about children only is not an adult limit (population is "adult").
_PAEDIATRIC = re.compile(r"\b(pediatric|paediatric|children|child|adolescents?|infants?|neonates?|years of age)\b", re.I)
_ADULT = re.compile(r"\badults?\b", re.I)
_WINDOW = 260
_RENAL = re.compile(r"\b(eGFR|estimated glomerular filtration rate|creatinine clearance|CrCl|CLcr)\b", re.I)
_BELOW = re.compile(rf"(?:below|less\s+than|<|under|lower\s+than)\s*{_NUM}", re.I)
_BETWEEN = re.compile(rf"between\s+{_NUM}\s+(?:and|to)\s+(?:less\s+than\s+)?{_NUM}", re.I)
_CI_WORDS = re.compile(r"\b(contraindicated|do not use|should not be used|not recommended|must not be used)\b", re.I)
_ADJUST_WORDS = re.compile(r"\b(reduce|reduced|adjust|adjustment|decrease|lower dose|not exceed|caution|monitor)\b", re.I)
_AVOID = re.compile(r"\b(avoid|contraindicated|do not (?:use|co-?administer|take|combine)|not recommended|"
                    r"should not be (?:used|co-?administered|taken))\b", re.I)
_SENT = re.compile(r"(?<=[.;])\s+(?=[A-Z(•○\d])")
SKIP_MEDRT_CI = {"D004342": "Drug Hypersensitivity is handled by the allergy check"}


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def _to_mg(value: float, unit: str) -> float:
    u = unit.lower()
    if u in ("mcg", "µg") or u.startswith("microgram"):
        return round(value / 1000.0, 6)
    if u in ("g", "gram", "grams"):
        return value * 1000.0
    return value


def _sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENT.split(" ".join(text.split())) if s.strip()]


def _section(label: Dict[str, Any], name: str) -> str:
    v = label.get(name)
    return " ".join(v) if isinstance(v, list) else (v or "")


def _window(s: str, start: int, end: int) -> str:
    """The part of a (possibly very long, unpunctuated) sentence around the match."""
    a, b = max(0, start - _WINDOW), min(len(s), end + _WINDOW)
    return ("..." if a else "") + s[a:b] + ("..." if b < len(s) else "")


def _label_evidence(label: Dict[str, Any], section: str, text: str) -> Dict[str, Any]:
    eff = str(label.get("effective_time") or "")
    date = f"{eff[:4]}-{eff[4:6]}-{eff[6:8]}" if len(eff) == 8 else eff
    return {"source": LABEL_SOURCE, "section": section, "text": text[:SNIPPET],
            "url": f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={label.get('set_id')}",
            "version": f"{label.get('version')} ({date})"}


def _cand(kind, drug, subject, proposed=None, options=None, evidence=None, context=None, note=None):
    return {"kind": kind, "drug_rxcui": drug["rxcui"], "drug_name": drug["name"], "subject": subject,
            "context": context or {}, "proposed": proposed, "options": options or [], "evidence": evidence or [],
            "note": note}


def candidate_key(c: Dict[str, Any]) -> str:
    """Stable identity: interaction pairs are symmetric; everything else is per drug."""
    return c["subject"] if c["kind"] == "ddi" else f"{c['drug_rxcui']}:{c['subject']}"


# ------------------------------------------------------------------ label selection


def select_labels(results: Iterable[Dict[str, Any]], target_rxcui: str, catalog) -> Dict[str, Dict[str, Any]]:
    """Newest single-ingredient human Rx label per route whose substance maps to the target ingredient."""
    best: Dict[str, Dict[str, Any]] = {}
    for lab in results:
        ofda = lab.get("openfda") or {}
        subs = ofda.get("substance_name") or []
        if len(subs) != 1 or "HUMAN PRESCRIPTION DRUG" not in (ofda.get("product_type") or []):
            continue
        rec = catalog.lookup_exact(subs[0])
        if not rec or rec.get("ingredient_rxcuis") != [target_rxcui]:
            continue
        for route in ofda.get("route") or ["unknown"]:
            r = route.lower()
            if r not in best or str(lab.get("effective_time", "")) > str(best[r].get("effective_time", "")):
                best[r] = lab
    return best


# ------------------------------------------------------------------ label extraction


def _max_dose(drug, route, label) -> Dict[str, Any]:
    text = _section(label, "dosage_and_administration")
    found: Dict[float, Dict[str, Any]] = {}
    for s in _sentences(text):
        if _PAEDIATRIC.search(s) and not _ADULT.search(s):
            continue
        for p in _DOSE_PATTERNS:
            for m in p.finditer(s):
                mg = _to_mg(_num(m.group(1)), m.group(2))
                found.setdefault(mg, _label_evidence(label, "dosage_and_administration", _window(s, m.start(), m.end())))
    opts = [{"max_daily_dose_mg": v, "route": route, "population": "adult"} for v in sorted(found)]
    proposed = opts[0] if len(opts) == 1 else None
    return _cand("max_daily_dose", drug, f"max_daily_dose:{route}", proposed, opts if len(opts) > 1 else [],
                 list(found.values()), {"route": route},
                 None if found else "no maximum daily dose found in label")


def _renal(drug, label) -> List[Dict[str, Any]]:
    per_action: Dict[str, Dict[str, Any]] = {}
    for sec in ("contraindications", "dosage_and_administration", "use_in_specific_populations", "warnings_and_cautions"):
        for s in _sentences(_section(label, sec)):
            m = _RENAL.search(s)
            if not m:
                continue
            measure = "egfr" if m.group(1).lower() in ("egfr", "estimated glomerular filtration rate") else "crcl"
            rng = _BETWEEN.search(s)
            if rng:
                action, thr = "adjust", _num(rng.group(2))
            else:
                b = _BELOW.search(s)
                if not b:
                    continue
                thr = _num(b.group(1))
                if sec == "contraindications" or _CI_WORDS.search(s):
                    action = "contraindicated"
                elif _ADJUST_WORDS.search(s):
                    action = "adjust"
                else:
                    continue
            slot = per_action.setdefault(action, {"values": {}, "evidence": []})
            slot["values"][(thr, measure)] = True
            slot["evidence"].append(_label_evidence(label, sec, _window(s, m.start(), m.end())))
    out = []
    for action, slot in per_action.items():
        opts = [{"threshold": t, "measure": ms, "apply_to_egfr": ms == "egfr"} for t, ms in sorted(slot["values"])]
        out.append(_cand("renal", drug, f"renal:{action}", opts[0] if len(opts) == 1 else None,
                         opts if len(opts) > 1 else [], slot["evidence"], {"action": action}))
    return out


def _ddi(drug, label, names: Dict[str, str]) -> List[Dict[str, Any]]:
    hits: Dict[str, Dict[str, Any]] = {}
    for sec, grade in (("contraindications", "contraindicated"), ("boxed_warning", "major"),
                       ("warnings_and_cautions", None), ("drug_interactions", None)):
        for s in _sentences(_section(label, sec)):
            if grade is None and not _AVOID.search(s):
                continue
            for name, rxcui in names.items():
                if rxcui == drug["rxcui"]:
                    continue
                m = find_term(s, name)
                if not m:
                    continue
                h = hits.setdefault(rxcui, {"name": name, "grades": [], "evidence": []})
                h["grades"].append(grade)
                h["evidence"].append(_label_evidence(label, sec, _window(s, m.start(), m.end())))
    out = []
    for rxcui, h in hits.items():
        lo, hi = sorted((drug["rxcui"], rxcui))
        grade = "contraindicated" if "contraindicated" in h["grades"] else ("major" if "major" in h["grades"] else None)
        proposed = {"severity": grade, "message": f"{drug['name'].title()} with {h['name']}: see prescribing information."} \
            if grade else None
        out.append(_cand("ddi", drug, f"ddi:{lo}|{hi}", proposed, [], h["evidence"],
                         {"other_rxcui": rxcui, "other_name": h["name"]}))
    return out


def _population(drug, label, kind, sections, boxed_terms) -> Optional[Dict[str, Any]]:
    ev = []
    for sec in sections:
        t = _section(label, sec)
        if t:
            ev.append(_label_evidence(label, sec, " ".join(t.split())))
            break
    for s in _sentences(_section(label, "boxed_warning")):
        if re.search(boxed_terms, s, re.I):
            ev.append(_label_evidence(label, "boxed_warning", s))
    return _cand(kind, drug, kind, None, [], ev) if ev else None


def from_label(drug: Dict[str, str], route: str, label: Dict[str, Any], names: Dict[str, str]) -> List[Dict[str, Any]]:
    out = [_max_dose(drug, route, label)] + _renal(drug, label) + _ddi(drug, label, names)
    for kind, secs, boxed in (("pregnancy", ("pregnancy",), r"fetal|pregnan"),
                              ("lactation", ("lactation", "nursing_mothers"), r"breast|lactat|nursing")):
        c = _population(drug, label, kind, secs, boxed)
        if c:
            out.append(c)
    return out


# ------------------------------------------------------------------ MED-RT


def _uninvert(name: str) -> List[str]:
    terms = [name]
    if ", " in name:
        terms.append(" ".join(reversed(name.split(", "))))
        terms.append(name.replace(",", ""))
    return list(dict.fromkeys(terms))


def from_medrt(drug: Dict[str, str], relations: List[Dict[str, str]], release: str) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for r in relations:
        key = (r["rela"], r["classId"])
        if key in seen:
            continue
        seen.add(key)
        ev = [{"source": f"MED-RT via NLM RxClass ({release})", "section": r["rela"],
               "text": f"{drug['name']} {r['rela']} {r['className']} ({r['classId']})",
               "url": f"https://mor.nlm.nih.gov/RxClass/search?query={r['classId']}", "version": release}]
        if r["rela"] == "may_treat":
            out.append(_cand("indication", drug, f"indication:medrt:{r['classId']}",
                             {"indication": r["className"], "terms": _uninvert(r["className"])}, [], ev))
        elif r["rela"] == "ci_with" and r["classId"] not in SKIP_MEDRT_CI:
            out.append(_cand("contraindication", drug, f"contraindication:medrt:{r['classId']}",
                             {"condition": r["className"], "condition_terms": _uninvert(r["className"]),
                              "icd10cm_prefixes": [], "severity": "contraindicated",
                              "message": f"{drug['name'].title()} is contraindicated in {r['className']} (MED-RT)."}, [], ev))
    return out


# ------------------------------------------------------------------ ONC high-priority list


def _onc_member(data, member, catalog):
    name = data["_meta"].get("spelling_corrections", {}).get(member, member).lower()
    rec = catalog.lookup_exact(name)
    if not rec or len(rec.get("ingredient_rxcuis") or []) != 1:
        return None
    return rec["ingredient_rxcuis"][0], rec["generic_name"].lower()


def from_onc(data: Dict[str, Any], catalog) -> List[Dict[str, Any]]:
    meta = data["_meta"]
    out = []
    for p in data["pairs"]:
        a_side = [x for x in (_onc_member(data, m, catalog) for m in p["object_members"]) if x]
        b_side = [x for x in (_onc_member(data, m, catalog) for m in p["precipitant_members"]) if x]
        for ra, na in a_side:
            for rb, nb in b_side:
                if ra == rb:
                    continue
                lo, hi = sorted((ra, rb))
                ev = [{"source": meta["citation"], "section": f"Table 2 row {p['row']}: {p['object']} + {p['precipitant']}",
                       "text": f"{p['object']} ({na}) with {p['precipitant']} ({nb}): contraindicated for concurrent use "
                               "(expert panel high-priority list)." +
                               (" Object members expanded from the class name." if p.get("members_source") else ""),
                       "url": meta["url"], "version": "2012"}]
                out.append(_cand("ddi", {"rxcui": ra, "name": na}, f"ddi:{lo}|{hi}",
                                 {"severity": "contraindicated",
                                  "message": f"{na.title()} with {nb}: high-priority interaction, contraindicated for "
                                             "concurrent use (ONC expert panel, Phansalkar 2012)."},
                                 [], ev, {"other_rxcui": rb, "other_name": nb}))
    return out


def from_onc_unresolved(data: Dict[str, Any], catalog) -> List[str]:
    names = {m for p in data["pairs"] for m in p["object_members"] + p["precipitant_members"]}
    return sorted(m for m in names if not _onc_member(data, m, catalog))


# ------------------------------------------------------------------ merge


def merge(cands: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Combine candidates with the same key: evidence and options are unioned; a value stays proposed
    only if every source that proposed one proposed the same value."""
    by: Dict[str, Dict[str, Any]] = {}
    proposals: Dict[str, List[Any]] = {}
    for c in cands:
        k = candidate_key(c)
        if k not in by:
            by[k] = {**c, "evidence": list(c["evidence"]), "options": list(c["options"])}
            proposals[k] = [c["proposed"]] if c["proposed"] is not None else []
            continue
        m = by[k]
        for e in c["evidence"]:
            if e not in m["evidence"]:
                m["evidence"].append(e)
        for o in c["options"]:
            if o not in m["options"]:
                m["options"].append(o)
        if c["proposed"] is not None:
            proposals[k].append(c["proposed"])
        if not m.get("note"):
            m["note"] = c.get("note")
    for k, m in by.items():
        ps = proposals[k]
        distinct = [p for i, p in enumerate(ps) if p not in ps[:i]]
        if len(distinct) == 1:
            m["proposed"] = distinct[0]
        else:
            m["proposed"] = None
            for p in distinct:
                if p not in m["options"]:
                    m["options"].append(p)
        if m["evidence"] and m.get("note") == "no maximum daily dose found in label" and (m["options"] or m["proposed"]):
            m["note"] = None
    return list(by.values())
