"""
Laboratory values from note text (Phase 2; docs/adr/0007-lab-aware-safety.md).

    labs = extract_labs(text)          # every value found, usable or not
    current = select_values(labs)      # one value per analyte for the safety checks

Labels, units and plausibility ranges are data (data/knowledge/lab_analytes.json). Deterministic; nothing is guessed:
- a value is read only next to a label, matched on word boundaries; a dose ("KCl 600 mg"), a duration ("repeat K 5
  days"), a target ("INR 2-3", "target INR 2.5"), a condition ("if K > 5.5") or another specimen ("urine sodium") is
  not a result;
- a value outside every plausible range is kept, flagged `implausible` and not used;
- without a unit (user decision D1): used only when exactly ONE unit is physiologically plausible, flagged
  `unit_inferred`; when two are, flagged `unit_unclear` and not used. LAB_UNIT_INFERENCE=false never infers.
- several different values: flagged `conflicting_values`; the more dangerous one is used.

The text must already be free of instruction-like content (src/nlp/injection.py), as for every other extractor.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Tuple

from src.config import settings
from src.schemas.canonical import EvidenceSpan, LabValue

PREGNANCY_TEST = "pregnancy_test"

# Same-length replacements, so offsets in the folded text are offsets in the document.
_FOLD = str.maketrans({"μ": "u", "µ": "u", "×": "x", "·": ".", "–": "-", "—": "-", "−": "-", "⁹": "9", "⁶": "6", "³": "3",
                       "²": "2", "\u00a0": " ", "\t": " ", "≤": "<", "≥": ">", "→": ">"})

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
# A number that is a result: not the start of a range ("2-3"), a date or fraction ("12/11"), or a decimal comma ("5,4").
_VALUE = re.compile(rf"(?P<cmp>[<>]=?)?\s*(?P<val>{_NUM})(?![\d])(?!\.\d)(?!,\d)(?!\s*-\s*\d)(?!\s*/\s*\d)")
_SEP = re.compile(
    r"\s*(?:\((?P<paren>[^()\n]{0,30})\)\s*)?"
    r"(?:(?:levels?|values?|results?|reading|today|now|currently|on\s+admission|is|was|were|of|at|came\s+back(?:\s+(?:at|as))?|"
    r"elevated|raised|high|low|increased|decreased|reduced|=|:|-|~|\|)\s*){0,4}", re.I)
_LAB_FLAG = re.compile(r"\s*\|?\s*(?:\((?:HH?|LL?|high|low)\)|(?:HH?|LL?)(?=[\s,;.|)]|$)|\*{1,2})")
# What follows a number that is a dose, an amount, a duration or a multiple, not a result.
_NOT_A_RESULT = re.compile(
    r"\s*(?:(?:mg|mcg|ug|g|gm|ml|l|meq|mmol|iu|units?|tabs?|tablets?|caps?|capsules?|sachets?|amp\w*|vials?|drops?|puffs?|"
    r"doses?|bags?)\b(?!\s*/\s*(?:d?l|dl|100\s*ml|min|mol|cumm|mm3|ul)\b)|(?-i:h|hr|hrs|d|y|yo)\b|"
    r"(?:hours?|days?|weeks?|wks?|months?|mths?|years?|yrs?|times|fold|am|pm|students?|or\s+(?:more|less|above|below))\b|"
    r"x\s*(?:/\s*)?(?:\d|uln|the)|(?:od|bd|tds|qid|bid|tid|hs|prn|stat|sos|daily|once|twice|nocte)\b)", re.I)
_ANY_LAB_UNIT = re.compile(r"\s*\|?\s*(?P<u>%|[a-z][a-z0-9^*.]{0,9}\s*/\s*[a-z0-9^.]{1,10}|x\s*10\s*[\^*]?\s*\d+\s*/\s*[a-z0-9]+|/\s*(?:ul|mm3|cumm)|"
                           r"ng|pg|kat|msec|sec)(?![a-z0-9])", re.I)
_REF = re.compile(r"\s*[|,;]?\s*(?P<open>[(\[|]?)\s*(?:(?P<kw>ref(?:erence)?|normal|nr|rr|range)\.?\s*(?:range|interval)?\s*[:=]?\s*)?"
                  r"(?:(?P<lo>\d+(?:\.\d+)?)\s*-\s*(?P<hi>\d+(?:\.\d+)?)|(?P<only><=?\s*\d+(?:\.\d+)?))(?!\d)(?!\.\d)")
_TREND = re.compile(rf"\s*,?\s*(?:-+>|>|to|now|then|and\s+now)\s*(?P<val>{_NUM})(?![\d,/])(?!\.\d)(?!\s*-\s*\d)", re.I)

# Text just before a label that makes the number a target, a threshold, or another specimen's value.
_TARGET_BEFORE = re.compile(r"(?i)\b(?:target(?:ed)?|goal|aim(?:ing)?(?:\s+for)?|keep(?:ing)?|maintain(?:ing)?|desired|if|when|until|"
                            r"unless|once)\s*:?\s*(?:the\s+|an?\s+|serum\s+|your\s+)*$")
_THRESHOLD_BEFORE = re.compile(r"(?i)\b(?:for|at|with|where|should)\s*(?:the\s+|an?\s+|serum\s+)*$")
_SPECIMEN_BEFORE = re.compile(r"(?i)\b(?:urin\w+|24\s*h\w*|csf|spot|stool|pleural|ascitic|peritoneal|dialysate|sweat|fluid|"
                              r"(?:micro)?albumin|protein|bun|urea|u?acr|u?pcr|phosph\w+)[\s:/\-]*$")
_PREVIOUS_BEFORE = re.compile(r"(?i)\b(?:previous(?:ly)?|prior|old|earlier|baseline|past)\s+(?:serum\s+|labs?\s*:?\s*)?$")
_WORD_BEFORE = re.compile(r"([A-Za-z][A-Za-z\-]{2,})\s*$")
# "Cr" is also "controlled release": after another word it is a lab only when that word can introduce a result.
_LAB_LEAD = frozenset("labs lab bloods blood serum plasma investigations tests results result repeat with and showed shows "
                      "today admission his her latest recent current renal rfts rft uecs ues kft reveals revealed including "
                      "high low raised elevated normal abnormal previous prior baseline".split())
# Words that may surround results on a line that is nothing but results.
_RESULT_WORDS = _LAB_LEAD | frozenset("ref reference range on at was is of level levels value values now the from lft lfts cbc rbs "
                                      "random fasting urine done report reported dated".split())


def _norm(s: str) -> str:
    return re.sub(r"[\s.]+", "", s.lower().translate(_FOLD))


def _unit_regex(alias: str) -> str:
    out = ""
    for ch in alias.lower().replace(" ", ""):
        if ch == "/":
            out += r"\s*/\s*"
        elif ch == "^":
            out += r"\s*[\^*]?\s*"
        elif ch == "x":
            out += r"x\s*"
        else:
            out += re.escape(ch)
    return out


class _Lexicon:
    def __init__(self, cfg: dict):
        self.analytes: Dict[str, dict] = cfg["analytes"]
        self.pregnancy = cfg["pregnancy_test"]
        self.by_label: Dict[str, Tuple[str, Optional[str]]] = {}
        self.exact: Dict[str, str] = {}
        labels = []
        for name, a in self.analytes.items():
            for lb in a["labels"]:
                self.by_label[_norm(lb)] = (name, None)
                labels.append(lb)
            for ctx, more in a.get("contexts", {}).items():
                for lb in more:
                    self.by_label[_norm(lb)] = (name, ctx)
                    labels.append(lb)
            for lb in a.get("case_sensitive", []):
                self.exact[_norm(lb)] = lb
        self.label = re.compile(self._alternation(labels), re.I)
        self.preg_label = re.compile(self._alternation(self.pregnancy["labels"]), re.I)
        pos, neg = (self._words(self.pregnancy[k]) for k in ("positive", "negative"))
        sep = r"[\s:=|\-]*(?:(?:is|was|came\s+back|result|today|repeat)\s*:?\s*){0,3}"
        self.preg_after = re.compile(rf"{sep}(?:(?P<neg>{neg})|(?P<pos>{pos}))(?![A-Za-z])", re.I)
        self.preg_before = re.compile(rf"(?<![A-Za-z])(?:(?P<neg>{neg})|(?P<pos>{pos}))\s+(?:urine\s+|serum\s+)?$", re.I)
        self.units = {}
        for name, a in self.analytes.items():
            alts = sorted(((al, u["unit"]) for u in a["units"] for al in u["aliases"]), key=lambda x: -len(x[0]))
            self.units[name] = [(re.compile(rf"\s*\|?\s*(?:{_unit_regex(al)})(?![A-Za-z0-9])", re.I), unit) for al, unit in alts]
        self.pairs = []
        for a, b in cfg["pairs"]:
            self.pairs.append((a, b, re.compile(
                rf"(?P<la>{self._alternation(self.analytes[a]['labels'])})\s*/\s*(?P<lb>{self._alternation(self.analytes[b]['labels'])})"
                rf"[\s:=|\-]*(?P<va>{_NUM})\s*/\s*(?P<vb>{_NUM})(?![\d/])(?!\.\d)", re.I)))

    @staticmethod
    def _alternation(labels: Sequence[str]) -> str:
        parts = []
        for lb in sorted(set(labels), key=len, reverse=True):
            parts.append(r"[\s.]*".join(re.escape(p) for p in re.split(r"[\s.]+", lb.translate(_FOLD)) if p))
        return r"(?<![A-Za-z0-9])(?<![A-Za-z]-)(?:" + "|".join(parts) + r")(?![A-Za-z])"

    @staticmethod
    def _words(words: Sequence[str]) -> str:
        return "|".join(r"[\s-]*".join(re.escape(p) for p in re.split(r"[\s-]+", w) if p) if not w.startswith(("+", "-"))
                        else re.escape(w) for w in sorted(words, key=len, reverse=True))


@lru_cache(maxsize=1)
def lexicon() -> _Lexicon:
    return _Lexicon(json.loads((settings.KNOWLEDGE_DIR / "lab_analytes.json").read_text(encoding="utf-8")))


def _canonical(units: Sequence[dict], unit: str, value: float) -> float:
    u = next(x for x in units if x["unit"] == unit)
    return round(value * u.get("factor", 1) + u.get("offset", 0), 2)


def _resolve(cfg: dict, raw: float, unit: Optional[str]) -> Tuple[Optional[float], str, Optional[str], List[str]]:
    """(canonical value or None, unit source, unit the number was read in, flags)."""
    units = cfg["units"]
    holds = lambda u: u["plausible"][0] <= raw <= u["plausible"][1]
    if unit is not None:
        u = next(x for x in units if x["unit"] == unit)
        return (_canonical(units, unit, raw), "documented", unit, []) if holds(u) else (None, "documented", unit, ["implausible"])
    choices = [u for u in units if u.get("infer", True)]
    fits = [u for u in choices if holds(u)]
    if not fits:
        return None, "missing", None, ["implausible"]
    if len(choices) == 1:                       # no unit choice to make (K+, Na+, INR, ALT/AST, eGFR)
        return _canonical(units, fits[0]["unit"], raw), "not_needed", fits[0]["unit"], []
    if len(fits) == 1 and settings.LAB_UNIT_INFERENCE:
        return _canonical(units, fits[0]["unit"], raw), "inferred", fits[0]["unit"], ["unit_inferred"]
    return None, "missing", None, ["unit_unclear"]


def extract_labs(text: str) -> List[LabValue]:
    out: List[LabValue] = []
    pos = 0
    for raw_line in text.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        if any(c.isdigit() for c in line) or lexicon().preg_label.search(line.translate(_FOLD)):
            _read_line(line, pos, out)
        pos += len(raw_line)
    return out


def _read_line(line: str, base: int, out: List[LabValue]) -> None:
    lx = lexicon()
    s = line.translate(_FOLD)
    taken: List[Tuple[int, int]] = []

    def add(analyte, start, end, raw_text, value, **kw):
        cfg = lx.analytes.get(analyte) or lx.pregnancy
        taken.append((start, end))
        out.append(LabValue(analyte=analyte, display=cfg["display"], raw_value=raw_text, value=value,
                            unit=cfg.get("unit") or None, evidence=EvidenceSpan(page=1, start=base + start, end=base + end,
                                                                                 text=line[start:end]), **kw))

    for a, b, rx in lx.pairs:
        for m in rx.finditer(s):
            if any(m.start() < e and st < m.end() for st, e in taken) or not _context_ok(s, m.start(), a, m.group("la"), None):
                continue
            unit, end = _unit_after(lx, a, s, m.end())
            for an, grp in ((a, "va"), (b, "vb")):
                num = float(m.group(grp).replace(",", ""))
                value, source, read_as, flags = _resolve(lx.analytes[an], num, unit)
                add(an, m.start(), end, m.group(grp), value, used=value is not None, unit_source=source, unit_read_as=read_as,
                    flags=flags)

    for m in lx.label.finditer(s):
        if any(m.start() < e and st < m.end() for st, e in taken):
            continue
        key = _norm(m.group())
        if key not in lx.by_label or (key in lx.exact and re.sub(r"[\s.]", "", m.group()) != lx.exact[key]):
            continue
        analyte, ctx = lx.by_label[key]
        cfg = lx.analytes[analyte]
        glued = m.end() < len(s) and s[m.end()].isdigit() and not m.group().endswith("+")
        sep = _SEP.match(s, m.end())
        v = _VALUE.match(s, sep.end() if sep else m.end())
        if not v or (glued and "." not in v.group("val")):         # "Cr1.8" is a value, "K2" and "Na130" are not certain
            continue
        if sep and sep.group("paren") and re.search(r"(?i)\b(?:target|goal)\b", sep.group("paren")) is None \
                and re.search(r"(?i)\b(?:urin\w+|ratio)\b", sep.group("paren")):
            continue
        if not _context_ok(s, m.start(), analyte, m.group(), v.group("cmp")):
            continue
        end = v.end()
        fl = _LAB_FLAG.match(s, end)
        if fl:
            end = fl.end()
        unit, after = _unit_after(lx, analyte, s, end)
        flags: List[str] = []
        if unit is None and unit != "":
            if any(re.match(r"\s*" + re.escape(u), s[end:]) for u in cfg.get("reject_units", [])) or _NOT_A_RESULT.match(s, end):
                continue
            other = _ANY_LAB_UNIT.match(s, end)
            if other and not lx.label.match(s, other.start("u")):
                after, flags = other.end(), ["unit_not_recognised"]
        end = after
        fl = _LAB_FLAG.match(s, end)
        if fl:
            end = fl.end()
        num = float(v.group("val").replace(",", ""))
        if flags:
            value, source, read_as = None, "not_recognised", None
        else:
            value, source, read_as, flags = _resolve(cfg, num, unit)
        lo = hi = None
        r = _REF.match(s, end)
        if r and (r.group("open") or r.group("kw") or unit is not None):
            lo = float(r.group("lo")) if r.group("lo") else None
            hi = float(r.group("hi") or re.sub(r"[<=\s]", "", r.group("only")))
            if lo is not None and lo >= hi:
                lo = hi = None
            else:
                end = r.end()
                _, end = _unit_after(lx, analyte, s, end)
                close = re.match(r"\s*[)\]]", s[end:])
                end += close.end() if close else 0
        if value is not None and unit is not None and read_as != cfg["unit"]:     # a range in another unit
            lo, hi = (None if x is None else _canonical(cfg["units"], read_as, x) for x in (lo, hi))
        if _PREVIOUS_BEFORE.search(s[:m.start()]):
            flags = flags + ["previous"]
        # "K 6.0 -> 4.8", "K 6.0 now 4.8": both numbers are kept, the first one marked as the earlier value.
        t = _TREND.match(s, end)
        second = float(t.group("val").replace(",", "")) if t and not _NOT_A_RESULT.match(s, t.end()) else None
        common = dict(comparator=(v.group("cmp") or "")[:1] or None, ref_low=lo, ref_high=hi, context=ctx)
        add(analyte, m.start(), end, v.group("val"), value, used=value is not None, unit_source=source, unit_read_as=read_as,
            flags=flags + (["trend_first"] if second is not None else []), **common)
        if second is not None:
            unit2, end2 = _unit_after(lx, analyte, s, t.end())
            val2, src2, read2, fl2 = _resolve(cfg, second, unit2 or unit)
            add(analyte, t.start("val"), end2, t.group("val"), val2, used=val2 is not None, unit_source=src2,
                unit_read_as=read2, flags=fl2, context=ctx)

    for m in lx.preg_label.finditer(s):
        if any(m.start() < e and st < m.end() for st, e in taken):
            continue
        r = lx.preg_after.match(s, m.end())
        b = lx.preg_before.search(s[:m.start()])
        hit = r or b
        if hit:
            start, end = (m.start(), r.end()) if r else (b.start(), m.end())
            positive = hit.group("pos") is not None
            add(PREGNANCY_TEST, start, end, "positive" if positive else "negative", 1.0 if positive else 0.0, used=True,
                unit_source="not_needed")
            continue
        sep = _SEP.match(s, m.end())
        v = _VALUE.match(s, sep.end() if sep else m.end())
        if v and "hcg" in m.group().lower():                       # a quantitative hCG needs a gestation-aware reading
            u = _ANY_LAB_UNIT.match(s, v.end())
            add(PREGNANCY_TEST, m.start(), u.end() if u else v.end(), v.group("val"), None, used=False,
                unit_source="missing", flags=["not_interpreted"])


def _unit_after(lx: _Lexicon, analyte: str, s: str, end: int) -> Tuple[Optional[str], int]:
    for rx, unit in lx.units[analyte]:
        m = rx.match(s, end)
        if m:
            return unit, m.end()
    return None, end


def _context_ok(s: str, start: int, analyte: str, label: str, comparator: Optional[str]) -> bool:
    before = s[max(0, start - 60):start]
    rej = lexicon().analytes[analyte].get("reject_before")
    if rej and re.search(rf"(?i)\b{rej}\s*\(?$", before):
        return False
    if _TARGET_BEFORE.search(before) or _SPECIMEN_BEFORE.search(before) or (comparator and _THRESHOLD_BEFORE.search(before)):
        return False
    w = _WORD_BEFORE.search(before)
    if w and _norm(label) in ("cr", "k", "na"):
        word = w.group(1).lower()
        if word not in _LAB_LEAD and not re.search(r"(?i)(?:/\s*|m)(?:l|dl|ul|mol|min)$|%$", before.rstrip()):
            return False                        # "Paroxetine CR 12.5", "Grade K 5"
    return True


# ------------------------------------------------------------------ choosing one value per analyte
def select_values(labs: Sequence[LabValue]) -> Dict[str, LabValue]:
    """The value the safety checks use, per analyte: current values before ones marked previous (or the first number of
    a trend); of different current values the more dangerous one, with every one of them flagged."""
    out: Dict[str, LabValue] = {}
    by: Dict[str, List[LabValue]] = {}
    for x in labs:
        if x.used and x.value is not None:
            by.setdefault(x.analyte, []).append(x)
    for analyte, xs in by.items():
        now = [x for x in xs if not {"previous", "trend_first"} & set(x.flags)] or xs
        cfg = lexicon().analytes.get(analyte)
        danger_low = cfg is not None and cfg["danger"] == "low"
        pick = (min if danger_low else max)(now, key=lambda x: x.value)
        contexts = {x.context for x in now}
        if len(contexts) == 1 and any(abs(x.value - pick.value) > 0.02 * max(abs(pick.value), 0.1) for x in now):
            for x in now:
                if "conflicting_values" not in x.flags:
                    x.flags.append("conflicting_values")
        out[analyte] = pick
    return out


def labs_to_vitals(labs: Sequence[LabValue], vitals: Dict[str, object]) -> None:
    """Writes the value each analyte's rules use into the vitals_labs fields. Creatinine keeps the number and unit it was
    written in (CKD-EPI and FHIR convert it); HbA1c is on the NGSP % scale only (RB-11)."""
    current = select_values(labs)
    for name, x in current.items():
        if name == "creatinine":
            vitals["creatinine"] = float(x.raw_value.replace(",", ""))
            vitals["creatinine_unit"] = "umol/l" if x.unit_read_as == "umol/L" else "mg/dl"
        elif name == PREGNANCY_TEST:
            vitals[name] = "positive" if x.value else "negative"
        else:
            vitals[name] = round(x.value, 1) if name == "hba1c" else x.value
        if name == "hba1c" and x.unit_read_as == "mmol/mol":
            vitals["hba1c_ifcc_mmol_mol"] = float(x.raw_value)
        if x.comparator and name in ("egfr", "crcl"):
            vitals[f"{name}_comparator"] = x.comparator
        if x.unit_source == "inferred":
            vitals.setdefault("units_inferred", []).append(name)
    conflicts = sorted(n for n, x in current.items() if "conflicting_values" in x.flags)
    if conflicts:
        vitals["conflicting_values"] = conflicts


def _line_bounds(text: str):
    pos = 0
    for raw in text.splitlines(keepends=True):
        body = raw.rstrip("\r\n")
        if body.strip():
            lead = len(body) - len(body.lstrip())
            yield pos + lead, pos + lead + len(body.strip())
        pos += len(raw)


def _by_line(text: str, labs: Sequence[LabValue]):
    """((line start, line end), its lab values) for every line that has any; both are in document order."""
    order = sorted(labs, key=lambda x: x.evidence.start)
    i = 0
    if not order:
        return
    for s, e in _line_bounds(text):
        got = []
        while i < len(order) and order[i].evidence.start < e:
            if order[i].evidence.end > s:
                got.append(order[i])
            i += 1
        if got:
            yield (s, e), got
        if i >= len(order):
            return


def _outside(text: str, span: Tuple[int, int], xs: Sequence[LabValue]) -> str:
    chars = list(text[span[0]:span[1]])
    for x in xs:
        for k in range(max(0, x.evidence.start - span[0]), min(len(chars), x.evidence.end - span[0])):
            chars[k] = "\n" if k == x.evidence.start - span[0] else " "
    return "".join(chars)


def lab_only_lines(text: str, labs: Sequence[LabValue]) -> List[Tuple[int, int]]:
    """Lines that hold lab values and nothing else a reader must interpret. They are never a diagnosis or a drug."""
    out = []
    for span, xs in _by_line(text, labs):
        words = re.findall(r"[^\W\d_]+", _outside(text, span, xs))
        if all(w.lower() in _RESULT_WORDS for w in words):
            out.append(span)
    return out


def unread_fragments(text: str, labs: Sequence[LabValue]) -> List[Tuple[int, int]]:
    """Lines with a value that was read AND another result-like item that was not ("K 5.4, Mg 0.5"): the line is not
    fully interpreted, so it must stay flagged."""
    from src.nlp.line_accounting import is_lab_like
    out = []
    for span, xs in _by_line(text, labs):
        rest = _outside(text, span, xs)
        if any(is_lab_like(f.strip(" .")) for f in re.split(r"[,;|\n]", rest) if f.strip(" .")):
            out.append(span)
    return out
