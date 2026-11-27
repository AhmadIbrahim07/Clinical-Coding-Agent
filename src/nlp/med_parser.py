"""
Medication Line and Attribute Parser
Complies with FSD §3.4 (FR-403) and BRD §8.1 (BR-004).
Parses drug lines into structured attributes: drug text, strength, form, route, dose, frequency, duration, PRN, instructions.

Abstain over guess (BR-034): nothing is defaulted silently.
- No frequency written      -> frequency None + parse flag `missing_frequency`
- No strength/dose written  -> dose None + parse flag `missing_dose`
- Drug not exactly resolved -> generic_name is the text as written, rxnorm_cui None,
  parse flag `unresolved_drug`; fuzzy matches are offered only as
  `normalization_candidates` that need reviewer confirmation (FR-204).
"""

import re
from typing import List, Optional, Tuple
from src.schemas.canonical import DoseInfo, NormalizedMedication, EvidenceSpan
from src.terminology.loader import get_rxnorm_catalog
from src.nlp.frequency import parse_frequency
from src.nlp.units import UNIT_PATTERN, NUMBER_PATTERN, normalize_unit, parse_number

_FORM = re.compile(
    r"\b(Tab(?:let)?s?\.?|Cap(?:sule)?s?\.?|Syp\.?|Syrup|Inj(?:ection)?\.?|Oint(?:ment)?|Susp(?:ension)?|Cream|Drops|Gel|Inhaler|Patch)(?![A-Za-z])",
    re.IGNORECASE,
)
_ROUTE = re.compile(r"\b(p\.?o\.?|per\s+oral|oral(?:ly)?|sublingual(?:ly)?|s/l|iv|im|sc|subcut(?:aneous)?|topical(?:ly)?|inhaled?|nasal|pr)\b",
                    re.IGNORECASE)
_STRENGTH = re.compile(rf"(?<![A-Za-z])({NUMBER_PATTERN})\s*({UNIT_PATTERN})(?![A-Za-z])", re.IGNORECASE)
_COUNT = re.compile(
    rf"(?<![A-Za-z\d])({NUMBER_PATTERN})\s*(tab(?:let)?s?|cap(?:sule)?s?|puffs?|drops?|sachets?)(?![A-Za-z])",
    re.IGNORECASE,
)
_DURATION = re.compile(r"(?:\bx|\bfor|\*)\s*(\d+)\s*(d(?:ays?)?|w(?:ee)?ks?|weeks?|m(?:on)?ths?|months?)\b", re.IGNORECASE)
_QTY = re.compile(r"(?:#|\bqty\s*:?\s*|\bdispense\s*:?\s*)(\d+)\b", re.IGNORECASE)
_INSTRUCTIONS = re.compile(
    r"\b(after\s+(?:food|meals?|eating|breakfast|dinner)|before\s+(?:food|meals?|breakfast)|with\s+(?:food|meals?|water|milk)|"
    r"empty\s+stomach|a/c|p/c)\b",
    re.IGNORECASE,
)
_ORAL_FORMS = {"Tablet", "Capsule", "Syrup", "Suspension"}


def _form_name(raw: str) -> str:
    r = raw.lower().rstrip(".")
    if r.startswith("tab"):
        return "Tablet"
    if r.startswith("cap"):
        return "Capsule"
    if r.startswith("syp") or r.startswith("syrup"):
        return "Syrup"
    if r.startswith("inj"):
        return "Injection"
    if r.startswith("susp"):
        return "Suspension"
    if r.startswith("oint"):
        return "Ointment"
    return raw.capitalize()


def _route_name(raw: str) -> str:
    r = raw.lower().replace(".", "")
    if r in ("po", "per oral", "oral", "orally"):
        return "oral"
    if r.startswith("sublingual") or r == "s/l":
        return "sublingual"
    if r == "iv":
        return "intravenous"
    if r == "im":
        return "intramuscular"
    if r in ("sc",) or r.startswith("subcut"):
        return "subcutaneous"
    if r.startswith("topical"):
        return "topical"
    if r.startswith("inhal"):
        return "inhalation"
    if r == "pr":
        return "rectal"
    return r


