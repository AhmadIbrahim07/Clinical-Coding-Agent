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
from bisect import bisect_left
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

from src.config import settings
from src.nlp.text_utils import has_any_term
from src.schemas.canonical import CodeCandidate, CodedDiagnosis, CodingStatus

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


_PARENTHESIZED = re.compile(r"\([^)]*\)")


def unsupported_qualifier(title: str, document_text: str, selected: bool = False,
                          line_scope: Optional[List[Tuple[int, int]]] = None,
                          code: Optional[str] = None) -> Optional[str]:
    """The first qualifier the code title adds that the note never documents, or None.
    selected=True considers only qualifiers marked selected_too (coma, RB-23; pain / ulcer / inflammation,
    RB-25; otitis media type, RB-32). A qualifier with "scope": "line" is looked for only in line_scope, the
    diagnosis's own evidence ranges (see evidence_scope); without one (no evidence span) the whole note is
    used. A qualifier with "code_prefixes" applies only to a code starting with one of them (never when the
    code is not given); "title_ignore_parenthesized" drops bracketed nonessential modifiers from the title
    first ("allergic otitis media (mucoid) (sanguinous) (serous)" adds only "allergic")."""
    t = _asserted_title(title)
    text = document_text or ""
    cu = (code or "").upper()
    for q in _load_qualifiers():
        if selected and not q.get("selected_too"):
            continue
        prefixes = q.get("code_prefixes")
        if prefixes and not (cu and cu.startswith(tuple(p.upper() for p in prefixes))):
            continue
        tq = _PARENTHESIZED.sub(" ", t) if q.get("title_ignore_parenthesized") else t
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
    # RB-55: every line passed on one walk has the same owner (its walk would stop at the same line), so the
    # answer is memoised for all of them. Without it, a block of n unbroken lines cost O(n^2) regex checks.
    memo = _owner_memo(text)
    if line_start in memo:
        return memo[line_start]
    seen = [line_start]
    pos, owner = line_start, None
    while pos > 0:
        if pos in memo:
            owner = memo[pos]
            break
        prev_end = pos - 1
        prev_start = text.rfind("\n", 0, prev_end) + 1
        line = text[prev_start:prev_end].strip()
        if not line:
            break
        if any(p.search(line) for _, p in SECTION_PATTERNS):
            break
        if line.endswith(":"):
            owner = (prev_start, prev_end)
            break
        pos = prev_start
        seen.append(pos)
    for p_ in seen:
        memo[p_] = owner
    return owner


_OWNER = threading.local()


def _owner_memo(text: str) -> Dict[int, Optional[Tuple[int, int]]]:
    """Per-thread memo of _owning_heading for the document being coded (one text at a time)."""
    if getattr(_OWNER, "text", None) is not text and getattr(_OWNER, "text", None) != text:
        _OWNER.text, _OWNER.memo = text, {}
    return _OWNER.memo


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


def line_neighbours(text: str, spans: List[Optional[Tuple[int, int]]]) -> List[List[Tuple[int, int]]]:
    """For each diagnosis i, the other diagnoses' spans (j != i, in list order) that overlap span i's line: the
    only ones evidence_scope(text, span_i, ...) keeps (a < line end and line start < b), so passing these
    instead of every other span gives the same scope (RB-55: building the full list per diagnosis was O(n^2)).
    A diagnosis without a span keeps the full list, as before."""
    present = [(s[0], j) for j, s in enumerate(spans) if s]
    present.sort()
    starts = [a for a, _ in present]
    width = max([0] + [s[1] - s[0] for s in spans if s])
    out: List[List[Tuple[int, int]]] = []
    for i, span in enumerate(spans):
        if not span:
            out.append([s for j, s in enumerate(spans) if s and j != i])
            continue
        ls = text.rfind("\n", 0, span[0]) + 1
        le = text.find("\n", span[1])
        le = len(text) if le < 0 else le
        window = present[bisect_left(starts, ls - width):bisect_left(starts, le)]
        out.append([spans[j] for j in sorted(j for _, j in window if j != i and spans[j][1] > ls)])
    return out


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


