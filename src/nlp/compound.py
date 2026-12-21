"""
Compound diagnosis-line splitter (A1, BRU-2 / BR-006).

Splits "no diabetes and no hypertension" / "HTN, DM; asthma" / "HTN/DM" into parts
that are each asserted with their own scope, while keeping single diagnoses whose
right-hand side is a qualifier intact ("T2DM with CKD", "Diabetes mellitus, type 2",
"Pneumonia, left lower lobe", "CKD stage 3").

A known fixed phrase whose words include a separator ("pins and needles", "hand, foot and mouth
disease") is one concept: separators inside it never split. The list is explicit and matched on
word boundaries only, tolerating one edit in a word of 5+ letters ("dsiease", fixes-7); everything
outside the phrase splits as before.
"""

import re
from dataclasses import dataclass
from typing import List, Optional

# Separators. "/" only splits between two tokens of 2+ letters so h/o, r/o, s/p, f/h/o,
# c/o and w/ stay intact.
_SPLIT = re.compile(
    r"\s*;\s*"
    r"|\s*,\s*"
    r"|\s+(?:and/or|and|or|nor)\s+"
    r"|(?<=[A-Za-z]{2})\s*/\s*(?=[A-Za-z]{2})",
    re.IGNORECASE,
)

# A right-hand part starting with one of these is a qualifier of the left part, not a
# new diagnosis.
_QUALIFIER_START = re.compile(
    r"^(?:type|stage|grade|class|unspecified|nos|left|right|bilateral|unilateral|with|without|"
    r"w/o?|due|secondary|in|of|on|controlled|uncontrolled|not\s+otherwise|initial|subsequent|"
    r"sequela|\d)\b",
    re.IGNORECASE,
)


# Single concepts that contain a separator word or comma. Extend deliberately, one phrase at a time.
FIXED_PHRASES = re.compile(
    r"\bpins\s+and\s+needles\b"
    r"|\bhand\s*,?\s*foot\s*,?\s*and\s+mouth\s+disease\b",
    re.IGNORECASE,
)

# Two findings with an ICD-10-CM combination code (R11.2 "Nausea with vomiting"). Kept together only
# when affirmed: right after a negation cue ("no nausea and vomiting") the line keeps the ordinary
# split, and the cue covers both parts (list scope, flagged assertion_inherited_from_list; fixes-9).
COMBINATION_PHRASES = re.compile(r"\bnausea\s+and\s+vomiting\b", re.IGNORECASE)
_NEGATION_BEFORE = re.compile(r"(?:\b(?:no|not|denies|denied|without|negative\s+for|absence\s+of)|\bw/o)\s*$",
                              re.IGNORECASE)


# The same fixed phrases as token lists, for matching that tolerates ONE edit (insertion, deletion,
# substitution or adjacent transposition) in a word of 5+ letters: "Hand, foot and mouth dsiease" is still the
# fixed phrase, so it never splits into "Hand" / "foot" / "mouth dsiease" (fixes-7). Short words ("and",
# "foot", "pins") must match exactly. Commas between the words are allowed, as in the regex above.
FIXED_PHRASE_TOKENS = (("pins", "and", "needles"), ("hand", "foot", "and", "mouth", "disease"))
_WORD = re.compile(r"[A-Za-z]+")
_GAP = re.compile(r"\s*,?\s*")


def _word_matches(word: str, want: str) -> bool:
    w = word.lower()
    if w == want:
        return True
    if len(w) < 5 or len(want) < 5:
        return False
    from rapidfuzz.distance import OSA
    return OSA.distance(w, want, score_cutoff=1) <= 1


def _fuzzy_fixed_spans(line: str) -> List[tuple]:
    words = list(_WORD.finditer(line))
    spans = []
    for phrase in FIXED_PHRASE_TOKENS:
        n = len(phrase)
        for i in range(len(words) - n + 1):
            seq = words[i:i + n]
            if not all(_word_matches(m.group(0), want) for m, want in zip(seq, phrase)):
                continue
            # only whitespace / one comma between consecutive words
            if all(_GAP.fullmatch(line[a.end():b.start()]) for a, b in zip(seq, seq[1:])):
                spans.append((seq[0].start(), seq[-1].end()))
    return spans


def _protected_spans(line: str) -> List[tuple]:
    spans = [(f.start(), f.end()) for f in FIXED_PHRASES.finditer(line)]
    spans += _fuzzy_fixed_spans(line)
    spans += [(f.start(), f.end()) for f in COMBINATION_PHRASES.finditer(line)
              if not _NEGATION_BEFORE.search(line[:f.start()])]
    return spans


@dataclass
class Part:
    text: str
    start: int                 # offset within the line
    separator: Optional[str]   # separator that preceded this part (None for the first)


def _sep_kind(sep: str) -> str:
    s = sep.strip().lower()
    if s == ";":
        return ";"
    if s == ",":
        return ","
    if s == "/":
        return "/"
    return s  # and / or / nor / and/or


def split_compound(line: str) -> List[Part]:
    parts: List[Part] = []
    pos = 0
    pending_sep: Optional[str] = None
    protected = _protected_spans(line)
    for m in _SPLIT.finditer(line):
        if any(a < m.end() and m.start() < b for a, b in protected):
            continue
        seg = line[pos:m.start()]
        if seg.strip():
            parts.append(Part(seg.strip(), pos + (len(seg) - len(seg.lstrip())), pending_sep))
        pending_sep = _sep_kind(m.group(0))
        pos = m.end()
    tail = line[pos:]
    if tail.strip():
        parts.append(Part(tail.strip(), pos + (len(tail) - len(tail.lstrip())), pending_sep))

    # Merge qualifier fragments back into the preceding part.
    merged: List[Part] = []
    for p in parts:
        if merged and p.separator in (",", "/") and _QUALIFIER_START.match(p.text):
            prev = merged[-1]
            end = p.start + len(p.text)
            merged[-1] = Part(line[prev.start:end].strip(), prev.start, prev.separator)
        else:
            merged.append(p)
    return merged or [Part(line.strip(), 0, None)]
