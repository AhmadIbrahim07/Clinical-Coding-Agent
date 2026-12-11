"""
Clinical Text Preprocessor & Normalizer
Complies with FSD §3.3 (Module M3) and BRD §8.1 (BR-005).
Handles section segmentation, abbreviation expansion, and UCUM unit normalization.
"""

import re
from typing import Dict, List, Tuple, Any

from src.nlp.text_utils import table_cells

# Clinical abbreviations dictionary
ABBREVIATIONS: Dict[str, str] = {
    # Frequencies
    r"\b(OD|qd|q\.d\.)\b": "once daily",
    r"\b(BD|BID|b\.i\.d\.)\b": "twice daily",
    r"\b(TDS|TID|t\.i\.d\.)\b": "three times daily",
    r"\b(QID|q\.i\.d\.)\b": "four times daily",
    r"\b(Q4H|q4h)\b": "every 4 hours",
    r"\b(Q6H|q6h)\b": "every 6 hours",
    r"\b(Q8H|q8h)\b": "every 8 hours",
    r"\b(Q12H|q12h)\b": "every 12 hours",
    r"\b(HS|h\.s\.)\b": "at bedtime",
    r"\b(PRN|p\.r\.n\.|SOS|sos)\b": "as needed",
    r"\b(STAT|stat)\b": "immediately",
    r"\b(AC|a\.c\.)\b": "before meals",
    r"\b(PC|p\.c\.)\b": "after meals",
    
    # Forms
    r"\b(Tab|tab|Tab\.)\b": "Tablet",
    r"\b(Cap|cap|Cap\.)\b": "Capsule",
    r"\b(Syp|syp|Syrup)\b": "Syrup",
    r"\b(Inj|inj|Inj\.)\b": "Injection",
    r"\b(Oint|oint)\b": "Ointment",
    r"\b(gtt|gtts)\b": "drops",
    
    # Common clinical conditions/acronyms
    r"\b(T2DM|T2D)\b": "Type 2 diabetes mellitus",
    r"\b(T1DM|T1D)\b": "Type 1 diabetes mellitus",
    r"\b(HTN)\b": "Hypertension",
    r"\b(CKD)\b": "Chronic kidney disease",
    r"\b(CAD)\b": "Coronary artery disease",
    r"\b(CHF)\b": "Congestive heart failure",
    r"\b(COPD)\b": "Chronic obstructive pulmonary disease",
    r"\b(GERD)\b": "Gastroesophageal reflux disease",
    r"\b(UTI)\b": "Urinary tract infection",
    r"\b(OA)\b": "Osteoarthritis",
    r"\b(MDD)\b": "Major depressive disorder",
    r"\b(PUD)\b": "Peptic ulcer disease"
}

CONDITION_ABBREVIATIONS = {
    r"\b(T2DM|T2D|DM2|DM 2)\b": "Type 2 diabetes mellitus",
    r"\b(T1DM|T1D|DM1)\b": "Type 1 diabetes mellitus",
    r"\b(HTN)\b": "Hypertension",
    r"\b(CKD)\b": "Chronic kidney disease",
    r"\b(ESRD)\b": "End stage renal disease",
    r"\b(CAD)\b": "Coronary artery disease",
    r"\b(CHF)\b": "Congestive heart failure",
    r"\b(COPD)\b": "Chronic obstructive pulmonary disease",
    r"\b(GERD)\b": "Gastroesophageal reflux disease",
    r"\b(UTI)\b": "Urinary tract infection",
    r"\b(URTI)\b": "Upper respiratory tract infection",
    r"\b(OA)\b": "Osteoarthritis",
    r"\b(RA)\b": "Rheumatoid arthritis",
    r"\b(MDD)\b": "Major depressive disorder",
    r"\b(PUD)\b": "Peptic ulcer disease",
    r"\b(TB)\b": "Tuberculosis",
    r"\b(AF|AFib)\b": "Atrial fibrillation",
    r"\b(MI)\b": "Myocardial infarction",
    r"\b(IHD)\b": "Ischemic heart disease",
    r"\b(BPH)\b": "Benign prostatic hyperplasia",
    r"\b(DVT)\b": "Deep vein thrombosis",
    # FY2027 tabular wording (K76.0 / K75.81 inclusion terms), so a negated qualifier is visible (RB-21)
    r"\b(NAFLD)\b": "Nonalcoholic fatty liver disease",
    r"\b(NASH)\b": "Nonalcoholic steatohepatitis",
    r"\b(MASLD)\b": "Metabolic dysfunction-associated steatotic liver disease",
    r"\b(MASH)\b": "Metabolic dysfunction-associated steatohepatitis",
}


