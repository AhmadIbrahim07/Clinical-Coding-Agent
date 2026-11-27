"""
UCUM-based unit normalisation and conversion (A4, BR-023).

One helper for every dose comparison. Conversion only happens within a dimension
(mass <-> mass, volume <-> volume). Anything else (mL -> mg without a concentration,
IU -> mg) returns None, and callers must alert or hold, never skip silently.
"""

import re
from typing import Optional

# canonical display unit -> UCUM code
UCUM_CODE = {
    "kg": "kg", "g": "g", "mg": "mg", "mcg": "ug", "ng": "ng",
    "L": "L", "mL": "mL",
    "IU": "[iU]", "unit": "[U]",
}

# factor to the dimension's base unit (mass: mg, volume: mL)
_MASS_TO_MG = {"kg": 1_000_000.0, "g": 1000.0, "mg": 1.0, "mcg": 0.001, "ng": 0.000001}
_VOLUME_TO_ML = {"L": 1000.0, "mL": 1.0}

_ALIASES = {
    "kg": "kg", "kgs": "kg", "kilogram": "kg", "kilograms": "kg",
    "g": "g", "gm": "g", "gms": "g", "gram": "g", "grams": "g",
    "mg": "mg", "mgs": "mg", "milligram": "mg", "milligrams": "mg",
    "mcg": "mcg", "ug": "mcg", "µg": "mcg", "μg": "mcg", "mcgm": "mcg", "microgram": "mcg", "micrograms": "mcg",
    "ng": "ng", "nanogram": "ng", "nanograms": "ng",
    "l": "L", "litre": "L", "liter": "L", "litres": "L", "liters": "L",
    "ml": "mL", "mls": "mL", "millilitre": "mL", "milliliter": "mL", "millilitres": "mL", "milliliters": "mL", "cc": "mL",
    "iu": "IU", "i.u.": "IU", "unit": "unit", "units": "unit",
}

# Regex alternation for parsers, longest first.
UNIT_PATTERN = "|".join(sorted((re.escape(a) for a in _ALIASES), key=len, reverse=True))

WORD_NUMBERS = {
    "half": 0.5, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15,
    "twenty": 20, "hundred": 100, "½": 0.5,
}
NUMBER_PATTERN = r"(?:\d+(?:\.\d+)?|\.\d+|½|" + "|".join(k for k in WORD_NUMBERS if k != "½") + r")"


def parse_number(token: str) -> Optional[float]:
    t = token.strip().lower()
    if t in WORD_NUMBERS:
        return float(WORD_NUMBERS[t])
    try:
        return float(t)
    except ValueError:
        return None


def normalize_unit(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    return _ALIASES.get(raw.strip().lower())


def dimension(unit: Optional[str]) -> Optional[str]:
    u = normalize_unit(unit) or unit
    if u in _MASS_TO_MG:
        return "mass"
    if u in _VOLUME_TO_ML:
        return "volume"
    if u in ("IU", "unit"):
        return "arbitrary"
    return None


def convert(value: Optional[float], from_unit: Optional[str], to_unit: Optional[str]) -> Optional[float]:
    """Convert value between units of the same dimension; None if not convertible."""
    if value is None:
        return None
    f = normalize_unit(from_unit) or from_unit
    t = normalize_unit(to_unit) or to_unit
    if f is None or t is None:
        return None
    if f == t:
        return float(value)
    if f in _MASS_TO_MG and t in _MASS_TO_MG:
        return value * _MASS_TO_MG[f] / _MASS_TO_MG[t]
    if f in _VOLUME_TO_ML and t in _VOLUME_TO_ML:
        return value * _VOLUME_TO_ML[f] / _VOLUME_TO_ML[t]
    return None
