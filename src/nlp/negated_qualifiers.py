"""
Negated-prefix qualifiers (RB-21, fixes-4).

A mention that negates a qualifier ("non-alcoholic fatty liver disease", "non diabetic hypoglycemia",
"nonunion", "hypoglycemia, not diabetic", "hypoglycemia without diabetes") must never retrieve or select
a code whose title ASSERTS that qualifier ("Alcoholic fatty liver" K70.0, "Type 2 diabetes mellitus with
hypoglycemia" E11.649). General rule, no term list:

- negated_stems(mention): the stem of the word right after "non-" / "non " / a fused "non" prefix
  ("nonalcoholic" -> alcohol), or after "not" / "without" / "w/o" inside the mention. A leading "not X"
  never reaches here: it is an ABSENT assertion (src/nlp/assertion.py) and the diagnosis is not coded.
- title_asserts(title, stems): the first title word with one of those stems that the title does not
  negate itself. A title word is negated when it follows "non", is fused into a "non..." word, or sits in
  a "without ..." / "not ..." clause ("Non-ST elevation", "Nonalcoholic steatohepatitis",
  "... without coma"). Matching is on whole words (word boundaries), never substrings.
- stems: a small suffix stripper (alcoholic/alcohol, diabetic/diabetes, infective/infectious/infection),
  with a minimum stem of 5 letters; shorter words are compared exactly ("ST").
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import FrozenSet, Iterable, List, Optional, Tuple

_WORD = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]+(?![A-Za-z0-9])")
_SUFFIXES = ("ious", "ous", "ive", "ic", "ion", "es", "al", "ed", "s")
_MIN_STEM = 5
_FUSED_MIN = 4            # "nonunion" -> union; "none" is not a negation
_CLAUSE_NEG = ("without", "not")
_CLAUSE_END = re.compile(r"[,;()\[\]]")


def stem(word: str) -> str:
    w = word.lower()
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= _MIN_STEM:
            return w[: -len(suf)]
    return w


def _tokens(text: str) -> List[Tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in _WORD.finditer(text or "")]


def _negated_flags(text: str) -> List[Tuple[str, bool, Optional[str]]]:
    """(word, negated, fused remainder) for each word of `text`."""
    toks = _tokens(text.replace("w/o", "without"))
    out = []
    clause = False
    prev_end = 0
    for i, (w, s, e) in enumerate(toks):
        lw = w.lower()
        if clause and _CLAUSE_END.search(text[prev_end:s]):
            clause = False
        if clause and lw == "with":
            clause = False
        neg = clause or (i > 0 and toks[i - 1][0].lower() == "non" and not text[toks[i - 1][2]:s].strip(" -"))
        fused = w[3:] if lw.startswith("non") and len(w) - 3 >= _FUSED_MIN else None
        out.append((w, neg, fused))
        if lw in _CLAUSE_NEG:
            clause = True
        prev_end = e
    return out


@lru_cache(maxsize=4096)
def negated_stems(mention: str) -> FrozenSet[str]:
    stems = set()
    words = _negated_flags(mention or "")
    for i, (w, neg, fused) in enumerate(words):
        if w.lower() in ("non",) + _CLAUSE_NEG:
            continue
        if fused:
            stems.add(stem(fused))
        elif neg and (i == 0 or words[i - 1][0].lower() in ("non",) + _CLAUSE_NEG):
            stems.add(stem(w))        # only the word right after the negation is the negated qualifier
    return frozenset(stems)


def title_asserts(title: str, stems: Iterable[str]) -> Optional[str]:
    """The first title word asserting one of `stems` (not negated by the title itself), or None."""
    stems = frozenset(stems)
    if not stems:
        return None
    for w, neg, fused in _negated_flags(title or ""):
        if neg or fused or w.lower() in ("non",) + _CLAUSE_NEG:
            continue
        if stem(w) in stems:
            return w
    return None
