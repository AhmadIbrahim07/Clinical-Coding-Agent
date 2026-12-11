"""
Age/sex plausibility of ICD-10-CM candidates and final code statuses (RB-17, robustness-fixes-3).

Edit lists: data/coding/mce_edits.json, built by scripts/build_mce_edits.py from official files only:
CMS Medicare Code Editor v44 (FY2027) age lists (newborn 0, pediatric 0-17, maternity 9-64, adult 15-124);
CMS MCE v41.1 sex lists (CMS deactivated the sex edit on 10/01/2024; v41.1 is the last official list),
mapped to FY2027 codes; the FY2027 tabular Chapter 16 note (newborn records only).

A conflict NEVER recodes the documented diagnosis to another condition:
- the SELECTED (rank-1) code conflicts with the recorded sex or age -> the documented diagnosis is kept,
  no code is assigned, a sex_diagnosis_conflict / age_diagnosis_conflict flag quotes the evidence and a
  non-leading clinician query is raised; the diagnosis goes to review and is never confirmed;
- the one exception is retrieval over-specification on an AGE conflict: a code whose title adds a newborn,
  congenital or pregnancy qualifier the note never mentions (alternative_qualifiers.json) is not the documented
  condition, so it is dropped (ADVISORY_AGE_SEX_EXCLUDED) and the next candidate stands;
- a conflicting alternative (rank 2+) or additional code is dropped (ADVISORY_AGE_SEX_EXCLUDED); the
  selection does not change;
- sex not recorded and the selected code is sex-specific: the code is kept, flagged sex_not_recorded and
  never confirmed; sex is never inferred from a diagnosis. Unknown age: age edits are not checked;
- Official Guidelines I.C.16.a.4: a Chapter 16 (perinatal) code stays when the documented diagnosis
  states a perinatal origin;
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

SEX_CONFLICT = "sex_diagnosis_conflict"
AGE_CONFLICT = "age_diagnosis_conflict"
SEX_NOT_RECORDED = "sex_not_recorded"
EXCLUDED = "ADVISORY_AGE_SEX_EXCLUDED"
# Official Guidelines I.C.16.a.4: a condition that originated in the perinatal period may be coded
# throughout life; the documented diagnosis has to say so.
PERINATAL_ORIGIN_TERMS = ("neonatal", "newborn", "perinatal", "prematurity", "premature birth", "born preterm",
                          "birth injury", "congenital", "of the newborn", "originating in the perinatal period")
# Title qualifiers (alternative_qualifiers.json) that make an age-specific code an over-specification when
# the note never mentions them, e.g. P35.8 "Other congenital viral diseases" for "chickenpox" in an adult.
AGE_QUALIFIERS = ("perinatal", "pregnancy", "congenital")
_SEX_NAME = {"F": "Female", "M": "Male"}


def _load() -> Dict[str, Any]:
    global _rules
    with _lock:
        if _rules is None:
            p = Path(settings.DATA_DIR) / "coding" / "mce_edits.json"
            data = json.loads(p.read_text(encoding="utf-8"))
            data["_sets"] = {
                "sex": {s: frozenset(v["codes"]) for s, v in data["sex"].items()},
                "age": {k: frozenset(v["codes"]) for k, v in data["age"].items()},
            }
            _rules = data
        return _rules


def _norm(code: str) -> str:
    return (code or "").upper().strip()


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


def sex_of_code(code: str) -> Optional[str]:
    """'F' / 'M' when the code is on a female-only / male-only list, else None."""
    c = _norm(code)
    for s, codes in _load()["_sets"]["sex"].items():
        if c in codes:
            return s
    return None


def conflict(code: str, title: str, age_years: Optional[float], sex: Optional[str],
             documented_text: str = "") -> Optional[Dict[str, str]]:
    """The first edit the code breaks for this patient, or None. Unknown age / sex: that edit is not checked.
    Returns {"kind": "sex"|"age", "rule", "message"}."""
    data = _load()
    c = _norm(code)
    s = _sex(sex)
    only = sex_of_code(c)
    if s and only and s != only:
        return {"kind": "sex", "rule": {"F": "female", "M": "male"}[only],
                "message": f"{c} is {'female' if only == 'F' else 'male'}-only; recorded sex {_SEX_NAME[s]}"}
    if age_years is None:
        return None
    for rid, edit in data["age"].items():
        if c not in data["_sets"]["age"][rid]:
            continue
        lo, hi = edit["min_age_years"], edit["max_age_years"]
        if lo <= age_years < hi + 1:
            continue
        if edit.get("perinatal_origin_exception") and has_any_term(documented_text or "", PERINATAL_ORIGIN_TERMS):
            continue
        band = f"age {lo}" if lo == hi else f"ages {lo}-{hi}"
        return {"kind": "age", "rule": rid,
                "message": f"{c} is a {rid.replace('_', ' ')} code ({band}); patient aged {_fmt_age(age_years)}"}
    return None


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


def _quote(d: CodedDiagnosis) -> str:
    return _one_line(d.evidence[0].text if d.evidence else d.documented_text)


def _overspecified(bad: Dict[str, str], title: str, document_text: str) -> Optional[str]:
    """An AGE conflict caused by a newborn / pregnancy qualifier the note never mentions."""
    if bad["kind"] != "age":
        return None
    q = unsupported_qualifier(title, document_text)
    return q if q in AGE_QUALIFIERS else None


def _abstain(d: CodedDiagnosis, bad: Dict[str, str], sex_evidence: Optional[str]) -> None:
    quote = _quote(d)
    flag_name = SEX_CONFLICT if bad["kind"] == "sex" else AGE_CONFLICT
    ev = f' ("{_one_line(sex_evidence)}")' if bad["kind"] == "sex" and sex_evidence else ""
    flag = f'{flag_name}: "{quote}" -> {bad["message"]}{ev}'
    if not any(f.startswith(flag_name) for f in d.rule_flags):
        d.rule_flags.append(flag)
    d.codes, d.additional_codes = [], []
    d.status = CodingStatus.NEEDS_REVIEW
    what = "sex" if bad["kind"] == "sex" else "age"
    question = (f'The documented diagnosis "{quote}" does not match the patient\'s recorded {what}. '
                f"Please confirm the diagnosis and the patient's recorded {what}.")
    d.query = {"diagnosis_id": d.id, "gap_type": flag_name, "question": question, "options": [],
               "compliance": "non-leading query; no code assigned until the conflict is resolved"}


def apply(diagnoses: List[CodedDiagnosis], age_years: Optional[float], sex: Optional[str],
          sex_evidence: Optional[str] = None, document_text: str = "") -> None:
    """Age/sex edits and weak alternatives, in place. Never promotes another condition on a conflict."""
    min_alt = settings.ICD_MIN_ALTERNATIVE_SCORE
    known_sex = _sex(sex)
    for d in diagnoses:
        if not d.codes and not d.additional_codes:
            continue
        text = d.concept_text or d.documented_text
        dropped = []
        # Over-specified AGE conflicts (undocumented newborn / pregnancy qualifier) are not the documented
        # condition: dropped wherever they rank.
        kept = []
        for c in d.codes:
            bad = conflict(c.code, c.title, age_years, sex, text)
            q = _overspecified(bad, c.title, document_text) if bad else None
            (dropped.append((c.code, f"{bad['message']}; '{q}' qualifier not documented")) if q else kept.append(c))
        d.codes = kept
        if d.codes:
            bad = conflict(d.codes[0].code, d.codes[0].title, age_years, sex, text)
            if bad:                                    # the documented diagnosis itself conflicts: abstain
                _record_dropped(d, dropped)
                _abstain(d, bad, sex_evidence)
                continue
            top = d.codes[0]
            rest = []
            for c in d.codes[1:]:
                bad = conflict(c.code, c.title, age_years, sex, text)
                (dropped.append((c.code, bad["message"])) if bad else rest.append(c))
            d.codes = [top] + [c for c in rest if c.confidence >= min_alt]
            if known_sex is None and sex_of_code(top.code):
                flag = f"{SEX_NOT_RECORDED}: {top.code} is {'female' if sex_of_code(top.code) == 'F' else 'male'}-only"
                if not any(f.startswith(SEX_NOT_RECORDED) for f in d.rule_flags):
                    d.rule_flags.append(flag)
        for i, c in enumerate(d.codes, 1):
            c.rank = i
        add_kept = []
        for c in d.additional_codes:
            bad = conflict(c.code, c.title, age_years, sex, text)
            (dropped.append((c.code, bad["message"])) if bad else add_kept.append(c))
        d.additional_codes = add_kept
        _record_dropped(d, dropped)


def _record_dropped(d: CodedDiagnosis, dropped) -> None:
    if dropped:
        flag = f"{EXCLUDED}: " + "; ".join(f"{code} ({why})" for code, why in dropped)
        if flag not in d.rule_flags:
            d.rule_flags.append(flag)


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


# A title clause "without X" / "not X" (up to the next "with", comma, semicolon or bracket) does not add X:
# "Hepatic failure, unspecified without coma" adds no coma.
_TITLE_NEGATED_CLAUSE = re.compile(r"\b(?:without|not)\b.*?(?=\bwith\b|[,;()\[\]]|$)", re.IGNORECASE)


def _asserted_title(title: str) -> str:
    return _TITLE_NEGATED_CLAUSE.sub(" ", (title or "").lower())


def unsupported_qualifier(title: str, document_text: str, selected: bool = False) -> Optional[str]:
    """The first qualifier the code title adds that the note never mentions, or None.
    selected=True considers only qualifiers marked selected_too (coma, RB-23)."""
    t = _asserted_title(title)
    for q in _load_qualifiers():
        if selected and not q.get("selected_too"):
            continue
        tq = t
        for x in q.get("title_exclude_terms", []):          # "coma scale" is a scale, not coma
            tq = re.sub(rf"(?<![a-z0-9]){re.escape(x)}(?![a-z0-9])", " ", tq)
        if not has_any_term(tq, q["title_terms"]):
            continue
        if has_any_term(document_text or "", q["note_terms"]) or any(p.search(document_text or "") for p in q["_patterns"]):
            continue
        return q["id"]
    return None


def drop_overspecified_selected(diagnoses: List[CodedDiagnosis], document_text: str) -> None:
    """RB-23: while the SELECTED code's title adds a selected_too qualifier (coma) the note never documents,
    drop it so the next candidate is selected. Runs before apply() (which drops weak alternatives), so the
    documented condition's own code (E16.2 under E15) is still there to stand."""
    for d in diagnoses:
        dropped = []
        while d.codes:
            q = unsupported_qualifier(d.codes[0].title, document_text, selected=True)
            if not q:
                break
            dropped.append(f"{d.codes[0].code} ({q})")
            d.codes = d.codes[1:]
        if dropped:
            for i, c in enumerate(d.codes, 1):
                c.rank = i
            if not d.codes:
                d.status = CodingStatus.NEEDS_REVIEW
            flag = "ADVISORY_QUALIFIER_NOT_DOCUMENTED: " + "; ".join(dropped)
            if flag not in d.rule_flags:
                d.rule_flags.append(flag)