# ---------------------------------------------------------------- fixes-7: replacement from the catalog
SYMPTOM_QUALIFIERS = ("pain", "ulcer", "inflammation")
_SIDE_TOKENS = {"left", "right", "bilateral", "unspecified"}
_children_by_edition: Dict[str, Dict[str, List[Tuple[str, str, Optional[str], bool]]]] = {}
_symptom_free_map: Optional[Dict[str, str]] = None


def _has_catalog(catalog) -> bool:
    return catalog is not None and getattr(catalog, "_conn", None) is not None


def _children(catalog) -> Dict[str, List[Tuple[str, str, Optional[str], bool]]]:
    """parent -> [(code, title, laterality, billable)], one read per edition (codes.parent has no index)."""
    key = str(getattr(catalog, "db_path", id(catalog)))
    m = _children_by_edition.get(key)
    if m is None:
        m = {}
        for code, title, lat, billable, parent in catalog._conn().execute(
                "SELECT code, title, laterality, billable, parent FROM codes"):
            if parent:
                m.setdefault(parent, []).append((code, title, lat, bool(billable)))
        with _lock:
            _children_by_edition[key] = m
    return m


def _symptom_free() -> Dict[str, str]:
    global _symptom_free_map
    if _symptom_free_map is None:
        p = Path(settings.DATA_DIR) / "coding" / "alternative_qualifiers.json"
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        _symptom_free_map = dict((data.get("symptom_free") or {}).get("map") or {})
    return _symptom_free_map


def _axis_free_tokens(title: str) -> set:
    """Title words without the side words, singular: 'Acute serous otitis media, left ear' and '..., unspecified
    ear' give the same set; '..., recurrent, unspecified ear' does not."""
    out = set()
    for w in re.findall(r"[a-z0-9]+", (title or "").lower()):
        if w in _SIDE_TOKENS:
            continue
        if w.endswith("ies") and len(w) > 4:
            w = w[:-3] + "y"
        elif w.endswith("s") and len(w) > 3 and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return out


def _is_unspecified_side(lat: Optional[str], title: str) -> bool:
    return lat == "unspecified" or (lat is None and has_any_term((title or "").lower(), ["unspecified"]))


def _side_choice(kids, like_title: str, text: str, span, others) -> Optional[str]:
    """Among billable kids: the documented-side code, else the unspecified-side code; ties go to the title
    closest to like_title once side words are ignored (H65.02 -> H65.00, not H65.07 'recurrent')."""
    kids = [k for k in kids if k[3]]
    want = _axis_free_tokens(like_title)

    def best(pool):
        return min(pool, key=lambda k: (len(_axis_free_tokens(k[1]) ^ want), k[0]))[0] if pool else None
    if span:
        for side in ("left", "right", "bilateral"):
            pool = [k for k in kids if k[2] == side]
            if pool and side_documented(text, span, others, side):
                return best(pool)
    return best([k for k in kids if _is_unspecified_side(k[2], k[1])])


def _title_of(catalog, code: str) -> str:
    r = catalog._conn().execute("SELECT title FROM codes WHERE code = ?", (code.upper(),)).fetchone()
    return r[0] if r else ""


def catalog_replacement(code: str, why: str, document_text: str, span, others, catalog) -> Optional[str]:
    """The billable code that takes the place of `code` after the laterality or a symptom rule dropped it,
    looked up in the edition's catalog even when retrieval never returned it (fixes-7):
    - laterality: the same parent's code for the documented side, else its unspecified-side code;
    - pain / ulcer / inflammation: only when none of the title's symptoms is documented for the diagnosis,
      the code without the symptom (symptom_free map in alternative_qualifiers.json, FY2027 tabular), with
      the documented side, else the unspecified side.
    None when there is no such billable code (H50.011: no unspecified sibling) or no catalog."""
    if not _has_catalog(catalog):
        return None
    row = _code_rows(catalog, code)
    if row is None:
        return None
    text = document_text or ""
    title = _title_of(catalog, code)
    kids = _children(catalog)
    if why == "laterality":
        return _side_choice([k for k in kids.get(row[1], []) if k[0] != code.upper()], title, text, span, others) \
            if row[1] else None
    if why not in SYMPTOM_QUALIFIERS:
        return None
    ranges = [(s, e) for s, e, _ in evidence_scope(text, span, others)] if span else [(0, len(text))]
    t = _asserted_title(title)
    for q in _load_qualifiers():
        if q["id"] in SYMPTOM_QUALIFIERS and has_any_term(t, [q["id"]]) and _hits(text, q, ranges):
            return None                                   # partial: a symptom of the title is documented
    target, node, m = None, code.upper(), _symptom_free()
    while node and target is None:
        target = m.get(node)
        r = _code_rows(catalog, node)
        node = r[1] if r else None
    if not target:
        return None
    tr = _code_rows(catalog, target)
    if tr is None:
        return None
    if tr[2]:
        return target
    return _side_choice(kids.get(target, []), title, text, span, others)


