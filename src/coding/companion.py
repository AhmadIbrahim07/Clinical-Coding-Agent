"""
'Use additional code' / 'Code first' notes whose companion code is missing (user request 2026-11-26).

The tabular notes say another code belongs with the selected one (an organism, a CKD stage, an
underlying condition). How a missing companion is handled:
- the note (or its list header) is conditional ("if applicable", "any associated") and the
  companion is not documented -> ADVISORY_ flag (context only, no query, no review);
- the companion is DOCUMENTED (a code in the note's range is among the document's codes, or a
  search of a documented diagnosis finds one) but not coded / sequenced -> the flag stays and routes
  to review: the coded set is incomplete and a coder must add it;
- the companion is NOT documented                        -> QUERY_ flag (no review) + a non-leading
  clinician query asking for the missing information (AHIMA/ACDIS 2022: no codes in the query,
  multiple choice incl. "Other" and "Clinically undetermined").
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional

from src.schemas.canonical import CodedDiagnosis, CodingStatus

COMPANION_PREFIXES = ("USE_ADDITIONAL_CODE:", "CODE_FIRST_INSTRUCTION:")
SEARCH_MIN_SCORE = 0.80
_PAREN = re.compile(r"\s*\(([^()]*)\)")
_CODE_TOKEN = re.compile(r"\b[A-Z][0-9][0-9A-Z]")
_LEAD = re.compile(r"^\s*(?:use\s+additional\s+)?(?:codes?\s*(?:first|also)?)?\s*,?\s*", re.IGNORECASE)
TAIL = ["Other (please specify)", "Clinically undetermined"]


def purpose(note_text: str) -> str:
    """The clinical information a note asks for, without code ranges: '(B95-B97), to identify
    infectious agent' -> 'to identify infectious agent'."""
    t = _PAREN.sub(lambda m: "" if _CODE_TOKEN.search(m.group(1)) else m.group(0), note_text or "")
    t = _LEAD.sub("", t)
    t = re.sub(r"\s+,", ",", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t.strip(" .,;:")


def _note_for(cat, code: str, kind: str, flag: str):
    """(note, header): the tabular note behind a flag and, for an item of a list, the list's header
    line in the same scope ("code, if applicable, to identify:", "any associated:", "... such as:")."""
    if not hasattr(cat, "notes"):
        return None, None
    notes = cat.notes(code, kind)
    for i, n in enumerate(notes):
        if n.get("text") and n["text"] in flag:
            header = None
            for prev in reversed(notes[:i]):
                if prev["scope"] != n["scope"]:
                    break
                if prev["text"].rstrip().endswith(":") and not prev.get("refs"):
                    header = prev
                    break
            return n, header
    return None, None


# The companion applies only when present: never asked for, only coded when documented.
CONDITIONAL = re.compile(r"\b(?:if|where)\s+applicable\b|\bany\s+associated\b|\bif\s+present\b|\bif\s+known\b",
                         re.IGNORECASE)


def _flag_text(flag: str, code: str) -> str:
    """The note text inside a validator flag (store or stub wording)."""
    for marker in (f"{code} - code first ", f"{code} - ", "requires an additional code for ", "first ("):
        if marker in flag:
            return flag.split(marker, 1)[1].rstrip(")")
    return flag.split(":", 1)[-1]


_HEAD_LEAD = re.compile(r"^(?:to\s+(?:identify|indicate|specify)\s+|any\s+|the\s+|associated\s+)+", re.IGNORECASE)
_HEAD_END = re.compile(r"\s+(?:with|without|due\s+to|such\s+as|if|in|of)\b|[,(:;]", re.IGNORECASE)


def subject(purpose_text: str) -> str:
    """Main subject of what a note asks for: 'dementia with anxiety' -> 'dementia';
    'to identify infectious agent' -> 'infectious agent'; 'to identify stage of CKD' -> 'stage'."""
    t = _HEAD_LEAD.sub("", purpose_text.strip())
    return _HEAD_END.split(t, 1)[0].strip()


def companion_documented(refs: List[Dict[str, Any]], diag: CodedDiagnosis, diagnoses: Iterable[CodedDiagnosis],
                         cat, note_text: str = "") -> bool:
    from src.nlp.text_utils import has_term
    pool = [d for d in diagnoses if d.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED
            and d.assertion.value in ("present", "possible")]
    subj = subject(purpose(note_text)) if note_text else ""
    if len(subj) >= 4 and subj.lower() not in ("stage", "type", "organism", "cause", "condition"):
        # the thing the note asks for is named in a documented diagnosis ("dementia" in
        # "Dementia in Parkinson's disease"): documented, its code is what is missing
        if any(has_term(d.concept_text or d.documented_text, subj) for d in pool):
            return True
    if not refs:
        return False
    from src.terminology.icd_store import ref_matches
    for d in pool:
        codes = [c.code for c in d.codes] + [c.code for c in d.additional_codes]
        if d is not diag and any(ref_matches(c, r) for c in codes for r in refs):
            return True
    for d in pool:                                   # documented in words on another line, not yet coded
        if d is diag:
            continue                                 # its own text was just searched by the retriever
        hits = _search(cat, d.concept_text or d.documented_text)
        if any(score >= SEARCH_MIN_SCORE and any(ref_matches(code, r) for r in refs) for code, score in hits):
            return True
    return False


@lru_cache(maxsize=4096)
def _search(cat, text: str):
    """Catalog search, cached: the same diagnosis text is checked for several notes of a document."""
    try:
        return tuple((h["code"], h["score"]) for h in cat.search_candidates(text, top_k=10))
    except Exception:
        return ()


def make_query(diag: CodedDiagnosis, purposes: List[str]) -> Dict[str, Any]:
    evidence = diag.evidence[0].text if diag.evidence else diag.documented_text
    opts = list(dict.fromkeys(p for p in purposes if p))[:8]
    what = "; ".join(opts)
    question = (f"The documentation states \"{evidence}\". Additional information is needed for complete "
                f"coding ({what}). Based on your clinical judgment, can this be documented? Please select one: "
                f"Documented (please specify); " + "; ".join(TAIL) + ".")
    return {"diagnosis_id": diag.id, "gap_type": "companion_information", "question": question,
            "options": ["Documented (please specify)"] + TAIL, "evidence": evidence,
            "compliance": "AHIMA/ACDIS Guidelines for Achieving a Compliant Query Practice (2022 update): "
                          "non-leading, no codes, includes 'Other' and 'Clinically undetermined'"}


def classify(diag: CodedDiagnosis, flag: str, diagnoses: List[CodedDiagnosis], cat) -> Dict[str, Optional[str]]:
    """-> {"flag": the flag to store, "purpose": info to ask for (only when a query is needed)}."""
    code = diag.codes[0].code
    kind = "code_first" if flag.startswith("CODE_FIRST_INSTRUCTION") else "use_additional"
    text = _flag_text(flag, code)
    note, header = _note_for(cat, code, kind, flag)
    conditional = bool(CONDITIONAL.search(text + " " + (header["text"] if header else "")))
    if note is not None and companion_documented(note.get("refs", []), diag, diagnoses, cat, note.get("text", "")):
        return {"flag": flag, "purpose": None}                     # documented but not coded: review
    if conditional:
        return {"flag": "ADVISORY_" + flag, "purpose": None}       # applies only when present; not present
    # Required information that is not documented: ask (a list item is asked about through its header).
    what = header["text"] if header else (note["text"] if note else text)
    p = re.sub(r",?\s*such\s+as\s*:?$", "", purpose(what), flags=re.IGNORECASE)
    return {"flag": "QUERY_" + flag, "purpose": re.sub(r"^the\s+", "", p, flags=re.IGNORECASE)}
