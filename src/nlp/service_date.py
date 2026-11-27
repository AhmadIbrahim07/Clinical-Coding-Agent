"""
Date of service from a labelled line in the note (user request 2026-11-26; BRU-7 edition by date).

Used only when the submitter gave no date. Abstain over guess:
- only lines that START with a date-of-service label count: "Date", "Date of service/visit/
  consultation/encounter", "Service/Visit/Encounter/Consultation date", "DOS". Birth, admission,
  report and other dates are never used;
- formats: 2026-11-03 · 3 Nov 2026 / 03-Nov-2026 · November 3, 2026 · numeric d/m/yyyy or m/d/yyyy
  (with / . or -) only when it reads ONE way (a part above 12, or both parts equal); 03/11/2026 is
  ambiguous and is flagged, never resolved by a country default;
- two-digit years, impossible dates, dates in the future or before 1990 are flagged, not used;
- several labelled lines that disagree are flagged and none is used.
Returns (ISO date or None, flags).
"""
from __future__ import annotations

import re
from datetime import date
from typing import List, Optional, Tuple

_LABEL = re.compile(
    r"^\s*(?:\d{1,2}[.)]\s*)?(?:date\s+of\s+(?:service|visit|consultation|encounter)|"
    r"(?:service|visit|encounter|consultation)\s+date|dos|date)\s*[:\-]\s*(?P<val>.+?)\s*$",
    re.IGNORECASE | re.MULTILINE)
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})\b")
_NUMERIC = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\b")
_DAY_MONTH = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s\-]+([A-Za-z]{3,9})\.?,?[\s\-]+(\d{4})\b")
_MONTH_DAY = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b")
EARLIEST = date(1990, 1, 1)


def _month(word: str) -> Optional[int]:
    w = word.lower()
    m = _MONTHS.get(w[:3])
    full = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
            "october", "november", "december"]
    return m if m and (len(w) == 3 or w == full[m - 1] or (w == "sept" and m == 9)) else None


def _make(y: int, m: int, d: int) -> Optional[date]:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _parse(value: str) -> Tuple[Optional[date], Optional[str]]:
    v = value.strip()
    if m := _ISO.match(v):
        d = _make(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return (d, None) if d else (None, "date_of_service_unreadable_in_text")
    if m := _NUMERIC.match(v):
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if a == b:
            d = _make(y, a, b)
        elif a > 12 >= b:
            d = _make(y, b, a)                      # day/month
        elif b > 12 >= a:
            d = _make(y, a, b)                      # month/day
        elif a <= 12 and b <= 12:
            return None, "date_of_service_ambiguous_in_text"
        else:
            d = None
        return (d, None) if d else (None, "date_of_service_unreadable_in_text")
    for rx, order in ((_DAY_MONTH, "dmy"), (_MONTH_DAY, "mdy")):
        if m := rx.match(v):
            if order == "dmy":
                day, mon, y = int(m.group(1)), _month(m.group(2)), int(m.group(3))
            else:
                mon, day, y = _month(m.group(1)), int(m.group(2)), int(m.group(3))
            d = _make(y, mon, day) if mon else None
            return (d, None) if d else (None, "date_of_service_unreadable_in_text")
    return None, "date_of_service_unreadable_in_text"


def extract_service_date(text: str, today: Optional[date] = None) -> Tuple[Optional[str], List[str]]:
    today = today or date.today()
    found: List[date] = []
    problems: List[str] = []
    for m in _LABEL.finditer(text or ""):
        d, problem = _parse(m.group("val"))
        if problem:
            problems.append(problem)
        elif d > today:
            problems.append("date_of_service_in_future")
        elif d < EARLIEST:
            problems.append("date_of_service_implausible")
        else:
            found.append(d)
    if len(set(found)) > 1:
        return None, ["date_of_service_conflicting_in_text"]
    if found and not problems:
        return found[0].isoformat(), []
    if found and problems:
        return None, ["date_of_service_conflicting_in_text"]
    return None, list(dict.fromkeys(problems))
