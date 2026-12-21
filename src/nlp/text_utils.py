"""
Shared text-matching helpers (PROJECT_BRIEF rule 11).

All clinical term / drug-name matching must go through these helpers so that
matching is word-boundary or exact-token based, never a bare substring test
(e.g. "dm" must not match "admitted").
"""

import re
from functools import lru_cache
from typing import FrozenSet, Iterable, Optional

# Leading list markers only: "1.", "2)", "-", "*", "•". Never strips trailing digits
# ("CKD stage 3" stays intact).
_LIST_MARKER = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s*")

# Salt / ester words stripped when reducing a drug name to its base ingredient.
_SALT_WORDS = {
    "succinate", "tartrate", "hydrochloride", "hcl", "sodium", "potassium", "calcium",
    "besylate", "besilate", "maleate", "mesylate", "citrate", "sulfate", "sulphate",
    "phosphate", "acetate", "fumarate", "bromide", "magnesium", "dihydrate", "monohydrate",
    "trihydrate", "er", "sr", "xl", "xr", "cr",
}
_INGREDIENT_SPLIT = re.compile(r"\s*(?:-|/|\+|\band\b|\bwith\b|,)\s*", re.IGNORECASE)


def strip_list_marker(line: str) -> str:
    """Remove a single leading list marker and surrounding whitespace."""
    return _LIST_MARKER.sub("", line, count=1).strip()


# ---------------------------------------------------------------- note-structure helpers (RB-1, RB-2)
_ROW_NUMBER = re.compile(r"^\s*\d{1,3}\s*[.)]?\s*$")
_RULE_CELL = re.compile(r"^[\s:\-=+]*$")


def table_cells(line: str) -> Optional[list]:
    """Cells of a pipe-table row as [(text, offset_in_line)], or None if the line is not a table row.

    "| 1 | No Vitiligo |" -> [("No Vitiligo", 8)]. Row-number cells ("1", "2.", "3)") and rule rows
    ("|---|---|") carry no content and are dropped, so a row number can never be read as part of the
    mention (e.g. as a CKD stage)."""
    if not line.lstrip().startswith("|") or line.count("|") < 2:
        return None
    cells, pos = [], 0
    for part in line.split("|"):
        txt = part.strip()
        if txt and not _ROW_NUMBER.match(txt) and not _RULE_CELL.match(txt):
            cells.append((txt, pos + part.find(txt)))
        pos += len(part) + 1
    return cells


_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = (r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{1,2}\s+" + _MONTH + r",?\s+\d{4}|"
         + _MONTH + r"\s+\d{1,2},?\s+\d{4})")
DATE_LINE = re.compile(r"(?i)^\s*(?:(?:date[d]?|dos|date\s+of\s+(?:service|visit))\s*[:\-]?\s*)?" + _DATE + r"\s*\.?\s*$")
PAGE_MARKER = re.compile(r"(?i)^\s*(?:page\s*)?\d{1,3}\s+of\s+\d{1,3}\s*$|^\s*page\s+\d{1,3}(?:\s*/\s*\d{1,3})?\s*$")

# A diagnosis line's own label: "Clinical impression - X", "Working diagnosis: X", "Impression - X".
DX_LEAD_IN = re.compile(
    r"(?i)^\s*(?:on\s+)?(?:(?:clinical|working|provisional|differential|final|primary|secondary)\s+)?"
    r"(?:impressions?|diagnos[ie]s|assessment|dx)\s*[-\u2013:]\s*")


@lru_cache(maxsize=4096)
def _term_regex(term: str) -> re.Pattern:
    # Escape the term, allow flexible internal whitespace, and anchor on word
    # boundaries. Lookarounds are used instead of \b so terms that start/end with
    # punctuation (e.g. "h/o", "s/p") still anchor correctly.
    parts = [re.escape(p) for p in term.strip().split()]
    body = r"\s+".join(parts)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


def has_term(text: Optional[str], term: Optional[str]) -> bool:
    """True when `term` occurs in `text` as a whole word/phrase (case-insensitive)."""
    if not text or not term or not term.strip():
        return False
    if term.isascii() and text.isascii():
        # A match needs every word of the term in the text (for ASCII, IGNORECASE is lower-casing): a missing
        # word answers False without compiling a pattern (RB-56: thousands of distinct diagnosis texts).
        low = text.lower()
        if any(p not in low for p in term.lower().split()):
            return False
    return _term_regex(term).search(text) is not None


def has_any_term(text: Optional[str], terms: Iterable[str]) -> bool:
    return any(has_term(text, t) for t in terms)


def find_term(text: Optional[str], term: str) -> Optional[re.Match]:
    if not text or not term or not term.strip():
        return None
    return _term_regex(term).search(text)


def normalize_drug_key(name: Optional[str]) -> str:
    """Lowercase, collapse whitespace, strip salt words: 'Metoprolol Succinate' -> 'metoprolol'."""
    if not name:
        return ""
    words = [w for w in re.split(r"\s+", name.strip().lower()) if w]
    base = [w for w in words if w not in _SALT_WORDS]
    return " ".join(base or words)


def drug_ingredients(name: Optional[str]) -> FrozenSet[str]:
    """
    Base ingredients of a (possibly combination) generic name.
    'Amoxicillin-Clavulanate' -> {'amoxicillin', 'clavulanate'};
    'Trimethoprim-Sulfamethoxazole' -> {'trimethoprim', 'sulfamethoxazole'}.
    """
    if not name:
        return frozenset()
    parts = [normalize_drug_key(p) for p in _INGREDIENT_SPLIT.split(name) if p.strip()]
    return frozenset(p for p in parts if p)


def drug_matches(med_generic_name: Optional[str], rule_drug: Optional[str]) -> bool:
    """
    True when the prescribed drug is, or contains as an ingredient, the rule's drug.
    Exact match on normalized ingredient names, never substrings.
    A rule naming a combination product matches only if all its ingredients are present.
    """
    med_ings = drug_ingredients(med_generic_name)
    rule_ings = drug_ingredients(rule_drug)
    if not med_ings or not rule_ings:
        return False
    if normalize_drug_key(med_generic_name) == normalize_drug_key(rule_drug):
        return True
    return rule_ings.issubset(med_ings)
