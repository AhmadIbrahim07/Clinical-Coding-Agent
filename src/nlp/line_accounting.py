"""
Line accounting (DoD-3, invariant I14; docs/adr/0006-robustness-harness.md).

Every non-blank input line gets exactly one disposition, so nothing in a note is silently dropped:

    used     the line produced an extracted item (diagnosis, medication, allergy, vital/lab, patient
             detail, allergy status, advice / investigation order)
    ignored  the line carries nothing to extract, with the reason: a section heading, a page marker,
             a date line, or narrative text in which no clinical entity was found
    flagged  the line looks clinical but was not interpreted (a lab value no rule reads, or whose unit or
             value is not safe to use, a
             drug-like line that could not be parsed, an unclassified line in a diagnosis / allergy
             section), or must not be read (instruction-like text, a script the extractor cannot read)

Flagged lines that were not interpreted send the note to review (orchestrator: uninterpreted_lines).
"""
from __future__ import annotations

import re
from bisect import bisect_left
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

from src.nlp.allergy import is_status_line
from src.nlp.document_checks import other_scripts
from src.nlp.preprocessor import SECTION_PATTERNS
from src.nlp.text_utils import DATE_LINE, PAGE_MARKER
from src.schemas.canonical import LineDisposition

# Reasons that mean "clinical content the pipeline did not interpret" (they route to review).
UNINTERPRETED = ("lab_value_not_interpreted", "unparsed_medication_like_line", "not_interpreted",
                 "no_code_candidate_above_threshold", "not_coded_time_budget_exceeded",   # last: RB-56
                 "lab_unit_unclear", "lab_value_implausible")                             # Phase 2 (ADR 0007)

NARRATIVE = {"GENERAL", "CHIEF_COMPLAINT", "HPI", "HISTORY", "PMH", "FAMILY_HISTORY", "EXAMINATION", "VITALS"}

# "K+ 6.1 mmol/L", "Hb 154 g/L", "ALT 23.9 U/L", "INR 4.8", "Urine pregnancy test: positive"
_LAB_LIKE = re.compile(
    r"(?i)^[A-Za-z][A-Za-z0-9+.\-/() ]{0,30}?\s*[:=]?\s*(?:[<>]=?\s*)?\d+(?:\.\d+)?\s*(?:[%A-Za-zµ/^0-9.*]+(?:\s*/\s*[A-Za-z0-9.]+)?)?\s*$"
    r"|^[A-Za-z][A-Za-z0-9+.\-/() ]{1,40}?\s*[:=-]\s*(?:positive|negative|reactive|non[-\s]?reactive|detected|not\s+detected)\s*$")


# "Ref 4f3a9c", "MRN: 123456", "Reg no. A-778", "Patient ID #55" (an identifier, nothing to extract)
_IDENTIFIER = re.compile(r"(?i)^(?:ref(?:erence)?|mrn|mr\s*no|id|reg(?:istration)?|patient\s+id|pt\s+id|"
                         r"file|case|visit|encounter|token)\.?\s*(?:no\.?|number|#)?\s*[:#.\-]?\s*[A-Za-z0-9][A-Za-z0-9\-/]*$")


# "CKD stage 4", "Diabetes type 2", "Grade 3 sprain": the number qualifies a condition, it is not a lab value.
_QUALIFIER_NUMBER = re.compile(r"(?i)\b(?:stage|grade|type|class|degree)\s*[0-9]+[a-c]?\s*\W*$")


# RB-27 (fixes-6): what makes "name number unit" a prescription or a symptom, never a lab value.
# A dose strength with no per-unit after it ("40 mg", "10 units"; "mg/dL", "mL/min" are lab units).
_DOSE_STRENGTH = re.compile(r"(?i)\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|gm|ml|iu|units?)\b(?!\s*/)")
# A trailing duration: "Fever 3 days", "Cough x 5 days", "Headache for 2 weeks", "Pain since 6 months".
_DURATION = re.compile(r"(?i)(?:\b(?:x|for|since|over)\s*|×\s*|\s)\d+(?:\.\d+)?\s*(?:days?|d|weeks?|wks?|w|months?|mths?|"
                       r"years?|yrs?|hours?|hrs?|h)\.?\s*$")


def _prescription_or_duration(line: str) -> bool:
    from src.nlp.frequency import parse_frequency
    from src.nlp.sentence_ner import FORM_WORDS
    return bool(FORM_WORDS.match(line) or _DOSE_STRENGTH.search(line) or _DURATION.search(line)
                or parse_frequency(line) is not None)


def is_lab_like(line: str) -> bool:
    """A lab / vital value line ("K+ 6.1 mmol/L", "INR 4.8", "GFR 109.3 mL/min/1.73m2", "HbA1c 7.2%"). Never a
    prescription (dose form, dose strength, schedule) or a symptom with a duration (RB-27)."""
    line = line.strip()
    return bool(_LAB_LIKE.match(line)) and not _QUALIFIER_NUMBER.search(line) and not _prescription_or_duration(line)


def lab_line_reason(flags: Sequence[str]) -> str:
    """Why a lab value (src/nlp/labs.py) was not used."""
    if "implausible" in flags:
        return "lab_value_implausible"
    if "unit_unclear" in flags or "unit_not_recognised" in flags:
        return "lab_unit_unclear"
    return "lab_value_not_interpreted"


def is_identifier(line: str) -> bool:
    return bool(_IDENTIFIER.match(line.strip()))


def _prose(content: str) -> bool:
    """Narrative prose (ignorable when no entity was found): a sentence, not a list item."""
    words = re.findall(r"[A-Za-z]+", content)
    return len(words) >= 4 or (len(words) >= 2 and content.rstrip().endswith("."))