# Staged CKD written compactly: "CKD4", "CKD-4", "CKD IV", "CKD stage IIIb", "stage IV CKD".
# Kept out of CONDITION_ABBREVIATIONS on purpose: NER derives its abbreviation phrases from those
# pattern strings, and roman numerals must never become standalone abbreviations. Stages 1-5 only
# (3a/3b included); anything else (CKD6, CKD 0, CKD alone) is left for the plain CKD expansion.
_CKD_STAGE = r"(?P<{g}>3\s*[ab]|[1-5]|III\s*[ab]|IV|V|III|II|I)"
_CKD_AFTER = re.compile(r"(?i)\bCKD(?:\s*-\s*|\s*)(?:stage\s*-?\s*)?" + _CKD_STAGE.format(g="s") + r"(?![A-Za-z0-9])")
_CKD_BEFORE = re.compile(r"(?i)\bstage\s*-?\s*" + _CKD_STAGE.format(g="s") + r"\s+CKD\b")
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}


def _ckd_stage(m: "re.Match") -> str:
    s = re.sub(r"\s+", "", m.group("s")).lower()
    sub = s[-1] if s[-1] in "ab" and s not in ("iv", "v") else ""
    base = s[:-1] if sub else s
    return f"Chronic kidney disease stage {_ROMAN.get(base, base)}{sub}"


def expand_ckd_stage(text: str) -> str:
    return _CKD_BEFORE.sub(_ckd_stage, _CKD_AFTER.sub(_ckd_stage, text))


def expand_condition_abbreviations(text: str) -> str:
    """Expand diagnosis abbreviations only (frequency/form abbreviations are left alone)."""
    out = expand_ckd_stage(text)
    for pattern, replacement in CONDITION_ABBREVIATIONS.items():
        out = re.sub(pattern, replacement, out)
    return out