def side_only_child(code: str, document_text: str, span, others, catalog) -> Optional[str]:
    """A NON-billable code whose billable children differ only by side (H66.9 -> H66.90-.93) resolves to the
    documented-side child, else the unspecified-side child (user decision 2026-12-12). None otherwise."""
    if not _has_catalog(catalog):
        return None
    kids = _children(catalog).get(code.upper(), [])
    if not kids or not all(k[3] for k in kids):
        return None
    if not all(k[2] in ("left", "right", "bilateral") or _is_unspecified_side(k[2], k[1]) for k in kids):
        return None
    # side must actually be the axis: G44.201 / G44.209 ("Tension-type headache, unspecified, (not) intractable")
    # carry "unspecified" in every title but no child has a side (fixes-8)
    if not any(k[2] in ("left", "right", "bilateral") for k in kids):
        return None
    # titles differ only by side: beyond the words every child shares, at most one site word ("ear" is
    # absent from "Otitis media, unspecified, bilateral"); "recurrent" or "foot" / "toe" children differ more
    sets = [_axis_free_tokens(k[1]) for k in kids]
    core = set.intersection(*sets)
    if len(set().union(*sets) - core) > 1:
        return None
    return _side_choice(kids, kids[0][1], document_text or "", span, others)


# ---------------------------------------------------------------- fixes-8: RB-41, every selected non-billable code
NONBILLABLE_RESOLVED = "ADVISORY_NONBILLABLE_RESOLVED"
NONBILLABLE_NEEDS_SPECIFICITY = "nonbillable_needs_specificity"
# words that name no axis value: never evidence that a more specific child is documented
_AXIS_STOPWORDS = {"of", "and", "or", "the", "with", "without", "in", "to", "due", "by", "for", "on", "at", "as",
                   "other", "specified", "unspecified", "nos", "not", "otherwise", "site", "sites", "type", "part"}
_NOS_PHRASE = re.compile(r"\bnot otherwise specified\b", re.IGNORECASE)


class Resolution(NamedTuple):
    code: Optional[str]          # the billable descendant, or None (rule 3)
    rule: Optional[str]          # "rule 1" | "rule 2" | "rule 3"
    path: List[str]              # the codes walked, selected code first
    billable_kids: List[str]     # rule 3: every billable descendant of the selected code


def _word_counts(title: str) -> Counter:
    return Counter(re.findall(r"[a-z0-9]+", (title or "").lower()))


def _is_unspecified_form(child: Tuple[str, str, Optional[str], bool], parent: str, parent_title: str) -> bool:
    """User definition (2026-12-12): the child's title words beyond the parent's (multiset difference) say
    'unspecified' / 'NOS' / 'not otherwise specified', or the child is exactly <3-character category>.9.
    A bare final 9 is not enough (C83.09 'extranodal sites', G44.209 'not intractable')."""
    code, title = child[0].upper(), child[1]
    if len(parent) == 3 and code == parent.upper() + ".9":
        return True
    extra = _word_counts(title) - _word_counts(parent_title)
    if extra.get("unspecified") or extra.get("nos"):
        return True
    return len(_NOS_PHRASE.findall(title or "")) > len(_NOS_PHRASE.findall(parent_title or ""))


def _scope_text(text: str, span, others) -> str:
    return " ".join(text[s:e] for s, e, _ in evidence_scope(text, span, others)) if span else ""


