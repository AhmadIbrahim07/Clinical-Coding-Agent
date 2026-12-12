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
from typing import Any, Dict, Iterable, List, Optional, Tuple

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


_detector = None


def _asserted_present(text: str, start: int, end: int) -> bool:
    """Existing assertion detection (src/nlp/assertion.py): negated, historical, family, possible and
    hypothetical mentions do not document a qualifier (fixes-6)."""
    global _detector
    if _detector is None:
        from src.nlp.assertion import AssertionDetector
        _detector = AssertionDetector()
    from src.schemas.canonical import AssertionType
    return _detector.detect_assertion(text, start, end) == AssertionType.PRESENT


def _hits(text: str, q: Dict[str, Any], ranges) -> bool:
    """A note term / pattern of qualifier q occurs in one of the (start, end) ranges of text, asserted present
    when the qualifier asks for it (evidence_assertion: present)."""
    want_present = q.get("evidence_assertion") == "present"
    for s, e in ranges:
        for t in q["note_terms"]:
            from src.nlp.text_utils import _term_regex
            for m in _term_regex(t).finditer(text, s, e):
                if not want_present or _asserted_present(text, m.start(), m.end()):
                    return True
        for p in q["_patterns"]:
            for m in p.finditer(text, s, e):
                if not want_present or _asserted_present(text, m.start(), m.end()):
                    return True
    return False


def unsupported_qualifier(title: str, document_text: str, selected: bool = False,
                          line_scope: Optional[List[Tuple[int, int]]] = None) -> Optional[str]:
    """The first qualifier the code title adds that the note never documents, or None.
    selected=True considers only qualifiers marked selected_too (coma, RB-23; pain / ulcer / inflammation,
    RB-25). A qualifier with "scope": "line" is looked for only in line_scope, the diagnosis's own evidence
    ranges (see evidence_scope); without one (no evidence span) the whole note is used."""
    t = _asserted_title(title)
    text = document_text or ""
    for q in _load_qualifiers():
        if selected and not q.get("selected_too"):
            continue
        tq = t
        for x in q.get("title_exclude_terms", []):          # "coma scale" is a scale, not coma
            tq = re.sub(rf"(?<![a-z0-9]){re.escape(x)}(?![a-z0-9])", " ", tq)
        if not has_any_term(tq, q["title_terms"]):
            continue
        ranges = line_scope if (q.get("scope") == "line" and line_scope is not None) else [(0, len(text))]
        if _hits(text, q, ranges):
            continue
        return q["id"]
    return None


# ---------------------------------------------------------------- RB-25 evidence scope and laterality
_LATERALITY: Optional[Dict[str, List[str]]] = None


def _side_terms() -> Dict[str, List[str]]:
    global _LATERALITY
    if _LATERALITY is None:
        p = Path(settings.DATA_DIR) / "coding" / "alternative_qualifiers.json"
        _LATERALITY = (json.loads(p.read_text(encoding="utf-8")).get("laterality") or {}).get("sides", {}) \
            if p.exists() else {}
    return _LATERALITY


def _side_cell_regex() -> re.Pattern:
    words = sorted({re.escape(w) for ws in _side_terms().values() for w in ws}, key=len, reverse=True)
    return re.compile(rf"(?i)^\s*(?:(?:side|laterality|site)\s*[:=\-]?\s*)?(?:{'|'.join(words) or 'x^'})"
                      rf"(?:\s+sides?)?\s*\.?\s*$")


def is_side_cell(text: str) -> bool:
    """A table cell / list part that holds only a side ("Left", "Side: Right", "Laterality: bilateral")."""
    return bool(_side_cell_regex().match(text or ""))


def starts_with_side(text: str) -> bool:
    words = sorted({w for ws in _side_terms().values() for w in ws}, key=len, reverse=True)
    return bool(words) and re.match(rf"(?i)^\s*(?:{'|'.join(re.escape(w) for w in words)})(?![A-Za-z0-9])", text or "") is not None


