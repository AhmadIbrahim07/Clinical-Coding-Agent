"""
Lab-truth corpus option (Phase 2, docs/adr/0007-lab-aware-safety.md). Off by default: with it off the generator's
output, and so every existing corpus hash, is unchanged.

    generate(NoteSpec(seed=1, area="renal", lab_truth=True, scenario=True))

What it adds to a note:
- lab scenarios with values drawn from a range, and the alerts a pharmacist would expect from them (GoldAlert),
  including negative controls (therapeutic INR on warfarin, normal potassium on an ACE inhibitor);
- the FUTURE scenarios' alerts as expected alerts (QTc stays a gap: no usable source, ADR 0007);
- more label variants, inline lists, reference ranges, one-value-per-cell tables and values in a sentence.

Expected alerts are written from the drug labels and guidelines cited in data/knowledge/lab_rules.json, by the same
engineer who wrote the rules: this measures whether the system does what was decided, not whether the decisions are
clinically right. Labels are not clinically reviewed.
"""
from __future__ import annotations

import random
from typing import Dict, List, Tuple

from src.evaluation.robustness import scenarios as SC
from src.evaluation.robustness.scenarios import (AMIODARONE, ATORVASTATIN, FUROSEMIDE, IBUPROFEN, LISINOPRIL, METFORMIN,
                                                 SERTRALINE, SPIRONOLACTONE, WARFARIN, _a)
from src.evaluation.synthetic import LOSARTAN, _m

LAB = "drug_lab_risk"
KCL = _m("Tab", "Potassium chloride", "Potassium chloride", 600, "mg", "BD", 2, 7)
ENALAPRIL = _m("Tab", "Enalapril", "Enalapril", 5, "mg", "OD", 1, 30)
VALSARTAN = _m("Tab", "Valsartan", "Valsartan", 80, "mg", "OD", 1, 30)
TRIMETHOPRIM = _m("Tab", "Trimethoprim", "Trimethoprim", 100, "mg", "BD", 2, 7)
APIXABAN = _m("Tab", "Apixaban", "Apixaban", 5, "mg", "BD", 2, 30)
RIVAROXABAN = _m("Tab", "Rivaroxaban", "Rivaroxaban", 20, "mg", "OD", 1, 30)
ESCITALOPRAM = _m("Tab", "Escitalopram", "Escitalopram", 10, "mg", "OD", 1, 30)
HCTZ = _m("Tab", "Hydrochlorothiazide", "Hydrochlorothiazide", 25, "mg", "OD", 1, 30)
ISONIAZID = _m("Tab", "Isoniazid", "Isoniazid", 300, "mg", "OD", 1, 30)
ISOTRETINOIN = _m("Cap", "Isotretinoin", "Isotretinoin", 20, "mg", "OD", 1, 30)
WOMAN = {"sex": "F", "age": (18, 45), "pregnant": False}
ADULT = {"age": (30, 85)}

CARDIO = ["cardiology", "renal", "geriatrics", "emergency", "endocrine"]
ANY = ["cardiology", "renal", "endocrine", "respiratory", "gi", "neuro", "psych", "oncology", "infection", "msk",
       "dermatology", "geriatrics", "emergency"]