def _other_child_documented(chosen, kids, text: str, span, others, scope_tokens: set) -> bool:
    """A sibling of the chosen unspecified child is documented in the diagnosis's own scope: one of its
    distinguishing title words (beyond the chosen child's words, axis stopwords removed, 3+ letters) is there,
    or its side is. Not assertion-filtered: "no severe features" still names a severity (conservative: rule 3)."""
    base = _axis_free_tokens(chosen[1])
    for k in kids:
        if k[0] == chosen[0]:
            continue
        words = {w for w in _axis_free_tokens(k[1]) - base if len(w) >= 3 and w not in _AXIS_STOPWORDS}
        if words & scope_tokens:
            return True
        if k[2] in ("left", "right", "bilateral") and span and side_documented(text, span, others, k[2]):
            return True
    return False


def _billable_descendants(catalog, code: str) -> List[str]:
    kids, out, stack = _children(catalog), [], [code.upper()]
    while stack:
        for k in kids.get(stack.pop(), []):
            (out.append(k[0]) if k[3] else None)
            stack.append(k[0])
    return sorted(out)


def resolve_nonbillable(code: str, document_text: str, span, others, catalog) -> Resolution:
    """RB-41 (fixes-8): resolve a non-billable code level by level (user decisions 2026-12-12):
    1. every child billable and differing only by side -> the documented-side child, else the unspecified-side
       child (side_only_child);
    2. only one child, or exactly one child of the unspecified form (_is_unspecified_form) and no other child
       documented in the diagnosis's own scope (line, owning heading, side cell) -> that child; a non-billable
       child is resolved again with the same rules (O14 -> O14.9 -> O14.90);
    3. otherwise None, with every billable descendant listed.
    The result is always a billable descendant in the loaded edition (a deterministic catalog lookup)."""
    path = [code.upper()]
    if not _has_catalog(catalog):
        return Resolution(None, None, path, [])
    text = document_text or ""
    kids_map = _children(catalog)
    scope_tokens = _axis_free_tokens(_scope_text(text, span, others))
    node, rule = code.upper(), None
    while True:
        row = _code_rows(catalog, node)
        if row is None:
            break
        if row[2]:
            return Resolution(node, rule or "rule 2", path, [])
        kids = kids_map.get(node, [])
        if not kids:
            break
        child = side_only_child(node, text, span, others, catalog)
        if child:
            return Resolution(child, "rule 1", path + [child], [])
        if len(kids) == 1:
            nxt = kids[0][0]
        else:
            ptitle = _title_of(catalog, node)
            uns = [k for k in kids if _is_unspecified_form(k, node, ptitle)]
            if len(uns) != 1 or _other_child_documented(uns[0], kids, text, span, others, scope_tokens):
                break
            nxt = uns[0][0]
        path.append(nxt)
        node, rule = nxt, "rule 2"
    return Resolution(None, "rule 3", [code.upper()], _billable_descendants(catalog, code))


def _billable(catalog, c: CodeCandidate) -> bool:
    """From the catalog when there is one; else the candidate's own flag (unknown counts as billable)."""
    if _has_catalog(catalog):
        r = _code_rows(catalog, c.code)
        if r is not None:
            return bool(r[2])
    return c.billable is not False


def _from_catalog(catalog, code: str, like: CodeCandidate, why: str, rationale: Optional[str] = None) -> CodeCandidate:
    """A catalog code put in place of `like`: it inherits like's confidence and features (user decision
    2026-12-12), marked match_type catalog_sibling."""
    return CodeCandidate(
        code=code, title=_title_of(catalog, code), billable=True, code_system=like.code_system,
        code_system_version=like.code_system_version, confidence=like.confidence,
        confidence_features=dict(like.confidence_features), evidence_spans=list(like.evidence_spans),
        rationale=rationale or f"{code} from the catalog in place of {like.code} ({why} not documented)",
        match_type="catalog_sibling")


