"""
Sentence-level clinical NER, independent of section headers (C1).

Dictionary-based (QuickUMLS-style) longest-match over token n-grams in each sentence:
- Conditions: official ICD titles, inclusion terms and Alphabetic Index main terms of the
  loaded edition (chapters for external causes / factors influencing health status / special
  purpose codes excluded from free text), plus curated abbreviations/synonyms.
- Drugs: RxNorm ingredient/brand/precise names, INN aliases and local brands.

Safety rules:
- A drug mention becomes a medication ONLY with medication context in its own segment
  (strength, dose form, route, frequency) or a prescribing verb right before it ("started",
  "on", "prescribed"...). Negating context ("stopped", "allergic to", "avoid") excludes it.
  A prose sentence therefore never becomes a medication line.
- Mentions inside allergy statements are never medications.
- Assertion comes from the deterministic ConText detector, with section defaults (past
  history -> historical, family history -> family). No guessing from an LLM.
"""

import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\-]*")
# "?" ends a sentence only right after a word ("Pneumonia? Asthma"); a leading "? X" is an uncertainty
# cue that belongs to X and must stay with it.
# Markup tags ("<note>", "</assistant>") also end a sentence, so text glued to a tag never takes the
# next mention's cue; comparison signs ("eGFR > 60", "K+ < 5.5") have a space before them and do not.
_SENT_SPLIT = re.compile(r"(?<=[.!;])\s+|(?<=[^\s?]\?)\s+|(?<=[A-Za-z\"']>)\s+|\s+(?=</?[A-Za-z])|\n+")
MAX_NGRAM = 8

GENERIC_HEADS = {
    "history", "status", "use", "problem", "problems", "examination", "condition", "disease", "disorder",
    "syndrome", "state", "complaint", "case", "care", "contact", "attack", "reaction", "admission", "review",
    "follow", "visit", "test", "patient", "family", "personal", "observation", "encounter", "screening",
    "abnormal", "findings", "finding", "change", "days", "day", "weeks", "night", "morning", "left", "right",
    "known", "started", "complains", "presents", "treatment", "therapy", "medication", "drug", "drugs",
    "infection", "injury", "lesion", "mass", "type", "stage", "chronic", "acute",
    "tab", "tabs", "tablet", "tablets", "cap", "caps", "capsule", "capsules", "syp", "syrup", "drops", "cream",
    "gel", "patch", "injection", "ointment", "inj", "dose", "doses", "food", "meals", "water",
}
NON_DRUG_NAMES = {
    "water", "oxygen", "air", "iron", "sodium", "calcium", "potassium", "magnesium", "zinc", "glucose",
    "dextrose", "sugar", "salt", "alcohol", "ethanol", "caffeine", "honey", "milk", "coffee", "tea", "egg",
    "peanut", "latex", "lactose", "starch", "talc", "sulfur", "charcoal", "silver", "gold", "copper",
    "nitrogen", "carbon dioxide", "urea", "rest", "aloe", "ginger", "garlic", "menthol", "cotton",
}
FORM_WORDS = re.compile(r"\b(tab|tabs|tablet|tablets|cap|caps|capsule|capsules|syp|syrup|inj|injection|susp|suspension|"
                        r"drops|cream|ointment|gel|inhaler|patch)\b\.?", re.IGNORECASE)
STRENGTH = re.compile(r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|gm|ml|iu|units?)\b", re.IGNORECASE)
PRESCRIBE_BEFORE = re.compile(
    r"\b(started|start|starting|prescribed|prescribe|continue|continued|continuing|given|give|take|taking|takes|"
    r"on|rx|added|add|commenced|initiated|advised|use|using)\s*(?:on\s+)?(?:tab\.?|cap\.?|syp\.?|inj\.?)?\s*$",
    re.IGNORECASE)
NEGATE_BEFORE = re.compile(
    r"\b(stopped|stop|discontinued|discontinue|held|hold|ceased|avoid|avoiding|off|not\s+on|no\s+longer\s+on|"
    r"allergic\s+to|allergy\s+to|intolerant\s+(?:of|to)|reaction\s+to|instead\s+of|switched\s+from)\b[\w\s]{0,20}$",
    re.IGNORECASE)


def norm_phrase(s: str) -> str:
    return " ".join(t.lower().replace("'s", "") for t in _WORD.findall(s))


@dataclass
class Mention:
    kind: str          # "condition" | "drug"
    text: str
    start: int
    end: int
    key: str


def sentences(text: str, base: int = 0) -> List[Tuple[int, int, str]]:
    out, pos = [], 0
    for m in _SENT_SPLIT.finditer(text):
        seg = text[pos:m.start()]
        if seg.strip():
            lead = len(seg) - len(seg.lstrip())
            out.append((base + pos + lead, base + pos + lead + len(seg.strip()), seg.strip()))
        pos = m.end()
    seg = text[pos:]
    if seg.strip():
        lead = len(seg) - len(seg.lstrip())
        out.append((base + pos + lead, base + pos + lead + len(seg.strip()), seg.strip()))
    return out


class PhraseMatcher:
    """Longest-match, non-overlapping n-gram matcher over normalized phrases."""

    def __init__(self, conditions: Iterable[str], drugs: Iterable[str], abbreviations: Iterable[str]):
        self.conditions: Set[str] = {p for p in (norm_phrase(c) for c in conditions) if self._ok_condition(p)}
        self.abbrev: Set[str] = {norm_phrase(a) for a in abbreviations if a}
        self.drugs: Set[str] = {p for p in (norm_phrase(d) for d in drugs) if len(p) >= 4}

    @staticmethod
    def _ok_condition(p: str) -> bool:
        return bool(p) and len(p) >= 3 and p not in GENERIC_HEADS and not p.isdigit()

    def find(self, sentence: str, base: int) -> List[Mention]:
        toks = [(m.group(0), m.start(), m.end()) for m in _WORD.finditer(sentence)]
        out: List[Mention] = []
        i = 0
        while i < len(toks):
            hit = None
            for n in range(min(MAX_NGRAM, len(toks) - i), 0, -1):
                span = toks[i:i + n]
                raw = sentence[span[0][1]:span[-1][2]]
                key = norm_phrase(raw)
                if key in self.drugs:
                    hit = Mention("drug", raw, base + span[0][1], base + span[-1][2], key)
                elif key in self.conditions or (key in self.abbrev and raw.isupper() and len(raw) >= 2):
                    hit = Mention("condition", raw, base + span[0][1], base + span[-1][2], key)
                if hit:
                    i += n
                    break
            if hit:
                out.append(hit)
            else:
                i += 1
        return out


def has_med_context(segment: str, before: str) -> bool:
    """Strength, dose form, route or frequency in the drug's own segment, or a prescribing verb before it."""
    from src.nlp.frequency import parse_frequency
    if STRENGTH.search(segment) or FORM_WORDS.search(before[-12:] + " " + segment):
        return True
    if parse_frequency(segment) is not None:
        return True
    return bool(PRESCRIBE_BEFORE.search(before[-30:]))


def negated_before(before: str) -> bool:
    return bool(NEGATE_BEFORE.search(before[-40:]))