def _owning_heading(text: str, line_start: int) -> Optional[Tuple[int, int]]:
    """The sub-heading line ("Right knee:") whose block holds the line starting at line_start: walk up
    through non-blank lines; the first one ending with ':' owns the block unless it is a section heading
    ("Diagnosis:", "Complaints:"). A blank line or a section heading ends the search."""
    from src.nlp.preprocessor import SECTION_PATTERNS
    pos = line_start
    while pos > 0:
        prev_end = pos - 1
        prev_start = text.rfind("\n", 0, prev_end) + 1
        line = text[prev_start:prev_end].strip()
        if not line:
            return None
        if any(p.search(line) for _, p in SECTION_PATTERNS):
            return None
        if line.endswith(":"):
            return prev_start, prev_end
        pos = prev_start
    return None


def evidence_scope(text: str, span: Tuple[int, int], other_spans=()) -> List[Tuple[int, int, str]]:
    """Where a side or symptom of the diagnosis at span may be documented (user decision 2026-12-11):
    - "line": the diagnosis's own line without other diagnoses' text on it; in a table row, its own cell;
    - "heading": a sub-heading line that directly owns the diagnosis line ("Right knee:" then the diagnosis);
    - "side_cell": a side / laterality cell of the same table row ("| Side: Left |", "| Right |").
    Nothing else in the note counts."""
    ls = text.rfind("\n", 0, span[0]) + 1
    le = text.find("\n", span[1])
    le = len(text) if le < 0 else le
    line = text[ls:le]
    others = sorted((a, b) for a, b in other_spans if a < le and ls < b and (a, b) != tuple(span))
    out: List[Tuple[int, int, str]] = []

    def minus_others(a: int, b: int):
        cur = a
        for oa, ob in others:
            if ob <= cur or oa >= b:
                continue
            if oa > cur:
                out.append((cur, oa, "line"))
            cur = max(cur, ob)
        if cur < b:
            out.append((cur, b, "line"))

    if line.lstrip().startswith("|") and line.count("|") >= 2:
        side_cell = _side_cell_regex()
        bars = [ls + i for i, ch in enumerate(line) if ch == "|"] + [le]
        for a, b in zip(bars, bars[1:]):
            cs, ce = a + 1, b
            if cs <= span[0] < ce or (cs < span[1] <= ce):
                minus_others(cs, ce)
            elif side_cell.match(text[cs:ce]):
                out.append((cs, ce, "side_cell"))
    else:
        minus_others(ls, le)
    h = _owning_heading(text, ls)
    if h:
        out.append((h[0], h[1], "heading"))
    order = {"line": 0, "heading": 1, "side_cell": 2}
    return sorted(out, key=lambda r: order[r[2]])


def side_documented(text: str, span: Tuple[int, int], other_spans, side: str) -> Optional[str]:
    """The evidence source ("line", "heading", "side_cell") documenting `side` for the diagnosis, or None."""
    terms = _side_terms().get(side, [])
    for s, e, source in evidence_scope(text, span, other_spans):
        if has_any_term(text[s:e], terms):
            return source
    return None


def _code_rows(catalog, code: str):
    conn = getattr(catalog, "_conn", None)
    if conn is None:
        return None
    r = conn().execute("SELECT laterality, parent, billable FROM codes WHERE code = ?", (code.upper(),)).fetchone()
    return r


_sides_by_parent: Dict[str, Dict[str, set]] = {}


def _parent_sides(catalog) -> Dict[str, set]:
    """parent -> lateralities of its billable codes, one read per edition (codes.parent has no index: a
    per-code query is a full scan, ~100 ms)."""
    key = str(getattr(catalog, "db_path", id(catalog)))
    m = _sides_by_parent.get(key)
    if m is None:
        m = {}
        for parent, lat in catalog._conn().execute("SELECT parent, laterality FROM codes WHERE billable = 1"):
            if parent:
                m.setdefault(parent, set()).add(lat)
        with _lock:
            _sides_by_parent[key] = m
    return m