def drop_overspecified_selected(diagnoses: List[CodedDiagnosis], document_text: str, catalog=None) -> None:
    """While the SELECTED code adds something the diagnosis does not document, drop it so the next candidate
    is selected:
    - a selected_too qualifier (coma, RB-23, asserted anywhere in the note; pain / ulcer / inflammation,
      RB-25, and otitis media type, RB-32, asserted in the diagnosis's evidence scope);
    - a side (RB-25), where side is a coding axis, not documented in the diagnosis's evidence scope.
    After a laterality or symptom drop, the billable unspecified sibling from the catalog takes the place
    (H91.12 -> H91.10, I83.812 -> I83.90), reused when it is a candidate, else injected (fixes-7). A promoted
    replacement is never non-billable: one whose billable children differ only by side resolves to the
    documented-side, else the unspecified-side child (H66.9 -> H66.90); any other is skipped.
    A code promoted this way was an alternative a moment ago, so every qualifier applies to it.
    Runs before apply() (which drops weak alternatives), so the documented condition's own code is still
    there to stand. Nothing left: no code, NEEDS_REVIEW (never a guess)."""
    if catalog is None:
        from src.terminology.loader import get_icd_catalog
        catalog = getattr(get_icd_catalog(), "current", None)
    text = document_text or ""
    spans = [(d.evidence[0].start, d.evidence[0].end) if d.evidence else None for d in diagnoses]
    neighbours = line_neighbours(text, spans)
    for i, d in enumerate(diagnoses):
        span = spans[i]
        others = neighbours[i]
        scope = [(s, e) for s, e, _ in evidence_scope(text, span, others)] if span else None
        dropped, promoted, seen = [], False, set()
        while d.codes:
            c = d.codes[0]
            seen.add(c.code.upper())
            if promoted and not _billable(catalog, c):
                res = resolve_nonbillable(c.code, text, span, others, catalog)     # RB-41 rules 1-2 (fixes-8)
                child = res.code
                if child and child.upper() not in seen:
                    existing = next((x for x in d.codes[1:] if x.code.upper() == child.upper()), None)
                    new = existing or _from_catalog(catalog, child, c, "non-billable; side")
                    if existing is None:
                        _add_flag(d, f"ADVISORY_REPLACED_FROM_CATALOG: {c.code} -> {child}")
                    _add_flag(d, f"{NONBILLABLE_RESOLVED}: {' -> '.join(res.path)} ({res.rule})")
                    d.codes = [new] + [x for x in d.codes[1:] if x is not new]
                else:
                    dropped.append(f"{c.code} (non-billable)")
                    d.codes = d.codes[1:]
                continue
            why = unsupported_qualifier(c.title, text, selected=not promoted, line_scope=scope, code=c.code)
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
            if why == "laterality" or why in SYMPTOM_QUALIFIERS:
                # the billable unspecified sibling (documented side / without the symptom) from the catalog
                rep = catalog_replacement(c.code, why, text, span, others, catalog)
                if rep and rep.upper() not in seen:
                    sib = next((x for x in rest if x.code.upper() == rep.upper()), None)
                    if sib is None:
                        sib = _from_catalog(catalog, rep, c, why)
                        _add_flag(d, f"ADVISORY_REPLACED_FROM_CATALOG: {c.code} -> {rep}")
                    rest = [sib] + [x for x in rest if x is not sib]
            d.codes, promoted = rest, True
        if dropped:
            for k, c in enumerate(d.codes, 1):
                c.rank = k
            if not d.codes:
                d.status = CodingStatus.NEEDS_REVIEW
            _add_flag(d, "ADVISORY_QUALIFIER_NOT_DOCUMENTED: " + "; ".join(dropped))


def _add_flag(d: CodedDiagnosis, flag: str) -> None:
    if flag not in d.rule_flags:
        d.rule_flags.append(flag)


