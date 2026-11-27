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