class MedicationParser:
    def __init__(self):
        self.rx_catalog = get_rxnorm_catalog()

    def parse_line(self, line: str, span_start: int = 0, page: int = 1,
                   drug_hint: Optional[str] = None) -> Optional[NormalizedMedication]:
        """
        Parses a single medication prescription string into a NormalizedMedication object.
        """
        text = line.strip()
        if not text:
            return None

        consumed: List[Tuple[int, int]] = []
        flags: List[str] = []

        # Frequency first (schedules like 1-0-1 must not be read as anything else)
        freq = parse_frequency(text)
        if freq:
            consumed.extend(freq.spans)

        form_match = _FORM.search(text)
        dose_form = _form_name(form_match.group(1)) if form_match else None
        if form_match:
            consumed.append(form_match.span())

        # Units per administration ("2 tabs") - searched before strength so "2 tabs" is not a strength
        count_match = None
        for m in _COUNT.finditer(text):
            if not any(s <= m.start() < e for s, e in consumed):
                count_match = m
                break
        units_per_dose = parse_number(count_match.group(1)) if count_match else None
        if count_match:
            consumed.append(count_match.span())

        strength_match = None
        for m in _STRENGTH.finditer(text):
            if not any(s <= m.start() < e for s, e in consumed):
                strength_match = m
                break
        dose_info = DoseInfo(raw_text=None)
        strength_str = None
        if strength_match:
            val = parse_number(strength_match.group(1))
            unit = normalize_unit(strength_match.group(2)) or strength_match.group(2)
            dose_info = DoseInfo(value=val, unit=unit, raw_text=strength_match.group(0))
            strength_str = strength_match.group(0)
            consumed.append(strength_match.span())
        else:
            flags.append("missing_dose")

        route_match = _ROUTE.search(text)
        if route_match:
            route = _route_name(route_match.group(1))
            consumed.append(route_match.span())
        elif dose_form in _ORAL_FORMS:
            route = "oral"
        else:
            route = None

        dur_match = _DURATION.search(text)
        duration_days = None
        if dur_match:
            num = int(dur_match.group(1))
            unit = dur_match.group(2).lower()
            if unit.startswith("d"):
                duration_days = num
            elif unit.startswith("w"):
                duration_days = num * 7
            elif unit.startswith("m"):
                duration_days = num * 30
            consumed.append(dur_match.span())

        qty_match = _QTY.search(text)
        quantity = int(qty_match.group(1)) if qty_match else None  # never derived from duration
        if qty_match:
            consumed.append(qty_match.span())

        inst_match = _INSTRUCTIONS.search(text)
        instructions = inst_match.group(1) if inst_match else None
        if inst_match:
            consumed.append(inst_match.span())

        # Drug name = text outside every consumed span
        chars = list(text)
        for s, e in consumed:
            for i in range(s, min(e, len(chars))):
                chars[i] = " "
        clean_name = re.sub(r"[\#\-\,\:\;\(\)\.\*]", " ", "".join(chars))
        clean_name = re.sub(r"\b(?:x|of|for)\b", " ", clean_name, flags=re.IGNORECASE)
        clean_name = " ".join(clean_name.split())

        # Normalize with RxNorm catalog: exact generic/brand only.
        # drug_hint: the dictionary mention found by the sentence NER (exact match only)
        norm_result = self.rx_catalog.lookup_exact(drug_hint) if drug_hint else None
        if not norm_result and clean_name:
            norm_result = self.rx_catalog.lookup_exact(clean_name)
        if not norm_result:
            for word in clean_name.split():
                if len(word) > 3:
                    norm_result = self.rx_catalog.lookup_exact(word)
                    if norm_result:
                        break

        candidates = []
        if norm_result:
            generic_name = norm_result["generic_name"]
            rx_cui = norm_result.get("rxnorm_cui")
            atc = norm_result.get("atc_code")
            brand = norm_result.get("matched_brand")
            risk_class = [rc["class"] for rc in norm_result.get("risk_classes", [])]
            ingredient_rxcuis = list(norm_result.get("ingredient_rxcuis") or ([rx_cui] if rx_cui else []))
            if route is None:
                route = norm_result.get("default_route")
        else:
            generic_name = clean_name if clean_name else "Unspecified Medication"
            rx_cui = None
            atc = None
            brand = None
            risk_class = []
            ingredient_rxcuis = []
            flags.append("unresolved_drug")
            if clean_name:
                candidates = self.rx_catalog.fuzzy_candidates(clean_name)

        if freq is None:
            flags.append("missing_frequency")

        evidence_span = EvidenceSpan(
            page=page,
            start=span_start,
            end=span_start + len(text),
            text=text
        )

        return NormalizedMedication(
            raw_text=text,
            extracted_brand=brand,
            generic_name=generic_name,
            rxnorm_cui=rx_cui,
            ingredient_rxcuis=ingredient_rxcuis,
            atc_code=atc,
            strength=strength_str,
            dose_form=dose_form,
            route=route,
            dose=dose_info,
            units_per_dose=units_per_dose,
            frequency=freq.raw if freq else None,
            frequency_standardized=freq.standardized if freq else None,
            doses_per_day=freq.doses_per_day if freq else None,
            daily_units=freq.daily_units if freq else None,
            timing=freq.timing if freq else None,
            duration_days=duration_days,
            quantity=quantity,
            is_prn=bool(freq and freq.is_prn),
            instructions=instructions,
            confidence=0.95 if norm_result else 0.50,
            evidence=[evidence_span],
            parse_flags=flags,
            normalization_candidates=candidates,
            risk_class=risk_class,
        )