# "labs": (analyte, low, high) in the conventional unit; the value is drawn per note.
LAB_SCENARIOS: List[Dict] = [
    {"id": "lab-k-high-combo", "areas": CARDIO, "labs": [("potassium", 5.5, 6.9), ("egfr", 15, 29)],
     "meds": [LISINOPRIL, SPIRONOLACTONE, FUROSEMIDE],
     "alerts": [_a(LAB, "major", "Lisinopril", "Spironolactone"),
                _a("drug_drug_interaction", "major", "Lisinopril", "Spironolactone"),
                _a("renal_dose_adjustment", "contraindicated", "Spironolactone")]},
    {"id": "lab-k-borderline-two-drugs", "areas": CARDIO + ["infection"], "labs": [("potassium", 5.1, 5.4)],
     "meds": [LOSARTAN, KCL], "alerts": [_a(LAB, "major", "Losartan", "Potassium chloride")]},
    {"id": "lab-k-borderline-one-drug", "areas": CARDIO, "labs": [("potassium", 5.1, 5.4), ("egfr", 65, 100)],
     "meds": [VALSARTAN], "alerts": [_a(LAB, "moderate", "Valsartan")]},
    {"id": "lab-k-trimethoprim", "areas": ["infection", "renal", "emergency", "geriatrics"],
     "labs": [("potassium", 5.6, 6.4)], "meds": [TRIMETHOPRIM, ENALAPRIL],
     "alerts": [_a(LAB, "major", "Trimethoprim", "Enalapril")]},
    {"id": "lab-k-normal-control", "areas": CARDIO, "labs": [("potassium", 3.8, 4.8), ("sodium", 136, 144)],
     "meds": [LISINOPRIL, FUROSEMIDE], "alerts": []},
    {"id": "lab-inr-warfarin", "areas": ["cardiology", "emergency", "geriatrics", "neuro", "oncology"],
     "labs": [("inr", 4.2, 9.0)], "meds": [WARFARIN], "alerts": [_a(LAB, "major", "Warfarin")]},
    {"id": "lab-inr-warfarin-nsaid", "areas": ["msk", "emergency", "cardiology"], "labs": [("inr", 4.2, 8.0)],
     "meds": [WARFARIN, IBUPROFEN], "alerts": [_a(LAB, "major", "Warfarin", "Ibuprofen"),
                                               _a("drug_drug_interaction", "major", "Warfarin", "Ibuprofen")]},
    {"id": "lab-inr-therapeutic-control", "areas": ["cardiology", "neuro", "geriatrics", "oncology"],
     "labs": [("inr", 2.0, 3.0)], "meds": [WARFARIN], "alerts": []},
    {"id": "lab-inr-doac", "areas": ["cardiology", "neuro", "oncology", "emergency"], "labs": [("inr", 2.2, 3.5)],
     "meds": [APIXABAN], "alerts": [_a(LAB, "moderate", "Apixaban")]},
    {"id": "lab-na-ssri", "areas": ["psych", "neuro", "geriatrics", "oncology"], "labs": [("sodium", 114, 124)],
     "meds": [ESCITALOPRAM], "alerts": [_a(LAB, "major", "Escitalopram")]},
    {"id": "lab-na-moderate-thiazide", "areas": ["cardiology", "endocrine", "geriatrics", "emergency"],
     "labs": [("sodium", 125, 129)], "meds": [HCTZ], "alerts": [_a(LAB, "moderate", "Hydrochlorothiazide")]},
    {"id": "lab-na-normal-control", "areas": ["psych", "neuro"], "labs": [("sodium", 136, 144)],
     "meds": [SERTRALINE], "alerts": []},
    {"id": "lab-alt-statin", "areas": ["gi", "cardiology", "endocrine"], "labs": [("alt", 130, 600)],
     "meds": [ATORVASTATIN], "alerts": [_a("hepatic_dose_adjustment", "moderate", "Atorvastatin")]},
    {"id": "lab-alt-isoniazid", "areas": ["infection", "respiratory", "gi"], "labs": [("alt", 210, 900), ("ast", 210, 800)],
     "meds": [ISONIAZID], "alerts": [_a("hepatic_dose_adjustment", "major", "Isoniazid")]},
    {"id": "lab-alt-amiodarone", "areas": ["cardiology"], "labs": [("alt", 130, 500)],
     "meds": [AMIODARONE], "alerts": [_a("hepatic_dose_adjustment", "major", "Amiodarone")]},
    {"id": "lab-alt-mild-control", "areas": ["gi", "endocrine", "respiratory"], "labs": [("alt", 20, 90)],
     "meds": [ATORVASTATIN], "alerts": []},
    {"id": "lab-egfr-metformin-low", "areas": ["renal", "endocrine", "geriatrics"], "labs": [("egfr", 12, 29)],
     "meds": [METFORMIN], "alerts": [_a("renal_dose_adjustment", "contraindicated", "Metformin")]},
    {"id": "lab-egfr-metformin-mid", "areas": ["renal", "endocrine"], "labs": [("egfr", 31, 44)],
     "meds": [METFORMIN], "alerts": [_a("renal_dose_adjustment", "moderate", "Metformin")]},
    {"id": "lab-hcg-isotretinoin", "areas": ["dermatology", "emergency"], "labs": [("hcg", 1, 1)], "patient": WOMAN,
     "meds": [ISOTRETINOIN], "alerts": [_a("pregnancy_lactation_risk", "contraindicated", "Isotretinoin")]},
    {"id": "lab-hcg-valsartan", "areas": ["cardiology", "endocrine", "emergency"], "labs": [("hcg", 1, 1)],
     "patient": WOMAN, "meds": [VALSARTAN], "alerts": [_a("pregnancy_lactation_risk", "major", "Valsartan")]},
    {"id": "lab-hcg-negative-control", "areas": ["dermatology", "emergency", "neuro"], "labs": [("hcg", 0, 0)],
     "patient": WOMAN, "meds": [LISINOPRIL], "alerts": []},
]
for _s in LAB_SCENARIOS:
    for _k, _v in (("header", []), ("dx", []), ("future", []), ("patient", {})):
        _s.setdefault(_k, _v)