# Section header patterns. A header may carry a short parenthetical: "Prescriptions (Rx):",
# "Diagnosis (provisional):" (regression 2026-11-26: such a header was missed and the Rx line dropped).
SECTION_PATTERNS: List[Tuple[str, re.Pattern]] = [
    # OCR tolerance: printed "Complaints" is often read as "Complalnts" / "Compla1nts" (i/l/1 confusion).
    ("CHIEF_COMPLAINT", re.compile(r"(?i)\b(chief\s+complaints?|c/o|presenting\s+compla[il1]nts?|compla[il1]nts?)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("HPI", re.compile(r"(?i)\b(history\s+of\s+present\s+illness|hpi|presenting\s+history)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("FAMILY_HISTORY", re.compile(r"(?i)\b(family\s+history|fhx|fh)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("PMH", re.compile(r"(?i)\b(past\s+medical\s+history|past\s+history|pmhx|pmh)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("HISTORY", re.compile(r"(?i)\b(history)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("ALLERGIES", re.compile(r"(?i)\b(allergies|allergy|allergic\s+to|known\s+allergies|nkda)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("VITALS", re.compile(r"(?i)\b(vitals|vital\s+signs|physical\s+examination|o/e|exam)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    # Examination findings are a section of their own: not coded as diagnoses (not a narrative section).
    ("EXAMINATION", re.compile(r"(?i)\b(examination|on\s+examination|general\s+examination|systemic\s+examination)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("DIAGNOSIS", re.compile(r"(?i)\b(assessment\s*(?:and|&)\s*plan|impression\s*(?:and|&)\s*plan|a\s*&\s*p|diagnosis|impression|assessment|dx|diagnoses)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("MEDICATIONS", re.compile(r"(?i)\b(medications?|medicines?|meds|rx|prescriptions?|current\s+medications|treatment\s+plan|treatment)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("INVESTIGATIONS", re.compile(r"(?i)\b(investigations?|labs|diagnostic\s+tests|tests\s+ordered)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("ADVICE", re.compile(r"(?i)\b(advice|instructions|lifestyle|diet|counseling)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    ("FOLLOW_UP", re.compile(r"(?i)\b(follow\s*-?\s*up|review|next\s+visit)\s*(?:\([^)\n]{1,30}\)\s*)?:", re.IGNORECASE)),
    # A standalone "Plan:" heading (RB-22). "Assessment and Plan" / "A&P" / "Impression and Plan" stay
    # diagnosis sections (above); "Treatment plan" is a medication section. Anchored at the line start.
    ("PLAN", re.compile(r"(?i)^\s*(?:management\s+)?plan(?:\s+of\s+care)?\s*(?:\([^)\n]{1,30}\)\s*)?:")),
]


class TextPreprocessor:
    def __init__(self):
        pass

    def expand_abbreviations(self, text: str) -> str:
        """
        Expands clinical abbreviations into standardized terms.
        """
        normalized = text
        for pattern, replacement in ABBREVIATIONS.items():
            normalized = re.sub(pattern, replacement, normalized, flags=re.IGNORECASE)
        return normalized

    def segment_lines(self, text: str) -> List[Tuple[str, int, int, str]]:
        """
        Section-tagged lines with offsets: [(section, start, end, content)], where content is the
        line with any section header removed and (start, end) its span in `text`.
        """
        out: List[Tuple[str, int, int, str]] = []
        current = "GENERAL"
        inline_field = False  # header carried its own content ("Allergies: NKDA") -> one-line field
        pos = 0
        for raw in text.splitlines(keepends=True):
            line = raw.rstrip("\r\n")
            start = pos
            pos += len(raw)
            if not line.strip():
                continue
            content, content_start = line, start
            header = False
            for sec_name, pattern in SECTION_PATTERNS:
                m = pattern.search(line)
                if m:
                    current = sec_name
                    content, content_start = line[m.end():], start + m.end()
                    header = True
                    inline_field = bool(content.strip())
                    break
            if not header and inline_field and not re.match(r"^\s*(?:\d+[.)]|[-*•])\s*", line) \
                    and table_cells(line) is None:      # list items and table rows continue the field
                current, inline_field = "GENERAL", False  # narrative after a one-line field
            cells = table_cells(content)
            if cells is not None:            # pipe-table row: one entry per content cell (RB-2)
                for txt, off in cells:
                    out.append((current, content_start + off, content_start + off + len(txt), txt))
                continue
            lead = len(content) - len(content.lstrip())
            content = content.strip()
            if content:
                out.append((current, content_start + lead, content_start + lead + len(content), content))
        return out

    def segment_sections(self, text: str) -> Dict[str, str]:
        """
        Segments clinical text into standardized clinical sections.
        """
        lines = text.splitlines()
        sections: Dict[str, List[str]] = {"GENERAL": []}
        current_section = "GENERAL"

        for line in lines:
            line_str = line.strip()
            if not line_str:
                continue

            matched_sec = None
            for sec_name, pattern in SECTION_PATTERNS:
                if pattern.search(line_str):
                    matched_sec = sec_name
                    # Strip the header if on the same line
                    remaining = pattern.sub("", line_str).strip()
                    current_section = sec_name
                    if current_section not in sections:
                        sections[current_section] = []
                    if remaining:
                        sections[current_section].append(remaining)
                    break

            if matched_sec is None:
                sections[current_section].append(line_str)

        return {k: "\n".join(v) for k, v in sections.items() if v}

    def normalize_units(self, text: str) -> str:
        """
        Normalizes dosages to standard UCUM units (e.g. mg, mcg, g, mL, IU).
        """
        # mcgm, microgram, ug -> mcg
        normalized = re.sub(r"(?i)\b(mcgm|micrograms?|ug|μg)\b", "mcg", text)
        # milligram, mgs -> mg
        normalized = re.sub(r"(?i)\b(milligrams?|mgs)\b", "mg", normalized)
        # grams, gm -> g
        normalized = re.sub(r"(?i)\b(grams?|gms?)\b", "g", normalized)
        # milliliters, mls -> mL
        normalized = re.sub(r"(?i)\b(milliliters?|mls?|ml)\b", "mL", normalized)
        return normalized
