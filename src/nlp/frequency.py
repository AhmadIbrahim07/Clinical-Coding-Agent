"""
Medication frequency / schedule parser (A5, BR-004, PROJECT_BRIEF rule 2).

Never defaults: when no frequency is written, parse_frequency() returns None and the
caller flags `missing_frequency` (a missing frequency must NOT become once daily).

Supported:
- dose schedules 1-0-1, 1+0+1, 1-1-1, 0-0-1, 1-1-1-1, ½-0-½ (morning-noon-night[-bedtime])
- intervals q8h, q 8 h, every 8 hours, 8 hourly
- counts "3 times a day", "twice a day", "thrice daily", "2x/day", "once weekly"
- abbreviations OD, QD, BD, BID, TDS, TID, QID, QDS, HS, QHS, STAT
- morning / night / "morning and night"
- PRN / SOS / as needed (optionally with an interval: q6h PRN)
Each result maps to a FHIR R4 Timing (repeat.frequency/period/periodUnit/when) plus
`doses_per_day` for dose arithmetic (None when not computable, e.g. plain PRN).
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

_SLOT = r"(?:\d(?:\.\d+)?|½|1/2)"
_SCHEDULE = re.compile(
    rf"(?<![\d./-])({_SLOT})\s*([-+])\s*({_SLOT})\s*\2\s*({_SLOT})(?:\s*\2\s*({_SLOT}))?(?![\d./-])"
)
_INTERVAL = re.compile(
    r"\b(?:q\.?\s*(\d+)\s*(?:h|hr|hrs|hours?)\b\.?|every\s+(\d+)\s*(?:h|hr|hrs|hours?)\b|(\d+)\s*(?:hourly|hrly)\b)",
    re.IGNORECASE,
)
_COUNT_WORDS = {"once": 1, "one": 1, "twice": 2, "two": 2, "thrice": 3, "three": 3, "four": 4, "five": 5, "six": 6}
_TIMES_PER = re.compile(
    # Requires an explicit count word or "times"/"x" so a duration like "x 5d" is never
    # read as "5 times daily".
    r"\b(?:(\d+)\s*(?:times?|x)|(once|twice|thrice)|(one|two|three|four|five|six)\s+times?)\s*"
    r"(?:a|per|/|in\s+a|each)?\s*(day|daily|d|week|weekly|wk)\b",
    re.IGNORECASE,
)
_ABBREV = re.compile(r"\b(QDS|QID|TDS|TID|BID|BD|QHS|QAM|QPM|OD|QD|HS|STAT|OW)\b", re.IGNORECASE)
_DAILY = re.compile(r"\b(daily|every\s+day|each\s+day|per\s+day|a\s+day|nightly|every\s+night|every\s+morning)\b",
                    re.IGNORECASE)
_BEDTIME = re.compile(r"\b(at\s+bed\s*time|before\s+(?:bed|sleep)|bedtime)\b", re.IGNORECASE)
_MORNING_NIGHT = re.compile(
    r"\b(morning|mane)\s*(?:and|&|/|\+|,)\s*(?:evening|night|nocte|bedtime)\b", re.IGNORECASE)
_MORNING = re.compile(r"\b(?:in\s+the\s+|every\s+|each\s+)?(morning|mane)\b", re.IGNORECASE)
_NIGHT = re.compile(r"\b(?:at\s+|every\s+|each\s+)?(night|nocte)\b", re.IGNORECASE)
_PRN = re.compile(r"\b(PRN|SOS|as\s+needed|as\s+required|when\s+required|if\s+needed|p\.r\.n\.?)\b", re.IGNORECASE)

_STD = {1: "Once daily", 2: "Twice daily", 3: "Three times daily", 4: "Four times daily"}
_ABBREV_MAP: Dict[str, Tuple[Optional[float], str, Dict[str, Any]]] = {
    "OD": (1, "Once daily", {"frequency": 1, "period": 1, "periodUnit": "d"}),
    "QD": (1, "Once daily", {"frequency": 1, "period": 1, "periodUnit": "d"}),
    "BD": (2, "Twice daily", {"frequency": 2, "period": 1, "periodUnit": "d"}),
    "BID": (2, "Twice daily", {"frequency": 2, "period": 1, "periodUnit": "d"}),
    "TDS": (3, "Three times daily", {"frequency": 3, "period": 1, "periodUnit": "d"}),
    "TID": (3, "Three times daily", {"frequency": 3, "period": 1, "periodUnit": "d"}),
    "QID": (4, "Four times daily", {"frequency": 4, "period": 1, "periodUnit": "d"}),
    "QDS": (4, "Four times daily", {"frequency": 4, "period": 1, "periodUnit": "d"}),
    "HS": (1, "At bedtime", {"frequency": 1, "period": 1, "periodUnit": "d", "when": ["HS"]}),
    "QHS": (1, "At bedtime", {"frequency": 1, "period": 1, "periodUnit": "d", "when": ["HS"]}),
    "QAM": (1, "Once daily (morning)", {"frequency": 1, "period": 1, "periodUnit": "d", "when": ["MORN"]}),
    "QPM": (1, "Once daily (evening)", {"frequency": 1, "period": 1, "periodUnit": "d", "when": ["EVE"]}),
    "OW": (1 / 7, "Once weekly", {"frequency": 1, "period": 1, "periodUnit": "wk"}),
    "STAT": (1, "Immediately (single dose)", {"count": 1}),
}


@dataclass
class FrequencyResult:
    raw: str                       # text as written / short code (e.g. "BD", "1-0-1", "q8h")
    standardized: str              # human readable
    doses_per_day: Optional[float] # None when not computable (e.g. PRN without interval)
    timing: Dict[str, Any]         # FHIR Timing.repeat fields
    is_prn: bool = False
    daily_units: Optional[float] = None  # for schedules: total units/day (2-0-1 -> 3)
    spans: List[Tuple[int, int]] = field(default_factory=list)


def _slot_value(s: str) -> float:
    return 0.5 if s in ("½", "1/2") else float(s)


def parse_frequency(text: str) -> Optional[FrequencyResult]:
    prn = _PRN.search(text)
    is_prn = prn is not None
    result: Optional[FrequencyResult] = None

    m = _SCHEDULE.search(text)
    if m:
        slots = [g for g in (m.group(1), m.group(3), m.group(4), m.group(5)) if g is not None]
        values = [_slot_value(s) for s in slots]
        n = sum(1 for v in values if v > 0)
        when_names = ["MORN", "AFT", "NIGHT"] if len(values) == 3 else ["MORN", "AFT", "EVE", "HS"]
        when = [w for w, v in zip(when_names, values) if v > 0]
        raw = m.group(0).replace(" ", "")
        if n == 0:
            result = FrequencyResult(raw, "No doses scheduled (0-0-0)", None, {}, spans=[m.span()])
        else:
            result = FrequencyResult(
                raw=raw,
                standardized=_STD.get(n, f"{n} times daily"),
                doses_per_day=float(n),
                timing={"frequency": n, "period": 1, "periodUnit": "d", "when": when},
                daily_units=sum(values),
                spans=[m.span()],
            )

    if result is None:
        m = _INTERVAL.search(text)
        if m:
            hours = int(next(g for g in m.groups() if g))
            if hours > 0:
                result = FrequencyResult(
                    raw=f"q{hours}h",
                    standardized=f"Every {hours} hours",
                    doses_per_day=24.0 / hours,
                    timing={"frequency": 1, "period": hours, "periodUnit": "h"},
                    spans=[m.span()],
                )

    if result is None:
        m = _TIMES_PER.search(text)
        if m:
            cnt_raw = (m.group(1) or m.group(2) or m.group(3)).lower()
            cnt = _COUNT_WORDS.get(cnt_raw) or int(cnt_raw)
            weekly = m.group(4).lower() in ("week", "weekly", "wk")
            if weekly:
                result = FrequencyResult(m.group(0), f"{cnt} time(s) weekly", cnt / 7.0,
                                         {"frequency": cnt, "period": 1, "periodUnit": "wk"}, spans=[m.span()])
            else:
                result = FrequencyResult(m.group(0), _STD.get(cnt, f"{cnt} times daily"), float(cnt),
                                         {"frequency": cnt, "period": 1, "periodUnit": "d"}, spans=[m.span()])

    if result is None:
        m = _ABBREV.search(text)
        if m:
            code = m.group(1).upper()
            dpd, std, timing = _ABBREV_MAP[code]
            result = FrequencyResult(code, std, dpd, dict(timing), spans=[m.span()])

    if result is None:
        m = _MORNING_NIGHT.search(text)
        if m:
            result = FrequencyResult(m.group(0), "Twice daily (morning and night)", 2.0,
                                     {"frequency": 2, "period": 1, "periodUnit": "d", "when": ["MORN", "NIGHT"]},
                                     spans=[m.span()])

    if result is None:
        m = _BEDTIME.search(text)
        if m:
            result = FrequencyResult("HS", "At bedtime", 1.0,
                                     {"frequency": 1, "period": 1, "periodUnit": "d", "when": ["HS"]}, spans=[m.span()])

    if result is None:
        m = _DAILY.search(text)
        if m:
            word = m.group(1).lower()
            when = ["NIGHT"] if "night" in word else (["MORN"] if "morning" in word else None)
            timing = {"frequency": 1, "period": 1, "periodUnit": "d"}
            if when:
                timing["when"] = when
            result = FrequencyResult(m.group(0), "Once daily", 1.0, timing, spans=[m.span()])

    if result is None:
        mm, mn = _MORNING.search(text), _NIGHT.search(text)
        if mm or mn:
            m = mm or mn
            when = "MORN" if mm else "NIGHT"
            result = FrequencyResult(m.group(0), f"Once daily ({'morning' if mm else 'night'})", 1.0,
                                     {"frequency": 1, "period": 1, "periodUnit": "d", "when": [when]},
                                     spans=[m.span()])

    if is_prn:
        if result is None:
            return FrequencyResult(prn.group(0).upper(), "As needed (PRN)", None, {}, is_prn=True,
                                   spans=[prn.span()])
        result.is_prn = True
        result.standardized = f"{result.standardized}, as needed (PRN)"
        result.spans.append(prn.span())
    return result


def to_fhir_timing(freq: Optional[FrequencyResult]) -> Optional[Dict[str, Any]]:
    if freq is None:
        return None
    timing: Dict[str, Any] = {"code": {"text": freq.standardized}}
    if freq.timing:
        timing["repeat"] = dict(freq.timing)
    return timing