def apply_qualifiers(diagnoses: List[CodedDiagnosis], document_text: str) -> None:
    """Drop ALTERNATIVES whose title adds a qualifier (stoma, neonatal, postprocedural, pregnancy ...)
    that the note never mentions (data/coding/alternative_qualifiers.json). The selected code is
    touched only by a selected_too qualifier (coma, RB-23): it is an over-specification of the documented
    condition, so it is dropped and the next candidate stands (none left: no code, never a guess).
    Dropped codes are not refilled."""
    for d in diagnoses:
        if not d.codes:
            continue
        kept, dropped = [], []
        for i, c in enumerate(d.codes):
            q = unsupported_qualifier(c.title, document_text, selected=(i == 0))
            (dropped.append(f"{c.code} ({q})") if q else kept.append(c))
        if dropped:
            for i, c in enumerate(kept, 1):
                c.rank = i
            d.codes = kept
            if not kept:
                d.status = CodingStatus.NEEDS_REVIEW
            flag = "ADVISORY_QUALIFIER_NOT_DOCUMENTED: " + "; ".join(dropped)
            if flag not in d.rule_flags:
                d.rule_flags.append(flag)


# A diagnosis carrying one of these flags is never auto-confirmed: a human must look (RB-4, RB-10, RB-15, RB-17).
# Prefix match: RB-17 flags carry the evidence after a colon.
NEVER_CONFIRM_FLAGS = ("from_line_with_injected_text", "unheaded_line_not_in_dictionary", "non_billable_code",
                       SEX_CONFLICT, AGE_CONFLICT, SEX_NOT_RECORDED)


def finalize_statuses(diagnoses: List[CodedDiagnosis]) -> None:
    """Only the selected code can be confirmed; alternatives are suggestions (drug-inferred stay so).
    Nothing flagged NEVER_CONFIRM_FLAGS is confirmed."""
    for d in diagnoses:
        if any(f.startswith(NEVER_CONFIRM_FLAGS) for f in d.rule_flags):
            for c in d.codes + d.additional_codes:
                if c.status == CodingStatus.CONFIRMED:
                    c.status = CodingStatus.NEEDS_REVIEW
            if d.status == CodingStatus.CONFIRMED:
                d.status = CodingStatus.NEEDS_REVIEW
        for c in d.codes[1:]:
            if c.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED:
                c.status = CodingStatus.SUGGESTED
