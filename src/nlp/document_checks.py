"""
Document-level edge cases (F7, FSD §12).

multiple_patients(text): one page / message that seems to hold more than one patient. Signals,
each needing two DIFFERENT values: patient-name labels, patient-ID labels (MRN, registration /
patient number), or stated ages. Clinician labels ("Doctor", "Consultant", "Dr") are ignored. A
repeated header for the same patient (case / spacing differences) is not a signal.

other_scripts(text): letters from non-Latin scripts. Extraction is English-only, so such text is
not analysed; the reviewer is told to read it. Isolated symbols (degree sign, micro sign, a Greek
letter in "beta-blocker") do not count: a script must contribute at least MIN_SCRIPT_LETTERS
letters and MIN_SCRIPT_SHARE of all letters. Romanised text in another language (for example
Roman Urdu) is Latin script and is not detected.
"""
from __future__ import annotations

import re
import unicodedata
from typing import List, Optional

_NAME = re.compile(r"(?im)^[ \t]*(?:patient(?:'s)?[ \t]*name|pt\.?[ \t]*name|name[ \t]+of[ \t]+(?:the[ \t]+)?patient|"
                   r"patient)[ \t]*[:#\-][ \t]*([^\n]+)$")
_ID = re.compile(r"(?im)\b(?:mrn|mr[ \t]*no\.?|reg(?:istration)?\.?[ \t]*no\.?|patient[ \t]*(?:id|no\.?|number))"
                 r"[ \t]*[:#\-]?[ \t]*([A-Za-z0-9\-/]{3,})")
_AGE = re.compile(r"(?i)\bage\b[ \t]*[:=]?[ \t]*(\d{1,3})(?:[ \t]*(years?|yrs?|y|months?|mo))?")

MIN_SCRIPT_LETTERS, MIN_SCRIPT_SHARE = 5, 0.02


def _norm(v: str) -> str:
    v = re.split(r"[,;(]|\b(?:age|sex|gender|mrn|dob)\b", v, maxsplit=1, flags=re.I)[0]
    return re.sub(r"[^a-z0-9]", "", v.lower())


def multiple_patients(text: str) -> Optional[str]:
    """Returns the signal ("patient_name" | "patient_id" | "age") or None."""
    names = {_norm(m.group(1)) for m in _NAME.finditer(text)} - {""}
    if len(names) > 1:
        return "patient_name"
    ids = {m.group(1).lower() for m in _ID.finditer(text)}
    if len(ids) > 1:
        return "patient_id"
    ages = set()
    for m in _AGE.finditer(text):
        unit = (m.group(2) or "y").lower()
        ages.add((int(m.group(1)), "m" if unit.startswith("mo") else "y"))
    if len(ages) > 1:
        return "age"
    return None


def _script(ch: str) -> Optional[str]:
    if not ch.isalpha() or ord(ch) < 0x250:          # Basic Latin .. Latin Extended-B
        return None
    try:
        name = unicodedata.name(ch)
    except ValueError:
        return None
    first = name.split()[0]
    if first in ("LATIN", "MODIFIER"):
        return None
    return "CJK" if first in ("CJK", "HIRAGANA", "KATAKANA", "HANGUL") else first


def other_scripts(text: str) -> List[str]:
    counts, letters = {}, 0
    for ch in text:
        if ch.isalpha():
            letters += 1
            s = _script(ch)
            if s:
                counts[s] = counts.get(s, 0) + 1
    return sorted(s for s, n in counts.items() if n >= MIN_SCRIPT_LETTERS and n / max(letters, 1) >= MIN_SCRIPT_SHARE)
