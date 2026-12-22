"""
Clinical Named Entity Recognition (NER) & Relation Extractor
Complies with FSD §3.4 (Module M4) and BRD §8.1 (BR-004, BR-006).
Extracts diagnoses, medications, allergies, symptoms, vitals, labs, investigations, and advice with assertion detection.
"""

import json
import re
import unicodedata
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path
from typing import List, Dict, Any, Tuple
from src.schemas.canonical import (
    TextEntity, EntityType, AssertionType, EvidenceSpan, CodedDiagnosis, NormalizedMedication
)
from src.nlp.preprocessor import TextPreprocessor, expand_condition_abbreviations
from src.nlp.assertion import AssertionDetector, trailing_cue
from src.nlp.med_parser import MedicationParser
from src.nlp.compound import Part, split_compound
from src.nlp.allergy import AllergyExtractor, is_status_line as is_allergy_status_line
from src.nlp.labs import PREGNANCY_TEST, extract_labs, lab_only_lines, select_values, unread_fragments
from src.nlp.line_accounting import account_lines, is_lab_like, is_identifier, lab_line_reason
from src.nlp.document_checks import other_scripts
from src.nlp.text_utils import DATE_LINE, DX_LEAD_IN, PAGE_MARKER
from src.nlp.injection import neutralize_with_taint
from src.nlp.sentence_ner import (
    PhraseMatcher, sentences, norm_phrase, has_med_context, negated_before, NON_DRUG_NAMES, FORM_WORDS, STRENGTH,
    GENERIC_HEADS,
)
from src.config import settings
from src.nlp.text_utils import strip_list_marker
from src.terminology.loader import get_icd_catalog, get_rxnorm_catalog


_MATCHER_CACHE: Dict[Any, PhraseMatcher] = {}


# Trailing symbols after a list item ("Renal colic -", "CKD stage 4 :)", emoji) are not part of it.
_TRAILING_JUNK = re.compile(r"[^\w)\]]+$")
# RB-26: a lab VALUE has a decimal point or a unit ("INR 1.1", "Na+ 140 mmol/L"); "CKD4" has neither.
_LAB_VALUE = re.compile(r"\d\.\d|\d\s*(?:%|[A-Za-zµ]+\s*/|x\s*10|m?mol|mEq|[mµnp]?g/|U/L|IU/L|mL/min)", re.IGNORECASE)
# Header lines about the patient, never diagnoses: "86Y", "F", "Gender: M", "Not pregnant", "G2P1".
_PATIENT_LINE = re.compile(
    r"(?i)^\s*(?:\d{1,3}\s*(?:y|yo|y/o|yrs?|years?)\b|(?:fe)?male\b|[mf]\b|(?:not\s+|non[-\s]?)?pregnant\b|"
    r"lmp\b|g\d+\s*p\d+|(?:age|gender|sex|dob|name|weight|wt|height|ht)\b(?!-))")   # not "Age-related ..."

# Advice / instruction lines are not diagnoses (RB-22): leads and status cells from data/nlp/advice_leads.json.
@lru_cache(maxsize=1)
def _advice_patterns():
    cfg = json.loads((Path(settings.DATA_DIR) / "nlp" / "advice_leads.json").read_text(encoding="utf-8"))

    def alt(phrases):
        parts = sorted((re.escape(x.lower()).replace(r"\ ", r"[\s-]+") for x in phrases), key=len, reverse=True)
        return "(?:" + "|".join(parts) + ")"
    lead = re.compile(r"(?i)^" + alt(cfg["leads"]) + r"(?![A-Za-z0-9])")
    status = re.compile(r"(?i)^" + alt(cfg["status_cells"]) + r"[\s.!]*$")
    return lead, status


def _alt(phrases) -> str:
    parts = sorted((re.escape(x.lower()).replace(r"\ ", r"[\s-]+") for x in phrases), key=len, reverse=True)
    return "(?:" + "|".join(parts) + ")"


# Review-of-systems statements are not diagnoses (RB-24): data/nlp/ros_statements.json.
@lru_cache(maxsize=1)
def _ros_patterns():
    cfg = json.loads((Path(settings.DATA_DIR) / "nlp" / "ros_statements.json").read_text(encoding="utf-8"))
    lead = re.compile(r"(?i)^" + _alt(cfg["leads"]) + r"(?![A-Za-z0-9])\s*[:\-–—]?\s*")
    split = re.compile(r"(?i);|\.(?!\d)|\b(?:otherwise|except(?:\s+for)?|but(?:\s+for)?)\b")
    positive = re.compile(r"(?i)^" + _alt(cfg["positive_markers"]) + r"(?![A-Za-z0-9])\s*[:\-]?\s*")
    negative = frozenset(" ".join(x.lower().split()) for x in cfg["negative_statements"])
    filler = frozenset(x.lower() for x in cfg["filler_words"])
    return lead, split, positive, negative, filler


def ros_fragments(text: str, start: int, end: int, content: str):
    """RB-24. None if the line is not a review-of-systems statement; otherwise the (start, end) spans in
    `text` of the findings it reports (empty for "ROS negative" / "Review of systems otherwise
    unremarkable"). The physical line is tested too, so a lead eaten by a heading pattern
    ("Systemic review: NAD") is still seen."""
    lead, split, positive, negative, filler = _ros_patterns()
    cands = [(start, content)]
    line_start = text.rfind("\n", 0, start) + 1
    if line_start < start:
        cands.append((line_start, text[line_start:end]))
    for base, s in cands:
        c = strip_list_marker(s)
        if not c:
            continue
        m = lead.match(c)
        if not m:
            continue
        rest_base = base + s.find(c) + m.end()
        if base != start and rest_base < start:
            continue                      # physical line: only when the ROS lead IS the stripped heading
        rest = c[m.end():]
        frags, pos = [], 0
        bounds = [(x.start(), x.end()) for x in split.finditer(rest)] + [(len(rest), len(rest))]
        for b0, b1 in bounds:
            seg_start, seg = pos, rest[pos:b0]
            pos = b1
            core = seg.strip(" \t,:-")
            if not core:
                continue
            cs = seg_start + seg.find(core)                    # offset of core in `rest`
            p = positive.match(core)
            if p:                                              # "positive for cough" -> "cough"
                tail = core[p.end():]
                finding = tail.strip(" \t,:-")
                if finding:
                    frags.append((rest_base + cs + p.end() + tail.find(finding), finding))
                continue
            words = re.findall(r"[a-z0-9+\-]+", core.lower())
            while words and words[0] in filler:
                words.pop(0)
            while words and words[-1] in filler:
                words.pop()
            if not words or " ".join(words) in negative:      # "all other systems negative"
                continue
            frags.append((rest_base + cs, core))               # read as written ("negative for X" -> absent)
        return [(s0, s0 + len(f)) for s0, f in frags]
    return None


