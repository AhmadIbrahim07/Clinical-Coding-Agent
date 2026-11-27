"""
PHI de-identification (D3).

Engine: Microsoft Presidio (AnalyzerEngine) with the spaCy en_core_web_sm NER model plus
custom pattern recognisers; a regex-only fallback is used if Presidio/spaCy are unavailable
(reported in the result as engine="regex_fallback").

NOT VALIDATED: this has not been evaluated against an annotated corpus and must not be
described as HIPAA Safe Harbor compliant. SAFE_HARBOR_COVERAGE lists, per Safe Harbor
category, what is detected and what is not.

Clinical protection: entities that are clinical vocabulary terms (drug names, ICD condition
phrases, eponyms such as "Parkinson disease") are never masked as names, and durations
("x 5 days") are not treated as dates - only calendar dates are.
Reversible maps are returned to the caller here; the API stores them encrypted (Fernet) and
returns only a map id, with restore restricted by role and audited.
"""

import re
import threading
from typing import Dict, List, Optional, Tuple

from pydantic import BaseModel

SAFE_HARBOR_COVERAGE = {
    "1_names": "detected: spaCy PERSON + labelled fields (Patient:, Name:, Dr.) - accuracy limited (small model)",
    "2_geographic_subdivisions": "partial: NER locations (GPE/LOC/FAC); ZIP / PIN codes only when labelled",
    "3_dates_and_ages_over_89": "detected: calendar dates (all formats with day/month), labelled DOB; ages >= 90",
    "4_telephone": "detected: Presidio phone recogniser + Indian mobile pattern",
    "5_fax": "detected: phone patterns (labelled fax)",
    "6_email": "detected",
    "7_ssn": "detected: US SSN pattern",
    "8_medical_record_numbers": "detected when labelled (MRN, UHID, IP/OP No, Hospital No, Reg No)",
    "9_health_plan_beneficiary_numbers": "detected when labelled (policy, member, beneficiary, insurance)",
    "10_account_numbers": "detected when labelled (account, acct)",
    "11_certificate_license_numbers": "detected when labelled (license/licence/certificate no)",
    "12_vehicle_identifiers": "partial: Indian registration-plate pattern; labelled VIN/plate",
    "13_device_identifiers": "detected when labelled (device / serial / implant no)",
    "14_urls": "detected",
    "15_ip_addresses": "detected",
    "16_biometric_identifiers": "NOT detected (not representable in text)",
    "17_full_face_photographs": "NOT handled (images are not processed by this component)",
    "18_other_unique_identifiers": "partial: Aadhaar and PAN patterns, labelled IDs",
}
VALIDATION_STATUS = "not_validated"


class PHISpan(BaseModel):
    category: str
    start: int
    end: int
    token: str
    score: float = 1.0


class DeidResult(BaseModel):
    deidentified_text: str
    surrogate_map: Dict[str, str]
    spans: List[PHISpan] = []
    engine: str = "presidio"
    validation_status: str = VALIDATION_STATUS
    coverage: Dict[str, str] = SAFE_HARBOR_COVERAGE


# category -> token prefix (legacy token names kept)
TOKEN = {"PATIENT_NAME": "PATIENT_NAME", "PROVIDER_NAME": "PROVIDER_NAME", "PERSON": "PERSON_NAME",
         "DOB": "DOB", "DATE": "DATE", "PHONE": "PHONE", "EMAIL": "EMAIL", "MRN": "MRN", "SSN": "SSN",
         "ID": "ID", "ACCOUNT": "ACCOUNT", "LICENSE": "LICENSE", "VEHICLE": "VEHICLE", "DEVICE": "DEVICE",
         "URL": "URL", "IP": "IP_ADDRESS", "ADDRESS": "ADDRESS", "LOCATION": "LOCATION", "ZIP": "ZIP", "AGE_OVER_89": "AGE_OVER_89"}

# Identifier value: must contain a digit (so "Insurance policy no" never masks the word "policy")
_IDV = r"((?=[A-Za-z-]*\d)[A-Za-z0-9][A-Za-z0-9/-]{3,})"
# A name on one line: capitalised words separated by spaces/tabs only (never crosses a line break)
_NAME = r"([A-Z][A-Za-z'-]+(?:[ \t]+[A-Z][A-Za-z'-]+){0,3})"

