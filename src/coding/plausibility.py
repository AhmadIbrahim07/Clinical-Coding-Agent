"""
Age/sex plausibility of ICD-10-CM candidates and final code statuses (user request 2026-11-26).

General rules, driven by data/coding/age_sex_edits.json (cited; chapter scope, code ranges and code
titles, modelled on the CMS Medicare Code Editor age/sex edits):
- a candidate whose code range or title conflicts with the patient's DOCUMENTED age or sex is
  removed; the next candidate becomes the selection (ranks renumbered). Removed codes are listed in
  an ADVISORY_AGE_SEX_EXCLUDED flag so a coder can see what was dropped and why;
- unknown age or sex never filters (each dimension is checked only when documented);
- the perinatal rule keeps a code when the documented diagnosis itself states a perinatal origin
  (Official Guidelines I.C.16.a.4);
- alternatives (rank 2+) below ICD_MIN_ALTERNATIVE_SCORE are dropped;
- finalize_statuses(): only the selected code can be "confirmed"; alternatives are "suggested".
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from src.config import settings
from src.nlp.text_utils import has_any_term
from src.schemas.canonical import CodedDiagnosis, CodingStatus

_lock = threading.Lock()
_rules: Optional[Dict[str, Any]] = None


def _load() -> Dict[str, Any]:
    global _rules
    with _lock:
        if _rules is None:
            p = Path(settings.DATA_DIR) / "coding" / "age_sex_edits.json"
            _rules = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"_meta": {}, "rules": []}
        return _rules


def _norm(code: str) -> str:
    return code.upper().strip()


def _in_range(code: str, lo: str, hi: str) -> bool:
    c = _norm(code)
    return c[:len(lo)] >= lo.upper() and c[:len(hi)] <= hi.upper()


def _sex(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    v = value.strip().lower()
    return "F" if v in ("f", "female", "woman") else ("M" if v in ("m", "male", "man") else None)


def _fmt_age(age: Optional[float]) -> str:
    if age is None:
        return "unknown"
    if age < 1:
        days = round(age * 365.25)
        return f"{days} days"
    return f"{age:g} years"


def _rule_applies(rule: Dict[str, Any], code: str, title: str, skip_titles: Iterable[str]) -> bool:
    if any(_in_range(code, lo, hi) for lo, hi in rule.get("ranges", [])):
        return True
    t = (title or "").lower()
    if not rule.get("title_terms") or any(t.startswith(p) for p in skip_titles):
        return False
    if rule.get("title_excludes") and has_any_term(t, rule["title_excludes"]):
        return False
    return has_any_term(t, rule["title_terms"])


def conflict(code: str, title: str, age_years: Optional[float], sex: Optional[str],
             documented_text: str = "") -> Optional[Dict[str, str]]:
    """The first rule the candidate breaks for this patient, or None. Unknown age / sex: not checked."""
    data = _load()
    skip = [s.lower() for s in data.get("_meta", {}).get("title_rules_skip_prefixes", [])]
    s = _sex(sex)
    for rule in data.get("rules", []):
        if not _rule_applies(rule, code, title, skip):
            continue
        broken = False
        if s and rule.get("sex") and s != rule["sex"]:
            broken = True
        if age_years is not None:
            if rule.get("min_age_years") is not None and age_years < rule["min_age_years"]:
                broken = True
            if rule.get("max_age_years") is not None and age_years >= rule["max_age_years"] + (
                    0 if rule["id"] == "perinatal" else 1):
                broken = True
        if broken and rule.get("unless_documented_terms") and has_any_term(documented_text or "",
                                                                            rule["unless_documented_terms"]):
            broken = False
        if broken:
            msg = rule.get("message", rule["id"]).format(age=_fmt_age(age_years),
                                                         sex={"F": "female", "M": "male"}.get(s, "unknown-sex"))
            return {"rule": rule["id"], "message": msg}
    return None


def apply(diagnoses: List[CodedDiagnosis], age_years: Optional[float], sex: Optional[str]) -> None:
    """Remove implausible candidates (and additional codes) and weak alternatives, in place."""
    min_alt = settings.ICD_MIN_ALTERNATIVE_SCORE
    for d in diagnoses:
        if not d.codes and not d.additional_codes:
            continue
        text = d.concept_text or d.documented_text
        kept, dropped = [], []
        for c in d.codes:
            bad = conflict(c.code, c.title, age_years, sex, text)
            (dropped.append((c.code, bad["message"])) if bad else kept.append(c))
        had_codes = bool(d.codes)
        if kept:
            kept = [kept[0]] + [c for c in kept[1:] if c.confidence >= min_alt]
        for i, c in enumerate(kept, 1):
            c.rank = i
        d.codes = kept
        add_kept = []
        for c in d.additional_codes:
            bad = conflict(c.code, c.title, age_years, sex, text)
            (dropped.append((c.code, bad["message"])) if bad else add_kept.append(c))
        d.additional_codes = add_kept
        if dropped:
            flag = "ADVISORY_AGE_SEX_EXCLUDED: " + "; ".join(f"{code} ({why})" for code, why in dropped)
            if flag not in d.rule_flags:
                d.rule_flags.append(flag)
        if had_codes and not d.codes and "no_code_plausible_for_age_sex" not in d.rule_flags:
            d.rule_flags.append("no_code_plausible_for_age_sex")   # routes to review: a coder decides


_qualifiers: Optional[List[Dict[str, Any]]] = None


def _load_qualifiers() -> List[Dict[str, Any]]:
    global _qualifiers
    with _lock:
        if _qualifiers is None:
            p = Path(settings.DATA_DIR) / "coding" / "alternative_qualifiers.json"
            data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"qualifiers": []}
            _qualifiers = [dict(q, _patterns=[re.compile(x, re.IGNORECASE) for x in q.get("note_patterns", [])])
                           for q in data.get("qualifiers", [])]
        return _qualifiers


def unsupported_qualifier(title: str, document_text: str) -> Optional[str]:
    """The first qualifier the code title adds that the note never mentions, or None."""
    t = (title or "").lower()
    for q in _load_qualifiers():
        if not has_any_term(t, q["title_terms"]):
            continue
        if has_any_term(document_text or "", q["note_terms"]) or any(p.search(document_text or "") for p in q["_patterns"]):
            continue
        return q["id"]
    return None


def apply_qualifiers(diagnoses: List[CodedDiagnosis], document_text: str) -> None:
    """Drop ALTERNATIVES whose title adds a qualifier (stoma, neonatal, postprocedural, pregnancy ...)
    that the note never mentions (data/coding/alternative_qualifiers.json). The selected code is
    never touched; dropped alternatives are not refilled."""
    for d in diagnoses:
        if len(d.codes) < 2:
            continue
        kept, dropped = [d.codes[0]], []
        for c in d.codes[1:]:
            q = unsupported_qualifier(c.title, document_text)
            (dropped.append(f"{c.code} ({q})") if q else kept.append(c))
        if dropped:
            for i, c in enumerate(kept, 1):
                c.rank = i
            d.codes = kept
            flag = "ADVISORY_QUALIFIER_NOT_DOCUMENTED: " + "; ".join(dropped)
            if flag not in d.rule_flags:
                d.rule_flags.append(flag)


# A diagnosis carrying one of these flags is never auto-confirmed: a human must look (RB-4, RB-10, RB-15).
NEVER_CONFIRM_FLAGS = ("from_line_with_injected_text", "unheaded_line_not_in_dictionary", "non_billable_code")


def finalize_statuses(diagnoses: List[CodedDiagnosis]) -> None:
    """Only the selected code can be confirmed; alternatives are suggestions (drug-inferred stay so).
    Nothing flagged NEVER_CONFIRM_FLAGS is confirmed."""
    for d in diagnoses:
        if any(f in d.rule_flags for f in NEVER_CONFIRM_FLAGS):
            for c in d.codes + d.additional_codes:
                if c.status == CodingStatus.CONFIRMED:
                    c.status = CodingStatus.NEEDS_REVIEW
            if d.status == CodingStatus.CONFIRMED:
                d.status = CodingStatus.NEEDS_REVIEW
        for c in d.codes[1:]:
            if c.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED:
                c.status = CodingStatus.SUGGESTED