def resolve_nonbillable_selected(diagnoses: List[CodedDiagnosis], document_text: str, catalog=None) -> None:
    """RB-41 (fixes-8): a selected non-billable code is never the final code. Rules 1-2 (resolve_nonbillable)
    put the billable descendant in its place: reused when retrieval returned it, else injected with the
    selected code's confidence (as fixes-7, flag ADVISORY_REPLACED_FROM_CATALOG); either way flagged
    ADVISORY_NONBILLABLE_RESOLVED, which is never auto-confirmed (user decision 2026-12-12). Rule 3: the code
    is kept, flagged nonbillable_needs_specificity with its billable descendants, NEEDS_REVIEW; the rule
    engine raises the "which one" query (query_generator, non_billable gap). Drug-inferred suggestions are not
    in the final set (BR-015) and are left alone. Specificity is looked for only in the diagnosis's own scope
    (its evidence span's line, owning heading, side cell; its documented text when it has no span)."""
    if catalog is None:
        from src.terminology.loader import get_icd_catalog
        catalog = getattr(get_icd_catalog(), "current", None)
    if not _has_catalog(catalog):
        return
    text = document_text or ""
    spans = [(d.evidence[0].start, d.evidence[0].end) if d.evidence else None for d in diagnoses]
    neighbours = line_neighbours(text, spans)
    for i, d in enumerate(diagnoses):
        if not d.codes or d.status == CodingStatus.SUGGESTED_NOT_DOCUMENTED:
            continue
        top = d.codes[0]
        if _billable(catalog, top):
            continue
        span = spans[i]
        if span is not None and 0 <= span[0] < span[1] <= len(text):
            res = resolve_nonbillable(top.code, text, span, neighbours[i], catalog)
        else:
            own = d.documented_text or ""
            res = resolve_nonbillable(top.code, own, (0, len(own)), [], catalog)
        if res.code:
            existing = next((x for x in d.codes[1:] if x.code.upper() == res.code.upper()), None)
            new = existing or _from_catalog(
                catalog, res.code, top, "non-billable",
                rationale=f"{res.code} from the catalog in place of non-billable {top.code} "
                          f"({' -> '.join(res.path)}, RB-41 {res.rule})")
            if existing is None:
                _add_flag(d, f"ADVISORY_REPLACED_FROM_CATALOG: {top.code} -> {res.code}")
            _add_flag(d, f"{NONBILLABLE_RESOLVED}: {' -> '.join(res.path)} ({res.rule})")
            d.codes = [new] + [x for x in d.codes[1:] if x is not new]
            for k, c in enumerate(d.codes, 1):
                c.rank = k
        else:
            kids = res.billable_kids
            listed = ", ".join(kids[:12]) + (f" (+{len(kids) - 12} more)" if len(kids) > 12 else "")
            _add_flag(d, f"{NONBILLABLE_NEEDS_SPECIFICITY}: {top.code} -> {listed}")
            top.status = CodingStatus.NEEDS_REVIEW
            d.status = CodingStatus.NEEDS_REVIEW


def apply_qualifiers(diagnoses: List[CodedDiagnosis], document_text: str) -> None:
    """Drop ALTERNATIVES whose title adds a qualifier (stoma, neonatal, postprocedural, pregnancy ...)
    that the note never mentions (data/coding/alternative_qualifiers.json). The selected code is
    touched only by a selected_too qualifier (coma, RB-23): it is an over-specification of the documented
    condition, so it is dropped and the next candidate stands (none left: no code, never a guess).
    Dropped codes are not refilled."""
    text = document_text or ""
    spans = [(d.evidence[0].start, d.evidence[0].end) if d.evidence else None for d in diagnoses]
    neighbours = line_neighbours(text, spans)
    for n, d in enumerate(diagnoses):
        if not d.codes:
            continue
        span = spans[n]
        scope = [(s, e) for s, e, _ in evidence_scope(text, span, neighbours[n])]             if span else None
        kept, dropped = [], []
        for i, c in enumerate(d.codes):
            q = unsupported_qualifier(c.title, text, selected=(i == 0), line_scope=scope, code=c.code)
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


# A diagnosis carrying one of these flags is never auto-confirmed: a human must look (RB-4, RB-10, RB-15, RB-17,
# RB-41).
# Prefix match: RB-17 flags carry the evidence after a colon.
NEVER_CONFIRM_FLAGS = ("from_line_with_injected_text", "unheaded_line_not_in_dictionary", "non_billable_code",
                       SEX_CONFLICT, AGE_CONFLICT, SEX_NOT_RECORDED,
                       NONBILLABLE_RESOLVED, NONBILLABLE_NEEDS_SPECIFICITY,          # RB-41 (fixes-8)
                       "not_coded_time_budget_exceeded")                               # RB-56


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
