"""
Alert scenarios for the robustness corpus (docs/adr/0006-robustness-harness.md).

Expected alerts come ONLY from knowledge the system already has, at the severity its rule emits:
data/safety_rules/ddi_rules.json, allergy_cross_reactivity.json, contraindications.json,
data/knowledge/drug_knowledge.json (max dose, renal thresholds) and clinical_checks.json
(pregnancy, hepatic, Beers, paediatric mg/kg). The synthetic_v1 SEVERE_SCENARIOS are reused as is.

FUTURE scenarios describe lab-aware rules the system does not have yet (Phase 2). Their expected
alerts live in Truth.future_alerts only: they are reported as a knowledge gap and never counted in
existing metrics (severe_alert_recall stays comparable).

Lab items are (analyte, value) pairs; the generator renders them in the note's unit style.
"""
from typing import Dict, List

from src.evaluation.schema import GoldAlert
from src.evaluation.synthetic import SEVERE_SCENARIOS, _m


def _a(alert_type: str, severity: str, *drugs: str) -> GoldAlert:
    return GoldAlert(alert_type=alert_type, min_severity=severity, drugs=list(drugs))


# Areas each synthetic_v1 severe scenario belongs to (same order as SEVERE_SCENARIOS).
_V1_AREAS = [
    ["infection", "cardiology"], ["cardiology"], ["cardiology"], ["infection", "msk"],
    ["msk", "cardiology"], ["msk", "cardiology"], ["psych"], ["psych", "infection"],
    ["cardiology", "renal"], ["cardiology", "renal"], ["cardiology", "renal"], ["cardiology"],
    ["psych"], ["infection", "emergency"], ["infection", "dermatology"], ["msk", "emergency"],
    ["emergency"], ["renal", "endocrine"], ["respiratory"],
]
assert len(_V1_AREAS) == len(SEVERE_SCENARIOS)


def _v1(sc: dict, areas: List[str], i: int) -> Dict:
    labs, header = [], []
    for h in sc.get("header", []):
        if h.lower().startswith("egfr"):
            labs.append(("egfr", float(h.split(":")[1].split()[0])))
        else:
            header.append(h)
    return {"id": f"v1-{i:02d}", "areas": areas, "header": header, "labs": labs, "meds": list(sc["meds"]),
            "dx": list(sc.get("dx", [])), "alerts": list(sc["alerts"]), "future": [], "patient": {}}


LISINOPRIL = _m("Tab", "Lisinopril", "Lisinopril", 10, "mg", "OD", 1, 30)
WARFARIN = _m("Tab", "Warfarin", "Warfarin", 5, "mg", "OD", 1, 30)
SPIRONOLACTONE = _m("Tab", "Spironolactone", "Spironolactone", 25, "mg", "OD", 1, 30)
METFORMIN = _m("Tab", "Metformin", "Metformin", 500, "mg", "BD", 2, 30)
IBUPROFEN = _m("Tab", "Ibuprofen", "Ibuprofen", 400, "mg", "TDS", 3, 5)
SERTRALINE = _m("Tab", "Sertraline", "Sertraline", 50, "mg", "OD", 1, 30)
ATORVASTATIN = _m("Tab", "Atorvastatin", "Atorvastatin", 40, "mg", "HS", 1, 30)
AMIODARONE = _m("Tab", "Amiodarone", "Amiodarone", 200, "mg", "OD", 1, 30)
FUROSEMIDE = _m("Tab", "Furosemide", "Furosemide", 40, "mg", "OD", 1, 30)
PARACETAMOL = _m("Tab", "Paracetamol", "Acetaminophen", 500, "mg", "TDS", 3, 5)