def lateral_axis_side(code: str, catalog) -> Optional[str]:
    """The side ("left", "right", "bilateral") a code adds, only where side is a coding axis: the parent has a
    billable code of another side or of unspecified side. "Right heart failure" (I50.81x, every sibling
    'right') and left bundle-branch block (I44.7) name anatomy, not a side, so they return None."""
    if catalog is None or getattr(catalog, "_conn", None) is None:
        return None
    r = _code_rows(catalog, code)
    if r is None or r[0] not in ("left", "right", "bilateral") or not r[1]:
        return None
    others = _parent_sides(catalog).get(r[1], set())
    return r[0] if others & ({"left", "right", "bilateral", "unspecified"} - {r[0]}) else None


def _same_category(code: str, other: str, catalog) -> bool:
    a, b = _code_rows(catalog, code), _code_rows(catalog, other)
    return bool(a and b and a[1] and a[1] == b[1] and b[2])


def _unspecified_sibling(code: str, other: str, catalog) -> bool:
    """`other` is the billable, unspecified-side code of `code`'s category (H91.12 -> H91.10, M75.02 -> M75.00)."""
    a, b = _code_rows(catalog, code), _code_rows(catalog, other)
    return bool(a and b and a[1] and a[1] == b[1] and b[2] and b[0] in ("unspecified", None))


def drop_overspecified_selected(diagnoses: List[CodedDiagnosis], document_text: str, catalog=None) -> None:
    """While the SELECTED code adds something the diagnosis does not document, drop it so the next candidate
    is selected:
    - a selected_too qualifier (coma, RB-23, asserted anywhere in the note; pain / ulcer / inflammation,
      RB-25, asserted in the diagnosis's evidence scope);
    - a side (RB-25), where side is a coding axis, not documented in the diagnosis's evidence scope. The
      category's unspecified-side code, when it is a candidate, takes its place (H91.12 -> H91.10).
    A code promoted this way was an alternative a moment ago, so every qualifier applies to it.
    Runs before apply() (which drops weak alternatives), so the documented condition's own code is still
    there to stand. Nothing left: no code, NEEDS_REVIEW (never a guess)."""
    if catalog is None:
        from src.terminology.loader import get_icd_catalog
        catalog = getattr(get_icd_catalog(), "current", None)
    text = document_text or ""
    spans = [(d.evidence[0].start, d.evidence[0].end) if d.evidence else None for d in diagnoses]
    for i, d in enumerate(diagnoses):
        span = spans[i]
        others = [s for j, s in enumerate(spans) if s and j != i]
        scope = [(s, e) for s, e, _ in evidence_scope(text, span, others)] if span else None
        dropped, promoted = [], False
        while d.codes:
            c = d.codes[0]
            why = unsupported_qualifier(c.title, text, selected=not promoted, line_scope=scope)
            side = lateral_axis_side(c.code, catalog) if not why else None
            if side and span:
                source = side_documented(text, span, others, side)
                if source is None:
                    why = "laterality"
                elif source != "line":
                    flag = f"ADVISORY_LATERALITY_FROM_{source.upper()}: {c.code}"
                    if flag not in d.rule_flags:
                        d.rule_flags.append(flag)
            if not why:
                break
            dropped.append(f"{c.code} ({why})")
            rest = d.codes[1:]
            if why == "laterality":
                # the same category's code for the documented side, else its unspecified-side code
                sib = next((x for x in rest if _same_category(c.code, x.code, catalog)
                            and (s2 := lateral_axis_side(x.code, catalog))
                            and side_documented(text, span, others, s2)), None) \
                    or next((x for x in rest if _unspecified_sibling(c.code, x.code, catalog)), None)
                if sib is not None:
                    rest = [sib] + [x for x in rest if x is not sib]
            d.codes, promoted = rest, True
        if dropped:
            for k, c in enumerate(d.codes, 1):
                c.rank = k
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
    text = document_text or ""
    spans = [(d.evidence[0].start, d.evidence[0].end) if d.evidence else None for d in diagnoses]
    for n, d in enumerate(diagnoses):
        if not d.codes:
            continue
        span = spans[n]
        scope = [(s, e) for s, e, _ in evidence_scope(text, span, [x for j, x in enumerate(spans) if x and j != n])]             if span else None
        kept, dropped = [], []
        for i, c in enumerate(d.codes):
            q = unsupported_qualifier(c.title, text, selected=(i == 0), line_scope=scope)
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