def _strip_format(s: str) -> str:
    """Drop trailing whitespace and invisible format characters (zero-width space, BOM): they are not text."""
    s = s.rstrip()
    while s and (s[-1].isspace() or unicodedata.category(s[-1]) == "Cf"):
        s = s[:-1]
    return s


# Rule flag on content read from a line that also held injected text (RB-15).
TAINT_FLAG = "from_line_with_injected_text"

# RB-49: separators that coordinate items of one list ("A and B", "A or B", "A/B"); and words that make a list item
# explicitly present, so a cue from another item never covers it ("No fever and has cough").
_COORDINATION = ("and", "or", "nor", "and/or", "/")
_PRESENCE_LEAD = re.compile(r"(?i)^(?:has|have|reports?|complains?\s+of|c/o|presents?\s+with|positive\s+for|"
                            r"but|however|now\s+has|currently|also\s+has|with\s+new)\b")
# RB-51: words that only describe a drug or a change to it ("Metformin stopped", "Warfarin therapy"): a line of drug
# names and these words is a medication line, never a diagnosis.
_MED_ONLY_WORDS = frozenset({
    "plus", "with", "the", "stopped", "stop", "discontinued", "held", "hold", "withheld", "ceased", "paused",
    "restarted", "resumed", "switched", "changed", "increased", "decreased", "reduced", "tapered", "titrated",
    "dose", "only", "prn", "regular", "long", "term", "current", "previous", "maintenance"})