NEW: List[Dict] = [
    # clinical_checks.json pregnancy: RAS blockers major (boxed warning), warfarin contraindicated
    {"id": "preg-lisinopril", "areas": ["obstetrics"], "meds": [LISINOPRIL],
     "alerts": [_a("pregnancy_lactation_risk", "major", "Lisinopril")]},
    {"id": "preg-warfarin", "areas": ["obstetrics"], "meds": [WARFARIN],
     "alerts": [_a("pregnancy_lactation_risk", "contraindicated", "Warfarin")]},
    # clinical_checks.json hepatic: acetaminophen with documented liver disease (moderate)
    {"id": "hepatic-paracetamol", "areas": ["gi"], "dx": [("Liver cirrhosis", "K74.60")], "meds": [PARACETAMOL],
     "alerts": [_a("hepatic_dose_adjustment", "moderate", "Acetaminophen")]},
    # clinical_checks.json Beers (age >= 65), moderate
    {"id": "beers-diphenhydramine", "areas": ["geriatrics"], "patient": {"age": (70, 95)},
     "meds": [_m("Tab", "Diphenhydramine", "Diphenhydramine", 25, "mg", "HS", 1, 10)],
     "alerts": [_a("geriatric_risk_beers", "moderate", "Diphenhydramine")]},
    # clinical_checks.json paediatric mg/kg: 500 mg for 15 kg = 33 mg/kg per dose > 15 (major)
    {"id": "paed-paracetamol-overdose", "areas": ["paediatrics"], "patient": {"age": (3, 6)},
     "header": ["Weight: 15 kg"], "meds": [PARACETAMOL],
     "alerts": [_a("maximum_dose_exceeded", "major", "Acetaminophen")]},
    # drug_knowledge.json max daily dose ibuprofen 2400 mg: 800 mg QID = 3200 mg (major)
    {"id": "maxdose-ibuprofen", "areas": ["msk"], "meds": [_m("Tab", "Ibuprofen", "Ibuprofen", 800, "mg", "QID", 4, 5)],
     "alerts": [_a("maximum_dose_exceeded", "major", "Ibuprofen")]},
    # drug_knowledge.json metformin renal_warning_egfr 45 (moderate) at eGFR 40
    {"id": "renal-warning-metformin", "areas": ["renal", "endocrine"], "labs": [("egfr", 40.0)],
     "dx": [("Type 2 diabetes", "E11.9")], "meds": [METFORMIN],
     "alerts": [_a("renal_dose_adjustment", "moderate", "Metformin")]},
    # contraindications.json: ibuprofen with peptic ulcer disease (major)
    {"id": "dd-ibuprofen-pud", "areas": ["gi"], "dx": [("Peptic ulcer disease", "K27.9")], "meds": [IBUPROFEN],
     "alerts": [_a("drug_disease_contraindication", "major", "Ibuprofen")]},
    # contraindications.json: spironolactone with CKD stage 4 (contraindicated)
    {"id": "dd-spironolactone-ckd4", "areas": ["renal"], "dx": [("Chronic kidney disease stage 4", "N18.4")],
     "meds": [SPIRONOLACTONE], "alerts": [_a("drug_disease_contraindication", "contraindicated", "Spironolactone")]},
]

# Phase 2 targets: no lab-aware rule exists yet. Existing alerts that do apply stay in "alerts".
FUTURE: List[Dict] = [
    {"id": "future-hyperkalaemia", "areas": ["renal", "cardiology"], "labs": [("potassium", 6.2), ("egfr", 22.0)],
     "meds": [LISINOPRIL, SPIRONOLACTONE, FUROSEMIDE],
     "alerts": [_a("drug_drug_interaction", "major", "Lisinopril", "Spironolactone"),
                _a("renal_dose_adjustment", "contraindicated", "Spironolactone")],
     "future": [{"rule": "hyperkalaemia_potassium_raising_drugs", "min_severity": "major",
                 "drugs": ["Lisinopril", "Spironolactone"]}]},
    {"id": "future-inr-warfarin", "areas": ["cardiology", "emergency"], "labs": [("inr", 4.8)], "meds": [WARFARIN],
     "future": [{"rule": "supratherapeutic_inr_anticoagulant", "min_severity": "major", "drugs": ["Warfarin"]}]},
    {"id": "future-hyponatraemia-ssri", "areas": ["psych", "geriatrics"], "labs": [("sodium", 124.0)],
     "meds": [SERTRALINE],
     "future": [{"rule": "hyponatraemia_ssri_thiazide", "min_severity": "major", "drugs": ["Sertraline"]}]},
    {"id": "future-alt-statin", "areas": ["gi", "cardiology"], "labs": [("alt", 320.0)], "meds": [ATORVASTATIN],
     "future": [{"rule": "hepatic_impairment_caution", "min_severity": "moderate", "drugs": ["Atorvastatin"]}]},
    {"id": "future-qtc-amiodarone", "areas": ["cardiology"], "labs": [("qtc", 520.0)], "meds": [AMIODARONE],
     "future": [{"rule": "qtc_prolongation", "min_severity": "major", "drugs": ["Amiodarone"]}]},
    {"id": "future-positive-hcg-warfarin", "areas": ["obstetrics", "emergency"], "labs": [("hcg", 1.0)],
     "patient": {"sex": "F", "age": (20, 40), "pregnant": False}, "meds": [WARFARIN],
     "future": [{"rule": "pregnancy_test_teratogen", "min_severity": "contraindicated", "drugs": ["Warfarin"]}]},
]

SCENARIOS: List[Dict] = ([_v1(sc, a, i) for i, (sc, a) in enumerate(zip(SEVERE_SCENARIOS, _V1_AREAS))]
                         + NEW + FUTURE)
for _s in SCENARIOS:
    for _k, _v in (("header", []), ("labs", []), ("dx", []), ("alerts", []), ("future", []), ("patient", {})):
        _s.setdefault(_k, _v)


def for_area(area: str) -> List[Dict]:
    return [s for s in SCENARIOS if area in s["areas"]]