# Phase 2 rule of a FUTURE scenario -> the alert now expected. QTc has no entry: still a gap.
_FUTURE_ALERT = {"hyperkalaemia_potassium_raising_drugs": LAB, "supratherapeutic_inr_anticoagulant": LAB,
                 "hyponatraemia_ssri_thiazide": LAB, "hepatic_impairment_caution": "hepatic_dose_adjustment",
                 "pregnancy_test_teratogen": "pregnancy_lactation_risk"}

# analyte -> (label variants, conventional unit, SI unit, SI factor, range for a value no drug rule depends on)
LABS = {
    "creatinine": (["Creatinine", "S. creatinine", "Cr", "Serum creatinine", "S.Cr"], "mg/dL", "µmol/L", 88.42, (0.6, 1.1)),
    "egfr": (["eGFR", "GFR", "eGFR (CKD-EPI)"], "mL/min/1.73m2", "mL/min", None, (65, 110)),
    "potassium": (["K+", "K", "Potassium", "Serum potassium", "S. K+"], "mEq/L", "mmol/L", 1.0, (3.6, 5.0)),
    "sodium": (["Na+", "Na", "Sodium", "Serum sodium"], "mEq/L", "mmol/L", 1.0, (136, 144)),
    "glucose": (["Glucose", "RBS", "FBS", "Random blood sugar"], "mg/dL", "mmol/L", 1 / 18.0, (60, 340)),
    "hba1c": (["HbA1c", "A1c", "HBA1C"], "%", "mmol/mol", None, (4.8, 12.5)),
    "inr": (["INR", "PT/INR"], "", "", None, (0.9, 1.2)),
    "alt": (["ALT", "SGPT", "ALT (SGPT)"], "U/L", "IU/L", 1.0, (10, 40)),
    "ast": (["AST", "SGOT"], "U/L", "IU/L", 1.0, (10, 38)),
    "platelets": (["Platelets", "PLT", "Platelet count"], "x10^9/L", "/µL", 1000.0, (40, 520)),
    "hemoglobin": (["Hb", "Hemoglobin", "Haemoglobin", "Hgb"], "g/dL", "g/L", 10.0, (6.5, 17.0)),
    "hcg": (["Urine pregnancy test", "Beta-hCG", "UPT", "Pregnancy test"], "", "", None, (0, 0)),
}
_RANGES = {"potassium": "3.5-5.0", "sodium": "135-145", "creatinine": "0.6-1.2", "alt": "0-40", "ast": "0-40",
           "hemoglobin": "12-16", "platelets": "150-400", "inr": "0.8-1.2"}
_WHOLE = ("egfr", "sodium", "glucose", "alt", "ast", "platelets")
FORMATS = ("lines", "inline", "ranges", "cells", "sentence")