PATTERNS: List[Tuple[str, str, float]] = [
    ("MRN", r"(?i)\b(?:MRN|UHID|IP[ \t]*No\.?|OP[ \t]*No\.?|Hospital[ \t]*No\.?|Reg(?:istration)?[ \t]*No\.?|Patient[ \t]*ID)[ \t]*[:#-]?[ \t]*" + _IDV, 0.95),
    ("ADDRESS", r"(?im)^[ \t]*(?:address|addr|residence|resides\s+at)[ \t]*[:-][ \t]*([^\n]+)$", 0.9),
    ("DOB", r"(?i)\b(?:DOB|D\.O\.B\.?|Date\s+of\s+Birth)\s*[:#-]?\s*(\d{1,2}[/.-]\d{1,2}[/.-](?:19|20)?\d{2}|\w+\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+\w+\s+\d{4})", 0.95),
    ("PHONE", r"(?:\+91[\s-]?)?\b[6-9]\d{4}[\s-]?\d{5}\b", 0.7),
    ("PHONE", r"(?i)(?:fax|tel|phone|mobile|ph)\s*[:#.-]?\s*(\+?[\d\s()./-]{7,}\d)", 0.9),
    ("SSN", r"\b\d{3}-\d{2}-\d{4}\b", 0.9),
    ("ID", r"\b\d{4}\s\d{4}\s\d{4}\b", 0.85),                     # Aadhaar-like
    ("ID", r"\b[A-Z]{5}\d{4}[A-Z]\b", 0.85),                      # PAN
    ("ACCOUNT", r"(?i)\b(?:account|acct|policy|member|beneficiary|insurance|health[ \t]*plan)(?:[ \t]+(?:policy|member|card))?[ \t]*(?:no\.?|number|#|id)?[ \t]*[:#-]?[ \t]*" + _IDV, 0.9),
    ("LICENSE", r"(?i)\b(?:licen[cs]e|certificate)[ \t]*(?:no\.?|number|#)?[ \t]*[:#-]?[ \t]*" + _IDV, 0.9),
    ("DEVICE", r"(?i)\b(?:device|serial|implant)[ \t]*(?:no\.?|number|#|id)[ \t]*[:#-]?[ \t]*" + _IDV, 0.9),
    ("VEHICLE", r"\b[A-Z]{2}[\s-]?\d{1,2}[\s-]?[A-Z]{1,3}[\s-]?\d{4}\b", 0.6),
    ("ZIP", r"(?i)\b(?:pin\s*code|pincode|pin|zip(?:\s*code)?)\s*[:#-]?\s*(\d{5,6}(?:-\d{4})?)", 0.9),
    ("AGE_OVER_89", r"(?i)\b(9\d|1[0-4]\d)\s*(?:years?|yrs?|yo|y/o)(?:\s+old)?\b", 0.9),
    ("EMAIL", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", 0.95),
    ("URL", r"\bhttps?://[^\s]+|\bwww\.[^\s]+", 0.9),
    ("IP", r"\b(?:\d{1,3}\.){3}\d{1,3}\b", 0.8),
    ("PATIENT_NAME", r"(?m)^[ \t]*(?i:patient(?:[ \t]+name)?|name|pt)[ \t]*[:-][ \t]*" + _NAME, 0.95),
    ("PROVIDER_NAME", r"\b(?i:Dr\.?|Doctor)[ \t]+" + _NAME, 0.9),
    ("PROVIDER_NAME", r"(?m)^[ \t]*(?i:provider|physician|consultant|attending)[ \t]*[:-][ \t]*(?:Dr\.?[ \t]+)?" + _NAME, 0.95),
]
# Calendar dates (not durations): numeric dates, or month names with a day or a year
CALENDAR_DATE = re.compile(
    r"(?i)\b(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2}|"
    r"\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?,?\s*\d{2,4}|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s*\d{2,4})\b")
EPONYM_SAFE = re.compile(r"(?i)\b(disease|syndrome|palsy|sign|test|score|criteria|lymphoma|sarcoma|tumou?r|"
                         r"fracture|operation|procedure|ulcer|anemia|anaemia)\b")

_engine_lock = threading.Lock()
_analyzer = None


def _presidio():
    global _analyzer
    with _engine_lock:
        if _analyzer is None:
            try:
                from presidio_analyzer import AnalyzerEngine
                from presidio_analyzer.nlp_engine import NlpEngineProvider
                provider = NlpEngineProvider(nlp_configuration={
                    "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}]})
                _analyzer = AnalyzerEngine(nlp_engine=provider.create_engine(), supported_languages=["en"])
            except Exception:
                _analyzer = False
    return _analyzer or None


def _clinical_terms():
    """Normalized clinical vocabulary (drugs + conditions) used as a do-not-mask list."""
    try:
        from src.nlp.ner import ClinicalNER
        from src.nlp.sentence_ner import norm_phrase
        m = ClinicalNER().matcher
        return m.drugs | m.conditions, norm_phrase
    except Exception:
        return set(), lambda s: s.lower()


class PHIDeidentifier:
    def __init__(self, use_presidio: bool = True):
        self.use_presidio = use_presidio
        self._clinical = None

    def _is_clinical(self, text: str, context: str) -> bool:
        if self._clinical is None:
            self._clinical = _clinical_terms()
        terms, norm = self._clinical
        key = norm(text)
        return key in terms or any(w in terms for w in key.split() if len(w) > 3) or bool(EPONYM_SAFE.search(context))

    def _detect(self, text: str) -> Tuple[List[Tuple[str, int, int, float]], str]:
        found: List[Tuple[str, int, int, float]] = []
        for cat, pat, score in PATTERNS:
            for m in re.finditer(pat, text):
                g = 1 if m.groups() and m.group(1) else 0
                found.append((cat, m.start(g), m.end(g), score))
        engine = "regex_fallback"
        analyzer = _presidio() if self.use_presidio else None
        if analyzer:
            engine = "presidio+spacy:en_core_web_sm"
            wanted = ["PERSON", "LOCATION", "DATE_TIME", "PHONE_NUMBER", "EMAIL_ADDRESS", "URL", "IP_ADDRESS",
                      "US_SSN", "MEDICAL_LICENSE"]
            for r in analyzer.analyze(text=text, language="en", entities=wanted):
                span = text[r.start:r.end]
                ctx = text[max(0, r.start - 15):r.end + 25]
                if r.entity_type == "PERSON":
                    if self._is_clinical(span, ctx):
                        continue
                    before = text[max(0, r.start - 12):r.start].lower()
                    cat = "PROVIDER_NAME" if re.search(r"\bdr\.?\s*$|doctor\s*$", before) else "PERSON"
                elif r.entity_type == "LOCATION":
                    if self._is_clinical(span, ctx):
                        continue
                    cat = "LOCATION"
                elif r.entity_type == "DATE_TIME":
                    m = CALENDAR_DATE.search(span)
                    if not m:
                        continue  # durations / times are not Safe Harbor dates
                    found.append(("DATE", r.start + m.start(), r.start + m.end(), r.score))
                    continue
                else:
                    cat = {"PHONE_NUMBER": "PHONE", "EMAIL_ADDRESS": "EMAIL", "URL": "URL", "IP_ADDRESS": "IP",
                           "US_SSN": "SSN", "MEDICAL_LICENSE": "LICENSE"}[r.entity_type]
                if r.score >= 0.4:
                    found.append((cat, r.start, r.end, r.score))
        for m in CALENDAR_DATE.finditer(text):
            found.append(("DATE", m.start(), m.end(), 0.85))
        return found, engine

    @staticmethod
    def _resolve(found):
        """Drop overlaps: prefer labelled/specific categories, then longer spans, then higher score."""
        priority = {"ADDRESS": 0, "PATIENT_NAME": 0, "PROVIDER_NAME": 0, "DOB": 0, "MRN": 0, "ACCOUNT": 1, "LICENSE": 1,
                    "DEVICE": 1, "ZIP": 1, "EMAIL": 1, "SSN": 1, "ID": 2, "URL": 2, "PHONE": 2, "IP": 3,
                    "AGE_OVER_89": 2, "DATE": 3, "VEHICLE": 4, "PERSON": 4, "LOCATION": 5}
        chosen = []
        for cat, s, e, sc in sorted(found, key=lambda f: (priority.get(f[0], 9), -(f[2] - f[1]), -f[3])):
            if e <= s or any(not (e <= cs or s >= ce) for _, cs, ce, _ in chosen):
                continue
            chosen.append((cat, s, e, sc))
        return sorted(chosen, key=lambda f: f[1])

    def mask_phi(self, text: str) -> DeidResult:
        found, engine = self._detect(text)
        spans = self._resolve(found)
        counters: Dict[str, int] = {}
        value_token: Dict[Tuple[str, str], str] = {}
        surrogate: Dict[str, str] = {}
        out, pos, phi_spans = [], 0, []
        for cat, s, e, sc in spans:
            value = text[s:e]
            key = (cat, value.lower())
            if key not in value_token:
                counters[cat] = counters.get(cat, 0) + 1
                value_token[key] = f"[{TOKEN.get(cat, cat)}_{counters[cat]}]"
                surrogate[value_token[key]] = value
            tok = value_token[key]
            out.append(text[pos:s])
            out.append(tok)
            pos = e
            phi_spans.append(PHISpan(category=cat, start=s, end=e, token=tok, score=round(sc, 2)))
        out.append(text[pos:])
        return DeidResult(deidentified_text="".join(out), surrogate_map=surrogate, spans=phi_spans, engine=engine)

    def restore_phi(self, deidentified_text: str, surrogate_map: Dict[str, str]) -> str:
        restored = deidentified_text
        for token in sorted(surrogate_map, key=len, reverse=True):
            restored = restored.replace(token, surrogate_map[token])
        return restored