class ClinicalNER:
    def __init__(self):
        self.preprocessor = TextPreprocessor()
        self.assertion_detector = AssertionDetector()
        self.med_parser = MedicationParser()
        self.allergy_extractor = AllergyExtractor(is_allergen=self._is_allergen)
        self.icd_catalog = get_icd_catalog()
        self.rx_catalog = get_rxnorm_catalog()

    # Drug classes and common non-drug allergens. Used only to decide whether a line under an empty
    # "Allergies:" heading (or "Allergies X" without a colon) is an allergen, never to raise alerts.
    _ALLERGEN_CLASSES = frozenset(
        "penicillin penicillins cephalosporin cephalosporins sulfa sulpha sulfonamide sulfonamides nsaid nsaids "
        "aspirin opioid opioids opiate opiates codeine morphine latex iodine contrast shellfish seafood peanut "
        "peanuts nut nuts egg eggs milk dairy soy wheat gluten fish bee bees wasp pollen dust mold mould "
        "adhesive nickel macrolide macrolides quinolone quinolones fluoroquinolone fluoroquinolones "
        "tetracycline tetracyclines aminoglycoside aminoglycosides statin statins".split())

    def _is_allergen(self, substance: str) -> bool:
        s = substance.strip().lower()
        if not s or re.search(r"\d", s) or FORM_WORDS.search(s):
            return False                      # a dose or dose form: a prescription line, not an allergen
        words = re.findall(r"[a-z][a-z\-]+", s)
        if not words or len(words) > 4:
            return False
        if any(w in self._ALLERGEN_CLASSES for w in words):
            return True
        try:
            if self.rx_catalog.lookup_exact(s) or any(m.kind == "drug" for m in self.matcher.find(s, 0)):
                return True
            if len(words) == 1 and len(words[0]) >= 5:
                return any(len(c["matched_text"]) >= 0.75 * len(words[0]) and len(words[0]) >= 0.75 * len(c["matched_text"])
                           for c in self.rx_catalog.fuzzy_candidates(words[0], limit=3, min_score=85))
        except Exception:
            return False
        return False

    # A drug-like line: starts with a dose form ("Tab Zorbotam 10 mg"), or a word + strength + frequency
    # ("Zorbotam 10 mg BD"). Concentrations ("0.6 mg/dL") are lab values, not strengths.
    _STRENGTH_NOT_CONC = re.compile(r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|gm|ml|iu|units?)\b(?!\s*/\s*(?:dl|l)\b)", re.I)

    def _drug_like_line(self, line: str) -> bool:
        from src.nlp.frequency import parse_frequency
        s = line.strip()
        if re.match(r"(?i)(?:tab|tabs|tablet|cap|caps|capsule|syp|syrup|inj|injection|susp|suspension)\b\.?\s+[A-Za-z]", s):
            return True
        m = re.match(r"([A-Za-z][A-Za-z\-]{2,})", s)
        if not m or m.group(1).lower() in self._ADVICE_WORDS:
            return False
        return bool(self._STRENGTH_NOT_CONC.search(s)) and parse_frequency(s) is not None

    def _diagnoses_from_line(self, text: str, line: str, base: int) -> List[CodedDiagnosis]:
        """
        Split a diagnosis line into parts and assert each part with its own scope.
        - A part with its own trigger uses it ("no diabetes" -> absent).
        - A fragment that is only a trailing status cue, or a modifier with one ("resolved", "typical to be
          excluded"), is not a part: it joins the part before it, so the cue covers the whole diagnosis (RB-48/49).
        - A part without a trigger that continues a list after ",", "/", "and", "or", "nor" inherits the
          previous part's non-present assertion (NegEx list scope; "denies X and Y", user decision 2026-12-18,
          which replaces the 2026-12-09 rule that "and" ended the scope) and is flagged
          assertion_inherited_from_list. A part led by an explicit presence word ("has cough") does not inherit.
        - A part that ENDS with a not-present cue passes it back to the parts coordinated with it ("A and B to be
          excluded", "A, B or C ruled out"): back over "and" / "or" / "/", then over the commas of the same list.
          A comma before the cue's own part ends that scope ("Fever and cough, pneumonia ruled out").
        """
        from src.coding.plausibility import is_side_cell
        rows = []                                         # [part, PhraseAssertion, assertion, trigger, flags]
        prev_assertion: AssertionType = AssertionType.PRESENT
        prev_trigger = None
        for part in self._attach_trailing_cues(line, split_compound(line)):
            if len(part.text) < 2:
                continue
            if is_side_cell(part.text):
                continue                      # "| Side: Left |", "| Right |": the row's side, not a diagnosis (RB-25)
            pa = self.assertion_detector.analyze_phrase(part.text)
            assertion, trigger, flags = pa.assertion, pa.trigger, []
            if (trigger is None and prev_assertion != AssertionType.PRESENT
                    and part.separator in (",", "/", "and", "or", "nor", "and/or")
                    and not _PRESENCE_LEAD.match(part.text)):
                assertion, trigger = prev_assertion, prev_trigger
                flags.append("assertion_inherited_from_list")
            rows.append([part, pa, assertion, trigger, flags])
            prev_assertion, prev_trigger = assertion, trigger

        for j in range(len(rows) - 1, 0, -1):
            part, pa, assertion, trigger, _ = rows[j]
            if pa.trigger is None or assertion == AssertionType.PRESENT or trailing_cue(part.text, status_only=False) is None:
                continue
            crossed, k = False, j
            while k > 0:
                sep = rows[k][0].separator
                if sep in _COORDINATION:
                    crossed = True
                elif not (sep == "," and crossed):
                    break
                left = rows[k - 1]
                if left[1].trigger is not None or _PRESENCE_LEAD.match(left[0].text):
                    break                     # its own cue, or an explicit presence word: not in this scope
                left[2], left[3] = assertion, trigger
                if "assertion_inherited_from_list" not in left[4]:
                    left[4].append("assertion_inherited_from_list")
                k -= 1

        results: List[CodedDiagnosis] = []
        for part, pa, assertion, trigger, flags in rows:
            start = base + part.start
            span = EvidenceSpan(page=1, start=start, end=start + len(part.text), text=part.text)
            results.append(CodedDiagnosis(
                documented_text=part.text,
                concept_text=pa.core_text,
                assertion=assertion,
                assertion_trigger=trigger,
                evidence=[span],
                rule_flags=flags,
            ))
        return results

    def _names_condition(self, text: str) -> bool:
        """The text names a condition: a condition abbreviation ("DM", "CKD4") or a dictionary condition."""
        t = text.strip(" ,;:-\t")
        if not re.search(r"[A-Za-z]{2,}", t):
            return False
        if expand_condition_abbreviations(t) != t:
            return True
        return any(m.kind == "condition" for m in self.matcher.find(t, 0))

    def _attach_trailing_cues(self, line: str, parts: List[Part]) -> List[Part]:
        """RB-48 / RB-49: a list fragment that is only a diagnosis-status cue ("resolved", "now resolved", "to be
        excluded", "in remission") or a modifier with one ("typical to be excluded", "idiopathic in childhood,
        resolved") joins the part before it, right to left, so "X, typical to be excluded" is one diagnosis whose
        cue is "to be excluded". A fragment whose text before the cue names a condition ("pneumonia ruled out") is
        a diagnosis of its own and stays a part; ";" is a hard boundary."""
        out = list(parts)
        i = len(out) - 1
        while i > 0:
            p = out[i]
            cue = trailing_cue(p.text)
            if cue is not None and p.separator != ";" and not self._names_condition(cue[1]):
                prev = out[i - 1]
                out[i - 1] = Part(line[prev.start:p.start + len(p.text)], prev.start, prev.separator)
                del out[i]
            i -= 1
        return out

    # ------------------------------------------------------------------ C1 helpers
    NARRATIVE_SECTIONS = {"GENERAL", "HPI", "PMH", "FAMILY_HISTORY", "HISTORY", "CHIEF_COMPLAINT", "PLAN"}
    SECTION_ASSERTION = {"PMH": AssertionType.HISTORICAL, "FAMILY_HISTORY": AssertionType.FAMILY}

    @property
    def matcher(self) -> PhraseMatcher:
        key = (id(self.icd_catalog.current), id(getattr(self.rx_catalog, "_impl", self.rx_catalog)))
        if key in _MATCHER_CACHE:
            return _MATCHER_CACHE[key]
        if getattr(self, "_matcher_key", None) != key:
            from src.nlp.preprocessor import CONDITION_ABBREVIATIONS
            abbrevs = [a for pat in CONDITION_ABBREVIATIONS for a in re.findall(r"[A-Za-z0-9 ]+", pat.replace("\\b", " "))]
            self._matcher = PhraseMatcher(self.icd_catalog.current.ner_phrases(), self.rx_catalog.ner_names(),
                                          [a.strip() for a in abbrevs if a.strip()])
            self._matcher_key = key
            _MATCHER_CACHE.clear()
            _MATCHER_CACHE[key] = self._matcher
        return self._matcher

    def _looks_like_med_line(self, line: str) -> bool:
        """An Rx-section line is a medication only with a drug name, a dose form or a strength. A lab
        concentration ("Cr 1.2 mg/dL", "RBS 103.7 mg/dL") is not a strength (fixes-5)."""
        if FORM_WORDS.match(line.strip()) or self._STRENGTH_NOT_CONC.search(line):
            return True
        if any(m.kind == "drug" for m in self.matcher.find(line, 0)):
            return True
        return self._probable_drug(line) or self._reads_like_prescription(line)

    def _reads_like_prescription(self, line: str) -> bool:
        """A line with a dosing frequency or schedule ("Zorblax BD x 5 days", "X 1-0-1") whose first word is
        not an instruction word is a prescription for a drug we cannot resolve. It is kept as an
        unresolved medication (held for the prescriber), never dropped (regression 2026-11-26)."""
        from src.nlp.frequency import parse_frequency
        m = re.match(r"\s*([A-Za-z][A-Za-z-]{2,})", line)
        if not m or m.group(1).lower() in self._ADVICE_WORDS:
            return False
        return parse_frequency(line) is not None

    _ADVICE_WORDS = frozenset("review follow continue stop avoid repeat advise advice diet rest plenty drink "
                              "monitor check refer admit observe keep take after before".split())

    def _probable_drug(self, line: str) -> bool:
        """A misspelt / OCR-garbled drug name ("Ciprofloxeuin") in a treatment section must not be
        silently dropped: it is kept as an unresolved medication (fuzzy candidates need confirmation,
        routes to hold). Only the first word is tested, and instruction words never qualify."""
        m = re.match(r"\s*([A-Za-z][A-Za-z-]{4,})", line)
        if not m or m.group(1).lower() in self._ADVICE_WORDS or re.search(r"\d{8,}", line.replace("-", "")):
            return False                     # instruction word, or an identifier line (MRN / phone / ID)
        word = m.group(1).lower()
        try:
            cands = self.rx_catalog.fuzzy_candidates(word, limit=3, min_score=80)
        except Exception:
            return False
        # Similar length too: short brand names ("Icar") must not match longer words ("Dichar").
        return any(len(c["matched_text"]) >= 0.75 * len(word) and len(word) >= 0.75 * len(c["matched_text"])
                   for c in cands)

    def _unheaded_dx_line(self, line: str) -> bool:
        """A short list item outside any heading that may be a diagnosis (RB-10): not prose, not a
        lab / drug / date / identifier / patient-detail line, not a key: value field."""
        if not line or len(re.findall(r"[A-Za-z]", line)) < 3 or other_scripts(line):
            return False
        if re.search(r"[A-Za-z]-$", line):
            return False                      # first half of a hyphen-wrapped word (line accounting: line_wrap)
        if DX_LEAD_IN.match(line):
            return True
        words = re.findall(r"[A-Za-z]+", line)
        if len(words) > 8 or (len(words) >= 2 and _strip_format(line).endswith(".")) or ":" in line:
            return False
        return not (DATE_LINE.match(line) or PAGE_MARKER.match(line) or is_identifier(line) or is_lab_like(line)
                    or is_allergy_status_line(line) or self._drug_like_line(line) or _PATIENT_LINE.match(line))

    def _drug_takes_line(self, sent: str, base: int, mentions) -> bool:
        """An unheaded sentence with a drug name leaves the diagnosis path (RB-10) when a condition is known
        on it (the narrative path reads both), the drug has medication context (strength, dose form,
        frequency, a prescribing verb), or it names only drugs ("Metformin", "Warfarin therapy"). A drug
        name inside another phrase ("Sister diagnosed with Deficiency of folic acid") keeps the line on
        the diagnosis path, where retrieval decides and the line stays flagged (RB-51)."""
        drugs = [m for m in mentions if m.kind == "drug"]
        if not drugs:
            return False
        if any(m.kind == "condition" for m in mentions):
            return True
        for i, m in enumerate(drugs):
            nxt = drugs[i + 1].start if i + 1 < len(drugs) else base + len(sent)
            if has_med_context(sent[m.end - base:nxt - base], sent[:m.start - base]):
                return True
        rest = list(sent)
        for m in drugs:
            rest[m.start - base:m.end - base] = " " * (m.end - m.start)
        words = re.findall(r"[a-z]+", "".join(rest).lower())
        return not any(len(w) >= 3 and w not in GENERIC_HEADS and w not in _COORDINATION
                       and w not in _MED_ONLY_WORDS for w in words)

    def _without_trailing_advice(self, line: str) -> str:
        """The part before a dash that introduces advice ("Hypertension - review in 2 weeks" -> "Hypertension"),
        using the RB-22 advice leads; the line unchanged otherwise (fixes-6)."""
        for m in re.finditer(r"\s+[-–—]\s+", line):
            if m.start() > 0 and self._advice_line(line[m.end():]):
                return line[:m.start()]
        return line

    def _lab_line(self, line: str) -> bool:
        """RB-26: every cell of the line is a lab value ("INR 1.1", "| GFR 109.3 mL/min/1.73m2 |") and it names no
        condition ("Fever 101 F" stays a finding). Uses the existing lab-line detection (is_lab_like)."""
        cells = [c.strip() for c in _strip_format(line).strip().strip("|").split("|") if c.strip()]
        if not cells or not all(is_lab_like(c) and _LAB_VALUE.search(c) for c in cells):
            return False
        # a condition, or a condition abbreviation with a stage ("CKD4", "DM 2"), is never a lab line
        if any(expand_condition_abbreviations(c) != c for c in cells):
            return False
        return not any(m.kind == "condition" for m in self.matcher.find(line, 0))

    def _side_heading(self, line: str) -> bool:
        """A sub-heading that names a side and a body site ("Right knee:", "Left ear:", "Both eyes:") and no
        condition: it owns the diagnosis lines below it (RB-25)."""
        from src.coding.plausibility import starts_with_side
        c = _strip_format(line).strip()
        if not c.endswith(":") or len(re.findall(r"[A-Za-z]+", c)) > 4 or not starts_with_side(c[:-1]):
            return False
        return not any(m.kind in ("condition", "drug") for m in self.matcher.find(c[:-1], 0))

    def _advice_line(self, line: str) -> bool:
        """An advice / instruction line ("Advised adequate hydration and rest.", "Follow up in two weeks",
        "Plan discussed with patient", a table cell holding only "continue") is not a diagnosis (RB-22).
        Context decides, never a bare noun: the line must start with an instruction lead, or be a status
        cell. A line that carries a prescription is never advice: the medication path reads it."""
        c = _strip_format(strip_list_marker(line))
        lead, status = _advice_patterns()
        if not c or not (lead.match(c) or status.match(c)):
            return False
        if re.search(r"\b(rx|tab|cap|syp|inj|mg|mcg)\b", c, re.IGNORECASE) or STRENGTH.search(c):
            return False
        return not any(m.kind == "drug" for m in self.matcher.find(c, 0))

    def _narrative_entities(self, text, lines, dx_section, allergy_spans, diagnoses, medications, skip=()):
        """Sentence-level mentions outside the diagnosis and Rx sections. A concept already extracted is
        its own mention when its assertion differs ("Possible X" after "X"); with the same assertion it
        is a repeat, and its span is returned so line accounting says so (RB-51), never "ignored"."""
        have_dx = {(norm_phrase(d.concept_text or d.documented_text), d.assertion) for d in diagnoses}
        have_rx = {m.rxnorm_cui or m.generic_name.lower() for m in medications}
        repeated = []

        def in_allergy(s, e):
            return any(a <= s < b or a < e <= b for a, b in allergy_spans)

        for sec, start, end, content in lines:
            if sec not in self.NARRATIVE_SECTIONS or sec == dx_section or (start, end) in skip:
                continue
            for s_start, s_end, sent in sentences(text[start:end], base=start):
                mentions = self.matcher.find(sent, s_start)
                drug_mentions = [m for m in mentions if m.kind == "drug"]
                for m in mentions:
                    if in_allergy(m.start, m.end):
                        continue
                    if m.kind == "condition":
                        assertion = self.assertion_detector.detect_assertion(text, m.start, m.end)
                        if assertion == AssertionType.PRESENT and sec in self.SECTION_ASSERTION:
                            assertion = self.SECTION_ASSERTION[sec]
                        if (m.key, assertion) in have_dx:
                            repeated.append((m.start, m.end))
                            continue
                        span = EvidenceSpan(page=1, start=m.start, end=m.end, text=text[m.start:m.end])
                        diagnoses.append(CodedDiagnosis(
                            documented_text=span.text, concept_text=span.text, assertion=assertion,
                            evidence=[span], rule_flags=["extracted_from_narrative"]))
                        have_dx.add((m.key, assertion))
                    else:
                        before = text[s_start:m.start]
                        nxt = next((d.start for d in drug_mentions if d.start > m.start), s_end)
                        # Segment: preceding dose-form word (if any) up to the next drug or sentence end
                        fm = re.search(r"(?:tab|tabs|tablet|cap|caps|capsule|syp|syrup|inj|injection)\.?\s*$", before, re.IGNORECASE)
                        seg_start = s_start + fm.start() if fm else m.start
                        segment = text[seg_start:nxt].rstrip(" ,;.")
                        if negated_before(before):
                            continue
                        if m.key in NON_DRUG_NAMES and not STRENGTH.search(segment):
                            continue
                        if not has_med_context(text[m.end:nxt], before):
                            continue
                        med = self.med_parser.parse_line(segment, span_start=seg_start, drug_hint=m.text)
                        if not med:
                            continue
                        key = med.rxnorm_cui or med.generic_name.lower()
                        if key in have_rx:
                            continue
                        med.parse_flags.append("extracted_from_narrative")
                        medications.append(med)
                        have_rx.add(key)
        return repeated

    def _llm_ensemble(self, text, diagnoses, medications, allergy_spans):
        """Merge LLM-proposed entities that are exact substrings AND resolve in the closed vocabularies."""
        from src.llm import provider as llm_provider
        from src.llm.prompting import extraction_prompt, parse_json
        try:
            prov = llm_provider.get_provider()
            system, user, schema = extraction_prompt(text)
            raw = prov.complete(system, user, temperature=0, n=1, json_schema=schema)[0]
            entities = parse_json(raw).get("entities", [])
        except Exception:
            return  # LLM unavailable or invalid output: rule-based result stands
        have_dx = {norm_phrase(d.concept_text or d.documented_text) for d in diagnoses}
        have_rx = {m.rxnorm_cui for m in medications if m.rxnorm_cui}
        for ent in entities if isinstance(entities, list) else []:
            mention = str(ent.get("text", "")).strip()
            idx = text.lower().find(mention.lower()) if mention else -1
            if idx < 0:
                continue  # not in the document: rejected
            if any(a <= idx < b for a, b in allergy_spans):
                continue
            span = EvidenceSpan(page=1, start=idx, end=idx + len(mention), text=text[idx:idx + len(mention)])
            if ent.get("type") == "medication":
                rec = self.rx_catalog.lookup_exact(mention)
                if not rec or rec.get("rxnorm_cui") in have_rx:
                    continue  # closed set: unresolvable drugs are rejected
                med = self.med_parser.parse_line(mention, span_start=idx, drug_hint=mention)
                if med:
                    med.parse_flags.append("llm_ensemble_only")
                    medications.append(med)
            elif ent.get("type") in ("diagnosis", "symptom"):
                key = norm_phrase(mention)
                if key in have_dx or key not in self.matcher.conditions:
                    continue  # closed set: must be a known vocabulary phrase
                assertion = self.assertion_detector.detect_assertion(text, idx, idx + len(mention))
                flags = ["llm_ensemble_only"]
                if ent.get("assertion") and ent["assertion"] != assertion.value:
                    flags.append("llm_assertion_disagreement")
                diagnoses.append(CodedDiagnosis(documented_text=span.text, concept_text=span.text,
                                                assertion=assertion, evidence=[span], rule_flags=flags))
                have_dx.add(key)

    # Vital signs (F3). Labels are explicit words; "PR" is not read as pulse (it is also "per rectum").
    # Plausibility ranges (FR-404): a value outside them is not recorded and is flagged instead.
    _VITAL_PATTERNS = {
        # Upper-case only for HR / RR: lower-case "hr" is usually "hours" ("q8 hr 5 days").
        "heart_rate": r"\b(?:(?i:pulse(?:\s+rate)?|heart\s+rate)|HR)\s*[:=]?\s*(\d{2,3})\s*(?:/\s*min|bpm|b/min|beats/min)?",
        "respiratory_rate": r"\b(?:RR|(?i:resp(?:iratory)?\.?\s*rate))\s*[:=]?\s*(\d{1,3})\b(?:\s*/\s*min)?",
        "temperature_c": r"(?i)\b(?:temp(?:erature)?)\.?\s*[:=]?\s*(\d{2,3}(?:\.\d+)?)\s*(?:°|deg(?:rees)?)?\s*([cf])?\b",
        "spo2": r"(?i)\b(?:spo2|sp02|o2\s*sat(?:uration)?s?|oxygen\s+saturation|sats)\s*[:=]?\s*(\d{2,3})\s*%?",
        "height_cm": r"(?i)\b(?:height|ht)\s*[:=]?\s*(\d{1,3}(?:\.\d+)?)\s*(cm|m|in)?\b",
    }
    _PLAUSIBLE = {"heart_rate": (20, 250), "respiratory_rate": (4, 80), "temperature_c": (30.0, 45.0),
                  "spo2": (50, 100), "height_cm": (30, 250), "bp_systolic": (50, 300), "bp_diastolic": (20, 200),
                  "weight_kg": (0.3, 400)}

    def _more_vitals(self, text: str, v: Dict[str, Any], earlier: Dict[str, Any]) -> None:
        spans: Dict[str, List[int]] = {k: [m.start(), m.end()] for k, m in earlier.items() if m}
        implausible: List[str] = []
        for name, pat in self._VITAL_PATTERNS.items():
            m = re.search(pat, text)
            if not m:
                continue
            val = float(m.group(1))
            if name == "temperature_c":
                unit = (m.group(2) or "").lower()
                if unit == "f" or (not unit and val > 50):
                    val = round((val - 32) * 5 / 9, 1)
                if not unit:
                    v["temperature_unit_assumed"] = "F" if float(m.group(1)) > 50 else "C"
            elif name == "height_cm":
                unit = (m.group(2) or "cm").lower()
                val = round(val * 100) if unit == "m" else round(val * 2.54) if unit == "in" else val
            lo, hi = self._PLAUSIBLE[name]
            if not lo <= val <= hi:
                implausible.append(name)
                continue
            v[name] = int(val) if name in ("heart_rate", "respiratory_rate", "spo2", "height_cm") and val == int(val) else val
            spans[name] = [m.start(), m.end()]
        bad_bp = [n for n in ("bp_systolic", "bp_diastolic")
                  if n in v and not self._PLAUSIBLE[n][0] <= v[n] <= self._PLAUSIBLE[n][1]]
        if bad_bp:                                   # a reading is a pair: drop both halves
            implausible += bad_bp
            v.pop("bp_systolic", None), v.pop("bp_diastolic", None), spans.pop("bp", None)
        if "weight_kg" in v and not self._PLAUSIBLE["weight_kg"][0] <= v["weight_kg"] <= self._PLAUSIBLE["weight_kg"][1]:
            implausible.append("weight_kg")
            v.pop("weight_kg"), spans.pop("weight_kg", None)
        if implausible:
            v["implausible_values"] = sorted(set(implausible))
        if spans:
            v["evidence_spans"] = spans

    def extract_entities(self, text: str) -> Dict[str, Any]:
        """
        Parses clinical document text and extracts structured clinical concepts:
        - diagnoses (with assertion filtering)
        - medications (normalized)
        - allergies
        - investigations
        - lifestyle advice
        - vitals / labs
        """
        # Untrusted input (rule 9): blank instruction-like sentences before any extraction. The rest of
        # such a line is kept but tainted (RB-15): used for safety checks, never auto-confirmed.
        original_text = text
        text, injected_spans, tainted_spans = neutralize_with_taint(text)
        document_flags = ["instruction_like_content_detected"] if injected_spans else []
        excluded_spans = [EvidenceSpan(page=1, start=s, end=e, text=original_text[s:e]) for s, e in injected_spans]

        sections = self.preprocessor.segment_sections(text)
        lines = self.preprocessor.segment_lines(text)

        diagnoses: List[CodedDiagnosis] = []
        medications: List[NormalizedMedication] = []
        investigations: List[str] = []
        advice: List[str] = []
        vitals_labs: Dict[str, Any] = {}

        # 1. Allergies: statements anywhere in the document (A3)
        allergy_status, allergy_records, allergy_flags = self.allergy_extractor.extract(text)
        allergies = [r.substance for r in allergy_records]
        allergy_spans = [(r.evidence.start, r.evidence.end) for r in allergy_records if r.evidence]

        # 1b. A line under an Allergies heading that the allergy extractor did not take is not an
        #     allergy: it is read as unheaded text, so an empty "Allergies:" heading cannot swallow the
        #     diagnoses and prescriptions that follow (RB-7). Line accounting keeps the original section.
        section_lines = lines
        lines = [("GENERAL" if sec == "ALLERGIES" and not is_allergy_status_line(c)
                  and not any(a < e and s < b for a, b in allergy_spans) else sec, s, e, c)
                 for sec, s, e, c in lines]

        # 1c. Laboratory values (Phase 2, ADR 0007). A line that is nothing but results is never read as a diagnosis or
        #     a prescription, whatever section it is in ("ALT 320" under Complaints, "Sodium 124" after the Rx lines).
        labs = extract_labs(text)
        lab_lines = lab_only_lines(text, labs)
        if lab_lines:
            starts = [s for s, _ in lab_lines]

            def only_labs(s, e):
                k = bisect_right(starts, s) - 1
                return k >= 0 and s < lab_lines[k][1] and e <= lab_lines[k][1] + 1
            lines = [("LAB_VALUES" if only_labs(s, e) else sec, s, e, c) for sec, s, e, c in lines]

        # 2. Diagnosis-section lines (compound splitting + per-part assertion, A1)
        dx_section = "DIAGNOSIS" if any(l[0] == "DIAGNOSIS" for l in lines) else "CHIEF_COMPLAINT"

        # 2a. Review-of-systems statements are ROS lines, not diagnoses (RB-24): "Review of systems otherwise
        #      unremarkable" / "ROS negative" give nothing; a positive finding ("ROS: positive for cough,
        #      otherwise negative") is read on its own, so the trailing "negative" cannot negate it.
        ros_spans, ros_dx = [], []
        for sec, start, end, content in lines:
            if sec not in (dx_section, "CHIEF_COMPLAINT", "GENERAL", "PLAN", "HPI", "HISTORY", "FOLLOW_UP"):
                continue
            frags = ros_fragments(text, start, end, content)
            if frags is None:
                continue
            ros_spans.append((start, end))
            for f_start, f_end in frags:
                for s_start, _, sent in sentences(text[f_start:f_end], base=f_start):
                    sent = sent.rstrip(" .;")
                    if len(sent) < 2:
                        continue
                    for d in self._diagnoses_from_line(text, sent, s_start):
                        d.rule_flags.append("from_review_of_systems")
                        ros_dx.append(d)
        ros_set = set(ros_spans)

        # 2b. Advice / instruction lines in a diagnosis, complaints, plan or unheaded position are advice,
        #     not diagnoses (RB-22). Read on the whole line before any sentence or compound split.
        advice_spans = []
        for sec, start, end, content in lines:
            if (start, end) in ros_set:
                continue
            if sec in (dx_section, "CHIEF_COMPLAINT", "GENERAL", "PLAN") and self._advice_line(content):
                advice.append(_strip_format(strip_list_marker(content)))
                advice_spans.append((start, end))
        advice_set = set(advice_spans) | ros_set

        side_heading_spans = []
        for n, (sec, start, end, content) in enumerate(lines):
            if sec != dx_section or (start, end) in advice_set:
                continue
            line_clean = strip_list_marker(content)
            if not line_clean or len(line_clean) < 3:
                continue
            if self._side_heading(line_clean) and any(l[0] == sec and l[3].strip() for l in lines[n + 1:n + 2]):
                # "Right knee:" owning the diagnosis line(s) below: the side of what follows (RB-25,
                # plausibility.evidence_scope), not a diagnosis of its own.
                side_heading_spans.append((start, end))
                continue
            if re.search(r"\b(rx|tab|cap|syp|inj|mg|mcg)\b", line_clean, re.IGNORECASE):
                # Never drop a medication line silently (regression 2026-11-26): a prescription that
                # landed in the diagnosis section (header not recognised) is still extracted, and the
                # document is flagged for review because its sections were ambiguous.
                if self._looks_like_med_line(line_clean):
                    med = self.med_parser.parse_line(line_clean, span_start=start + content.find(line_clean))
                    if med:
                        medications.append(med)
                        flag = f"medication_line_outside_rx_section:{med.generic_name}"
                        if flag not in document_flags:
                            document_flags.append(flag)
                continue
            if DATE_LINE.match(line_clean) or PAGE_MARKER.match(line_clean):
                continue                      # copy-paste artefacts ("Dated 15 Nov 2026", "Page 1 of 2")
            if self._lab_line(line_clean):
                continue                      # RB-26: a lab value under Complaints is a lab line (line accounting)
            base = start + content.find(line_clean)
            lead = DX_LEAD_IN.match(line_clean)  # "Clinical impression - X" (RB-1)
            if lead:
                base, line_clean = base + lead.end(), line_clean[lead.end():]
            # Free text: one sentence per diagnosis, each asserted on its own (RB-1)
            for s_start, _, sent in sentences(line_clean, base=base):
                sent = sent.rstrip(" .;")
                if len(sent) < 3 or DATE_LINE.match(sent) or PAGE_MARKER.match(sent):
                    continue
                diagnoses.extend(self._diagnoses_from_line(text, sent, s_start))
        diagnoses.extend(ros_dx)

        # 3. Medication-section lines: only lines that look like a prescription (C1)
        for sec, start, end, content in lines:
            if sec != "MEDICATIONS":
                continue
            line_clean = strip_list_marker(content)
            if not line_clean:
                continue
            base = start + content.find(line_clean)
            if not self._looks_like_med_line(line_clean):
                advice.append(line_clean)  # e.g. "Review after 5 days" is an instruction, not a drug
                continue
            parsed_med = self.med_parser.parse_line(line_clean, span_start=base)
            if parsed_med:
                medications.append(parsed_med)

        # 2b. Unheaded list lines (RB-10) take the diagnosis path, so a stage or a cue on the line is
        #     kept ("Chronic kidney disease stage 4" -> N18.4, not the dictionary's N18.9) and a
        #     condition the dictionary does not know still reaches retrieval (flagged, never confirmed).
        unheaded = []
        for sec, start, end, content in lines:
            if sec not in ("GENERAL", "PLAN") or (start, end) in advice_set \
                    or any(a < end and start < b for a, b in allergy_spans):
                continue
            line_clean = strip_list_marker(content)
            base = start + content.find(line_clean)
            line_clean = self._without_trailing_advice(line_clean)   # "Hypertension - review in 2 weeks"
            if not self._unheaded_dx_line(line_clean):
                continue
            lead = DX_LEAD_IN.match(line_clean)
            if lead:
                base, line_clean = base + lead.end(), line_clean[lead.end():]
            found = []
            for s_start, _, sent in sentences(line_clean, base=base):
                sent = _TRAILING_JUNK.sub("", sent)
                if len(sent) < 3:
                    continue
                mentions = self.matcher.find(sent, s_start)
                if self._drug_takes_line(sent, s_start, mentions):
                    found = None
                    break
                known = any(m.kind == "condition" for m in mentions)
                if sec == "PLAN" and not known:
                    continue                  # plan text the dictionary does not know is advice (RB-22)
                for d in self._diagnoses_from_line(text, sent, s_start):
                    d.rule_flags.append("extracted_from_unheaded_line")
                    if not known:
                        d.rule_flags.append("unheaded_line_not_in_dictionary")
                    found.append(d)
            if found:
                diagnoses.extend(found)
                unheaded.append((start, end))

        # 3b. Sentence-level NER over all other narrative text (C1)
        repeated_spans = self._narrative_entities(text, lines, dx_section, allergy_spans, diagnoses, medications,
                                                  skip=unheaded + advice_spans + ros_spans)

        # 3b'. A drug-like line outside the Rx / diagnosis sections that produced no medication is
        #      parsed anyway: an unknown drug is held for the prescriber, never dropped (RB-12).
        med_spans = [(m.evidence[0].start, m.evidence[0].end) for m in medications if m.evidence]
        for sec, start, end, content in lines:
            if sec in ("MEDICATIONS", dx_section, "ALLERGIES", "LAB_VALUES"):
                continue
            if any(a < end and start < b for a, b in med_spans + allergy_spans):
                continue
            line_clean = strip_list_marker(content)
            if not self._drug_like_line(line_clean):
                continue
            med = self.med_parser.parse_line(line_clean, span_start=start + content.find(line_clean))
            if med:
                medications.append(med)
                med_spans.append((start, end))
                flag = f"medication_line_outside_rx_section:{med.generic_name}"
                if flag not in document_flags:
                    document_flags.append(flag)

        # 3c. Optional LLM ensemble, constrained to the text and the closed vocabularies
        if settings.LLM_EXTRACTION_ENSEMBLE:
            self._llm_ensemble(text, diagnoses, medications, allergy_spans)

        # 4. Parse Investigations Section
        if "INVESTIGATIONS" in sections:
            lines = sections["INVESTIGATIONS"].splitlines()
            for l in lines:
                c = strip_list_marker(l)
                if c:
                    investigations.append(c)

        # 5. Parse Advice Section
        if "ADVICE" in sections:
            lines = sections["ADVICE"].splitlines()
            for l in lines:
                c = strip_list_marker(l)
                if c:
                    advice.append(c)

        # 6. Parse Vitals / Labs
        wt = re.search(r"(?i)\b(?:weight|wt|body\s+weight)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(kg|kgs|lb|lbs)?\b", text)
        if wt:
            w = float(wt.group(1))
            vitals_labs["weight_kg"] = round(w * 0.45359237, 1) if (wt.group(2) or "").lower().startswith("lb") else w
            if not wt.group(2):
                vitals_labs["weight_unit_assumed"] = "kg"

        # Pregnancy / lactation status: documented only, never inferred
        if re.search(r"(?i)\b(not\s+pregnant|non[-\s]?pregnant|denies\s+pregnancy|pregnancy\s+test\s+(?:is\s+)?negative|upt\s+negative)\b", text):
            vitals_labs["pregnancy_status"] = "not_pregnant"
        elif re.search(r"(?i)\b(pregnant|pregnancy\s+\d+\s*weeks?|\d+\s*weeks?\s+(?:pregnant|gestation)|G\d+\s*P\d+|antenatal|primigravida)\b", text):
            vitals_labs["pregnancy_status"] = "pregnant"
        if re.search(r"(?i)\b(breast[-\s]?feeding|lactating|nursing\s+mother)\b", text) and \
                not re.search(r"(?i)\bnot\s+(breast[-\s]?feeding|lactating)\b", text):
            vitals_labs["lactation_status"] = "lactating"

        # Laboratory values (Phase 2, ADR 0007): the value each analyte's rules use. HbA1c is stored on the NGSP %
        # scale only (RB-11); creatinine keeps the number and unit it was written in (CKD-EPI and FHIR convert it).
        current = select_values(labs)
        for name, x in current.items():
            if name == "creatinine":
                vitals_labs["creatinine"] = float(x.raw_value.replace(",", ""))
                vitals_labs["creatinine_unit"] = "umol/l" if x.unit_read_as == "umol/L" else "mg/dl"
            elif name == PREGNANCY_TEST:
                vitals_labs["pregnancy_test"] = "positive" if x.value else "negative"
            else:
                vitals_labs[name] = round(x.value, 1) if name == "hba1c" else x.value
            if name == "hba1c" and x.unit_read_as == "mmol/mol":
                vitals_labs["hba1c_ifcc_mmol_mol"] = float(x.raw_value)
            if x.comparator and name in ("egfr", "crcl"):
                vitals_labs[f"{name}_comparator"] = x.comparator
            if x.unit_source == "inferred":
                vitals_labs.setdefault("units_inferred", []).append(name)
        conflicts = sorted(n for n, x in current.items() if "conflicting_values" in x.flags)
        if conflicts:
            vitals_labs["conflicting_values"] = conflicts

        bp_match = re.search(r"(?i)\b(?:bp|blood\s+pressure)\s*[:=]?\s*(\d{2,3})\s*/\s*(\d{2,3})\s*(?:mmhg)?\b", text)
        if bp_match:
            vitals_labs["bp_systolic"] = int(bp_match.group(1))
            vitals_labs["bp_diastolic"] = int(bp_match.group(2))

        self._more_vitals(text, vitals_labs, {"bp": bp_match, "weight_kg": wt})
        bad_labs = {x.analyte for x in labs if "implausible" in x.flags}
        if bad_labs:
            vitals_labs["implausible_values"] = sorted(set(vitals_labs.get("implausible_values", [])) | bad_labs)

        # Age: "Age: 4 years", "18 months old", "62 yo", "Female, 30 years" (durations like
        # "for 3 days" are not ages). age_years is fractional for infants.
        age_patterns = [
            r"(?i)\bage\s*[:=]?\s*(\d{1,3}(?:\.\d+)?)\s*(years?|yrs?|y|months?|mo|mths?|weeks?|wks?|days?|hours?|hrs?)?\b",
            r"(?i)\b(\d{1,3})[\s-]*(years?|yrs?|months?|mo)[\s-]*old\b",
            r"(?i)\b(\d{1,3})\s*(yo|y/o)\b",
            r"(?i)\b(?:male|female|man|woman|boy|girl)\s*[,(]?\s*(\d{1,3})\s*(years?|yrs?|y|yo|months?)\b",
            r"(?i)\b(\d{1,3})\s*(years?|yrs?|y|yo|months?)\s*[,/]?\s*(?:male|female|man|woman|boy|girl|m|f)\b",
            # A bare header age on its own line: "81Y", "3Y" (RB-9). Line start only, and no word may
            # follow on the line, so "2 y history of cough" or "x 5y" are not ages.
            r"(?im)^[^\S\n]*(\d{1,3})[^\S\n]*(y)\b(?![^\S\n]*[A-Za-z]{2})",
        ]
        # Spans read into fields (line accounting). A lab value counts as used only when a safety or query rule reads
        # that analyte; any other lab value on a line keeps the line flagged, whatever else the line gave.
        from src.safety.lab_checks import analytes_read
        read = analytes_read()
        accounted: List[Tuple[int, int, str]] = [(x.evidence.start, x.evidence.end, "lab_value") for x in labs
                                                 if x.used and x.analyte in read]
        unread = [(x.evidence.start, x.evidence.end, lab_line_reason(x.flags)) for x in labs
                  if not (x.used and x.analyte in read)]
        unread += [(s, e, "lab_value_not_interpreted") for s, e in unread_fragments(text, labs)]
        for pat in age_patterns:
            am = re.search(pat, text)
            if am:
                accounted.append((am.start(), am.end(), "patient_detail"))
                val, unit = float(am.group(1)), (am.group(2) or "years").lower()
                if unit.startswith(("mo", "mth")):
                    years = val / 12.0
                elif unit.startswith(("week", "wk")):
                    years = val * 7 / 365.25
                elif unit.startswith("day"):
                    years = val / 365.25
                elif unit.startswith(("hour", "hr")):
                    years = val / (24 * 365.25)
                else:
                    years = val          # "Age: 3 days" was read as 3 years before (regression 2026-11-26)
                vitals_labs["age_years"] = round(years, 2)
                vitals_labs["age"] = int(years)
                break

        gender_match = re.search(
            r"(?i)(?:\b(?:gender|sex)\s*[:=]?\s*(female|male|f|m)\b|\b(female|male|woman|man)\b|"
            r"\b\d{1,3}\s*(?:y|yr|yrs|yo|y/o|years?)?\s*[/,]?\s*(f|m)\b)", text)
        if gender_match:
            g_str = next(g for g in gender_match.groups() if g).lower()
            vitals_labs["gender"] = "Female" if g_str in ("female", "f", "woman") else "Male"
            vitals_labs["gender_evidence"] = gender_match.group(0).strip()   # quoted by RB-17 conflict flags
            accounted.append((gender_match.start(), gender_match.end(), "patient_detail"))
        # A standalone sex line ("F", "Gender: M") is a patient detail even when an earlier match won.
        for m in re.finditer(r"(?im)^[^\S\n]*(?:(?:gender|sex)\s*[:=]?\s*)?(?:female|male|f|m)\b[^\S\n]*\S{0,3}[^\S\n]*$", text):
            accounted.append((m.start(), m.end(), "patient_detail"))
        for m in re.finditer(r"(?i)\b(?:not\s+pregnant|non[-\s]?pregnant|pregnant|pregnancy|\d+\s*weeks?\s+(?:pregnant|gestation)|"
                             r"G\d+\s*P\d+|antenatal|primigravida|LMP\b|breast[-\s]?feeding|lactating)", text):
            accounted.append((m.start(), m.end(), "patient_detail"))
        for name, (s, e) in (vitals_labs.get("evidence_spans") or {}).items():
            accounted.append((s, e, "vital_or_lab"))

        # RB-15: anything read from a line that held injected text carries the taint reason.
        def tainted(spans):
            return any(a < e and s < b for s, e in spans for a, b in tainted_spans)
        for d in diagnoses:
            if tainted((x.start, x.end) for x in d.evidence) and TAINT_FLAG not in d.rule_flags:
                d.rule_flags.append(TAINT_FLAG)
        for m in medications:
            if tainted((x.start, x.end) for x in m.evidence) and TAINT_FLAG not in m.parse_flags:
                m.parse_flags.append(TAINT_FLAG)

        # An unheaded mention the dictionary does not know is only a candidate until retrieval decides
        # (orchestrator.drop_uncoded_unheaded); it comes last, so a line also used by anything else
        # (a medication in the same table row) keeps that reason.
        cand = [d for d in diagnoses if d.evidence and "unheaded_line_not_in_dictionary" in d.rule_flags]
        used = [(d.evidence[0].start, d.evidence[0].end, "diagnosis") for d in diagnoses   # "not in cand", O(1) (RB-56)
                if d.evidence and "unheaded_line_not_in_dictionary" not in d.rule_flags]
        used += [(m.evidence[0].start, m.evidence[0].end, "medication") for m in medications if m.evidence]
        used += [(s, e, "allergy") for s, e in allergy_spans] + accounted
        used += [(d.evidence[0].start, d.evidence[0].end, "unheaded_diagnosis_candidate") for d in cand]
        used += [(s, e, "review_of_systems") for s, e in ros_spans]
        used += [(s, e, "laterality") for s, e in side_heading_spans]
        used += [(s, e, "advice") for s, e in advice_spans]
        used += [(s, e, "diagnosis_repeated") for s, e in repeated_spans]   # last: any other reason wins
        line_accounting = account_lines(original_text, section_lines, used, injected_spans,
                                        advice_sections=("ADVICE", "FOLLOW_UP", "MEDICATIONS", "PLAN"),
                                        is_drug_like=self._drug_like_line, unread_labs=unread)

        return {
            "line_accounting": line_accounting,
            "diagnoses": diagnoses,
            "medications": medications,
            "allergies": allergies,
            "allergy_records": allergy_records,
            "allergy_status": allergy_status,
            "allergy_flags": allergy_flags,
            "document_flags": document_flags,
            "excluded_spans": excluded_spans,
            "investigations": investigations,
            "advice": advice,
            "vitals_labs": vitals_labs,
            "labs": labs
        }