def _overlaps(a: Tuple[int, int], b: Tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


class _FirstOverlap:
    """The first (s, e, reason) in list order that overlaps a span: the same answer as scanning the list, without
    scanning it for every line (RB-55: a note of n lines and n findings cost O(n^2)). Spans up to SHORT characters
    are found through a window on their sorted starts; longer ones (rare) are checked one by one."""
    SHORT = 2048

    def __init__(self, used: Sequence[Tuple[int, int, str]]):
        self.used = used
        short = sorted((s, k) for k, (s, e, _) in enumerate(used) if e - s <= self.SHORT)
        self.starts = [s for s, _ in short]
        self.keys = [k for _, k in short]
        self.long = [k for k, (s, e, _) in enumerate(used) if e - s > self.SHORT]

    def find(self, span: Tuple[int, int]) -> Optional[str]:
        lo, hi = bisect_left(self.starts, span[0] - self.SHORT), bisect_left(self.starts, span[1])
        ks = [k for k in self.keys[lo:hi] + self.long if _overlaps(span, self.used[k][:2])]
        return self.used[min(ks)][2] if ks else None


def _entries_by_start(section_lines: Sequence[Tuple[str, int, int, str]]):
    """section_lines entries whose start lies in [start, end), in list order (RB-55: indexed, not scanned)."""
    order = sorted(range(len(section_lines)), key=lambda k: section_lines[k][1])
    starts = [section_lines[k][1] for k in order]

    def entries(start: int, end: int):
        ks = sorted(order[bisect_left(starts, start):bisect_left(starts, end)])
        return [section_lines[k] for k in ks]
    return entries


def account_lines(text: str, section_lines: Sequence[Tuple[str, int, int, str]],
                  used: Iterable[Tuple[int, int, str]], excluded: Iterable[Tuple[int, int]],
                  advice_sections: Sequence[str] = ("ADVICE", "FOLLOW_UP"),
                  is_drug_like: Callable[[str], bool] = lambda s: False,
                  unread_labs: Iterable[Tuple[int, int, str]] = ()) -> List[LineDisposition]:
    used = list(used)
    excluded = list(excluded)
    first_used, entries_in = _FirstOverlap(used), _entries_by_start(section_lines)
    unread_lab = _FirstOverlap(list(unread_labs))
    out: List[LineDisposition] = []
    pos = 0
    for raw in text.splitlines(keepends=True):
        body = raw.rstrip("\r\n")
        start, end = pos, pos + len(body)
        pos += len(raw)
        if not body.strip():
            continue
        lead = len(body) - len(body.lstrip())
        start, end = start + lead, start + lead + len(body.strip())
        span = (start, end)

        def mark(status, reason):
            out.append(LineDisposition(start=start, end=end, status=status, reason=reason))

        if any(_overlaps(span, x) for x in excluded):
            mark("flagged", "instruction_like_content")
            continue
        if other_scripts(body):
            mark("flagged", "language_not_supported")
            continue
        lab = unread_lab.find(span)
        if lab:                      # a lab value nothing read: the line stays flagged even if it gave something else
            mark("flagged", lab)
            continue
        hit = first_used.find(span)
        if hit:
            mark("used", hit)
            continue
        entries = entries_in(start, end)
        if not entries:
            is_heading = any(p.search(body) for _, p in SECTION_PATTERNS)
            mark("ignored", "section_heading" if is_heading else "no_content")
            continue
        content = " ".join(c for _, _, _, c in entries).strip()
        sec = entries[0][0]
        if is_status_line(body):
            mark("used", "allergy_status")
        elif PAGE_MARKER.match(content):
            mark("ignored", "page_marker")
        elif DATE_LINE.match(content):
            mark("ignored", "date_line")
        elif _IDENTIFIER.match(content):
            mark("ignored", "identifier_line")
        elif is_drug_like(content):
            mark("flagged", "unparsed_medication_like_line")
        elif any(is_lab_like(c) for _, _, _, c in entries):
            mark("flagged", "lab_value_not_interpreted")
        elif sec in advice_sections:
            mark("used", "advice")
        elif sec == "INVESTIGATIONS":
            mark("used", "investigation_order")
        elif sec in NARRATIVE and _prose(content):
            mark("ignored", "narrative_no_findings")
        else:
            # A short, list-like line that produced nothing ("Hydronephrosis", "dard kam hai") may be a
            # finding the dictionary does not know: a human must look at it, it is never ignored.
            mark("flagged", "not_interpreted")
    return _join_wraps(text, out)


_WRAP_END = re.compile(r"[A-Za-z]-$")


def _join_wraps(text: str, out: List[LineDisposition]) -> List[LineDisposition]:
    """A word broken across lines ("Hyper-" / "tension screening ...") is one line: the fragment takes
    its continuation's status (reason line_wrap), so the pair is read and counted once."""
    for i in range(len(out) - 1):
        a, b = out[i], out[i + 1]
        frag, cont = text[a.start:a.end], text[b.start:b.end]
        if (_WRAP_END.search(frag) and cont[:1].islower() and "\n" in text[a.end:b.start]
                and not text[a.end:b.start].strip() and text[a.end:b.start].count("\n") == 1):
            out[i] = LineDisposition(start=a.start, end=a.end, status=b.status, reason="line_wrap")
    return out


def uninterpreted_count(dispositions: Sequence[LineDisposition]) -> int:
    return sum(1 for d in dispositions if d.status == "flagged" and d.reason in UNINTERPRETED)