def pick_scenario(area: str, rng: random.Random) -> Dict:
    """Half the scenarios are lab scenarios of the area; the rest are the existing ones, with their FUTURE alerts
    now expected."""
    labs = [s for s in LAB_SCENARIOS if area in s["areas"]]
    old = SC.for_area(area)
    if labs and (rng.random() < 0.65 or not old):
        s = dict(rng.choice(labs))
        s["labs"] = [(a, _draw(a, lo, hi, rng)) for a, lo, hi in s["labs"]]
        return s
    if not old:
        return None
    s = dict(rng.choice(old))
    promoted = [f for f in s["future"] if f["rule"] in _FUTURE_ALERT]
    s["alerts"] = list(s["alerts"]) + [_a(_FUTURE_ALERT[f["rule"]], f["min_severity"], *f["drugs"]) for f in promoted]
    s["future"] = [f for f in s["future"] if f["rule"] not in _FUTURE_ALERT]
    return s


def _draw(analyte: str, lo: float, hi: float, rng: random.Random) -> float:
    if analyte == "hcg":
        return float(lo)
    return float(rng.randint(round(lo), round(hi))) if analyte in _WHOLE else round(rng.uniform(lo, hi), 1)


def extra_labs(taken: set, n: int, rng: random.Random) -> List[Tuple[str, float]]:
    pool = [a for a in LABS if a not in taken and a != "hcg"]
    return [(a, _draw(a, *LABS[a][4], rng)) for a in rng.sample(pool, min(n, len(pool)))]


def _parts(analyte: str, value: float, style: str, rng: random.Random) -> Tuple[str, str, str]:
    """(label, shown value, unit) in the note's unit style."""
    labels, conv, si, factor, _ = LABS[analyte]
    label = rng.choice(labels)
    if analyte == "hcg":
        return label, rng.choice(["positive", "Positive", "+ve"] if value else ["negative", "Negative", "-ve"]), ""
    if style == "mixed":
        style = rng.choice(["conventional", "si", "missing"])
    if style == "si" and analyte == "hba1c":
        return label, str(round((value - 2.15) * 10.929)), si
    if style == "si" and factor:
        v = value * factor
        return label, (f"{v:.0f}" if v >= 20 or factor >= 10 else f"{v:.1f}"), si
    return label, f"{value:g}", conv if style != "missing" else ""


def add_lab_lines(doc, lab_items, spec, truth, rng: random.Random) -> None:
    """Writes the lab section in one of FORMATS and records each value's span and unit."""
    fmt = "cells" if spec.layout == "table" else rng.choice([f for f in FORMATS if f != "cells"])
    truth.lab_format = fmt
    rows = [(a, v, *_parts(a, v, spec.unit_style, rng)) for a, v in lab_items]

    def record(a, v, unit, text, start):
        truth.labs.append({"analyte": a, "value": v, "unit": unit, "text": text, "start": start,
                           "end": start + len(text)})

    if fmt == "inline":
        lead = rng.choice(["Labs: ", "Labs today: ", "Bloods - ", ""])
        texts = [f"{lb}{': ' if a == 'hcg' else ' '}{shown} {u}".rstrip() for a, v, lb, shown, u in rows]
        s = doc.add(lead + ", ".join(texts)) + len(lead)
        for (a, v, _, _, u), t in zip(rows, texts):
            record(a, v, u, t, s)
            s += len(t) + 2
        return
    for a, v, lb, shown, u in rows:
        ref = _RANGES.get(a) if spec.unit_style in ("conventional", "missing") else None
        if fmt == "cells":
            text = " | ".join(x for x in (lb, shown, u, ref) if x)
            record(a, v, u, text, doc.add(f"| {text} |") + 2)
        elif fmt == "sentence" and a != "hcg":
            text = f"{lb} {rng.choice(['was', 'is', 'of', 'came back at'])} {shown} {u}".rstrip()
            record(a, v, u, text, doc.add(text + rng.choice([" today.", "."])))
        else:
            sep = rng.choice([": ", " ", " = ", " - "]) if a != "hcg" else ": "
            text = f"{lb}{sep}{shown} {u}".rstrip() + (f" ({ref})" if fmt == "ranges" and ref else "")
            record(a, v, u, text, doc.add(text))
