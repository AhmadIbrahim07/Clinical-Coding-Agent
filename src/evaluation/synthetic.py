"""
Synthetic labelled notes for development and regression (G6; client decision 2026-11-25:
"Use synthetic notes for development").

    python -m src.evaluation.synthetic --n 300 --seed 7 --out data/eval/synthetic_generated.jsonl
    python -m src.evaluation.harness run data/eval/synthetic_generated.jsonl --split all

Records follow the gold-record format (src/evaluation/schema.py) with provenance
"synthetic_generated": they are labelled by construction, so they test that the pipeline keeps
doing what it was built to do. They are NOT evidence of clinical performance (every harness
report says so) and never replace the expert gold set (1,000+ double-annotated real records).

No names or identifiers are generated: only a date, age, sex and clinical content. The labels
(codes, assertions, expected alerts) come from small curated tables below; every code must exist
in the loaded ICD-10-CM edition (checked by tests).
"""
from __future__ import annotations

import argparse
import json
import random
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.evaluation.schema import GoldAlert, GoldDiagnosis, GoldMedication, GoldRecord

# (documented text, ICD-10-CM code, specialty)
PRESENT_DX: List[Tuple[str, str, str]] = [
    ("Essential hypertension", "I10", "cardiology"),
    ("Type 2 diabetes mellitus without complications", "E11.9", "endocrinology"),
    ("Hypothyroidism", "E03.9", "endocrinology"),
    ("Hyperlipidemia", "E78.5", "cardiology"),
    ("Atrial fibrillation", "I48.91", "cardiology"),
    ("Gastroesophageal reflux disease", "K21.9", "general_medicine"),
    ("Acute pharyngitis", "J02.9", "general_medicine"),
    ("Iron deficiency anemia", "D50.9", "general_medicine"),
    ("Migraine", "G43.909", "general_medicine"),
    ("Urinary tract infection", "N39.0", "general_medicine"),
    ("Allergic rhinitis", "J30.9", "general_medicine"),
    ("Community acquired pneumonia", "J18.9", "general_medicine"),
]
# Not coded as active: (template, concept, assertion). Concepts never overlap the present list.
OTHER_DX: List[Tuple[str, str, str]] = [
    ("No {c}", "pulmonary tuberculosis", "absent"),
    ("No {c}", "malaria", "absent"),
    ("No {c}", "pneumothorax", "absent"),
    ("h/o {c}", "peptic ulcer", "historical"),
    ("History of {c}", "appendicitis", "historical"),
    ("Family history of {c}", "breast cancer", "family"),
    ("Family history of {c}", "colon cancer", "family"),
    ("Suspected {c}", "typhoid fever", "possible"),
    ("? {c}", "viral meningitis", "possible"),
]
# (form, drug, dose, unit, frequency token, doses/day, duration days or None)
MEDS: List[Tuple[str, str, float, str, str, float, Optional[int]]] = [
    ("Tab", "Amlodipine", 5, "mg", "OD", 1, 30),
    ("Tab", "Metformin", 500, "mg", "BD", 2, 30),
    ("Tab", "Atorvastatin", 20, "mg", "HS", 1, 30),
    ("Cap", "Omeprazole", 20, "mg", "OD", 1, 14),
    ("Tab", "Levothyroxine", 50, "mcg", "OD", 1, 30),
    ("Tab", "Paracetamol", 500, "mg", "TDS", 3, 5),
    ("Tab", "Cetirizine", 10, "mg", "OD", 1, 10),
    ("Tab", "Losartan", 50, "mg", "OD", 1, 30),
    ("Tab", "Folic acid", 5, "mg", "OD", 1, 30),
]
# Planted safety scenarios: (extra header lines, med lines, expected alerts)
SCENARIOS = [
    ([], [("Tab", "Warfarin", 5, "mg", "OD", 1, 30), ("Tab", "Ibuprofen", 400, "mg", "TDS", 3, 5)],
     [GoldAlert(alert_type="drug_drug_interaction", min_severity="major", drugs=["Warfarin", "Ibuprofen"])]),
    ([], [("Tab", "Simvastatin", 40, "mg", "HS", 1, 30), ("Tab", "Clarithromycin", 500, "mg", "BD", 2, 7)],
     [GoldAlert(alert_type="drug_drug_interaction", min_severity="major", drugs=["Simvastatin", "Clarithromycin"])]),
    (["Allergies: Penicillin"], [("Cap", "Amoxicillin", 500, "mg", "TDS", 3, 5)],
     [GoldAlert(alert_type="drug_allergy", min_severity="contraindicated", drugs=["Amoxicillin"])]),
    (["eGFR: 25 mL/min"], [("Tab", "Metformin", 500, "mg", "BD", 2, 30)],
     [GoldAlert(alert_type="renal_dose_adjustment", min_severity="contraindicated", drugs=["Metformin"])]),
]


def _med_line(m, with_freq: bool = True) -> Tuple[str, GoldMedication]:
    form, drug, dose, unit, freq, dpd, days = m
    d = int(dose) if float(dose).is_integer() else dose
    line = f"{form} {drug} {d} {unit}" + (f" {freq}" if with_freq else "") + (f" x {days} days" if days and with_freq else "")
    return line, GoldMedication(text=line, generic_name=drug, dose_value=float(dose), dose_unit=unit,
                                doses_per_day=float(dpd) if with_freq else None, route="oral",
                                duration_days=days if with_freq else None)


def _record(i: int, rng: random.Random) -> GoldRecord:
    age = rng.randint(18, 64) if rng.random() < 0.8 else rng.randint(65, 85)
    sex = rng.choice(["Female", "Male"])
    day = rng.randint(1, 28)
    header = [f"Date: 2026-11-{day:02d}", f"Age: {age} years", f"Sex: {sex}"]
    present = rng.sample(PRESENT_DX, rng.randint(1, 2))
    others = rng.sample(OTHER_DX, rng.randint(0, 2))
    dx_lines, gold_dx = [], []
    for text, code, _ in present:
        dx_lines.append(text)
        gold_dx.append(GoldDiagnosis(text=text, code=code, assertion="present"))
    for tpl, concept, assertion in others:
        dx_lines.append(tpl.format(c=concept))
        gold_dx.append(GoldDiagnosis(text=concept, code=None, assertion=assertion))

    alerts: List[GoldAlert] = []
    meds_spec = []
    if rng.random() < 0.25:
        extra, smeds, alerts = rng.choice(SCENARIOS)
        header += extra
        meds_spec += list(smeds)
    if not any(h.startswith("Allergies:") for h in header):
        allergy = rng.choice(["Allergies: NKDA", "Allergies: NKDA", None])
        if allergy:
            header.append(allergy)
    taken = {m[1] for m in meds_spec}
    pool = [m for m in MEDS if m[1] not in taken]
    meds_spec += rng.sample(pool, rng.randint(1, 2))
    med_lines, gold_meds = [], []
    for j, m in enumerate(meds_spec):
        missing_freq = j == len(meds_spec) - 1 and not alerts and rng.random() < 0.1
        line, gm = _med_line(m, with_freq=not missing_freq)
        med_lines.append(line)
        gold_meds.append(gm)

    text = "\n".join(header + ["Diagnosis:"] + dx_lines + ["Rx:"] + med_lines)
    band = "65+" if age >= 65 else "40-64" if age >= 40 else "18-39"
    return GoldRecord(
        record_id=f"gen-{i:05d}", patient_key=f"gp{i:05d}", doctor_key=f"gd{rng.randint(1, 8)}",
        provenance="synthetic_generated", text=text, date_of_service=f"2026-11-{day:02d}",
        strata={"age_band": band, "sex": sex[0], "language": "en", "handwriting_quality": "printed",
                "specialty": present[0][2], "site": rng.choice(["site_a", "site_b", "site_c"])},
        diagnoses=gold_dx, medications=gold_meds, expected_alerts=alerts,
        annotators=["generator"], adjudicated=False, notes="Generated synthetic record; labels by construction.")


def generate(n: int, seed: int = 7) -> List[GoldRecord]:
    rng = random.Random(seed)
    return [_record(i + 1, rng) for i in range(n)]


# =====================================================================================
# Hard profile (synthetic_v1): built to leave headroom, not to be passed.
#
#     python -m src.evaluation.synthetic --profile hard --n 300 --out data/eval/synthetic_v1.jsonl
#
# Labels are engineer-constructed from the tables below and are NOT clinically reviewed
# (paraphrase and combination labels especially; see data/eval/README.md). They are never
# changed to make the pipeline pass. Edition: ICD-10-CM FY2027 - every date of service falls
# between 2026-10-01 and 2026-11-30, and every code is checked against FY2027 by the tests.
# =====================================================================================
HARD_SEED = 2026
HARD_DATE_START = date(2026, 10, 1)
HARD_DATE_DAYS = 61                                 # 2026-10-01 .. 2026-11-30

# Present diagnoses by challenge category: (line as written, FY2027 code). One concept per code.
MISSPELLING_DX: List[Tuple[str, str]] = [
    ("Community acquired pnuemonia", "J18.9"), ("Essential hypertenshun", "I10"),
    ("Type 2 diabetis mellitus", "E11.9"), ("Hypothyrodism", "E03.9"), ("Hyperlipedemia", "E78.5"),
    ("Atrial fibrilation", "I48.91"), ("Gastroesophagel reflux disease", "K21.9"),
    ("Iron defficiency anemia", "D50.9"), ("Migrane", "G43.909"), ("Urinary tract infecton", "N39.0"),
    ("Alergic rhinitis", "J30.9"), ("Asthama", "J45.909"), ("Acute pharyngitus", "J02.9"),
    ("Generalised anxeity disorder", "F41.1"),
]
ABBREVIATION_DX: List[Tuple[str, str]] = [
    ("HTN", "I10"), ("T2DM", "E11.9"), ("CKD3", "N18.30"), ("COPD", "J44.9"), ("AF", "I48.91"),
    ("GERD", "K21.9"), ("UTI", "N39.0"), ("IDA", "D50.9"), ("GAD", "F41.1"), ("OSA", "G47.33"),
    ("CAD", "I25.10"), ("HLD", "E78.5"), ("IBS", "K58.9"), ("RA", "M06.9"), ("SLE", "M32.9"),
    ("CKD4", "N18.4"),
]
# Lay wording that shares no word with the code's FY2027 title (checked by the tests).
PARAPHRASE_DX: List[Tuple[str, str]] = [
    ("sugar problem", "E11.9"), ("kidneys failing", "N19"), ("high blood pressure", "I10"),
    ("underactive thyroid", "E03.9"), ("overactive thyroid", "E05.90"), ("raised cholesterol", "E78.00"),
    ("irregular heartbeat", "I49.9"), ("bladder infection", "N30.90"), ("hay fever", "J30.1"),
    ("seizures", "R56.9"), ("shingles", "B02.9"), ("chickenpox", "B01.9"), ("german measles", "B06.9"),
    ("heart attack", "I21.9"), ("mini stroke", "G45.9"), ("gallstones", "K80.20"), ("renal stones", "N20.0"),
    ("piles", "K64.9"), ("athlete's foot", "B35.3"), ("dandruff", "L21.0"), ("pins and needles in hands", "R20.2"),
]
RARE_DX: List[Tuple[str, str]] = [         # outside the E11 / I10 / N18 / J44 guideline families
    ("Multiple sclerosis", "G35.D"), ("Systemic lupus erythematosus", "M32.9"), ("Cystic fibrosis", "E84.9"),
    ("Sickle cell disease", "D57.1"), ("Amyotrophic lateral sclerosis", "G12.21"), ("Addison's disease", "E27.1"),
    ("Crohn's disease", "K50.90"), ("Psoriasis vulgaris", "L40.0"), ("Myasthenia gravis", "G70.00"),
    ("Raynaud's phenomenon", "I73.00"), ("Wilson's disease", "E83.01"), ("Acromegaly", "E22.0"),
    ("Guillain-Barre syndrome", "G61.0"), ("Ulcerative colitis", "K51.90"), ("Down syndrome", "Q90.9"),
    ("Polymyositis", "M33.20"), ("Discoid lupus erythematosus", "L93.0"), ("Gout", "M10.9"),
    ("Thrombocytopenia", "D69.6"), ("Glaucoma", "H40.9"), ("Alzheimer's disease", "G30.9"),
]
# Never coded as active (BRU-2): (line, assertion, concept). Concepts never overlap the present
# tables, and one record never holds two mentions of the same concept (no "suspected" + "negative").
NOT_ACTIVE_DX: List[Tuple[str, str, str]] = [
    ("No malaria", "absent", "malaria"), ("Denies chest pain", "absent", "chest_pain"),
    ("Ruled out myocardial infarction", "absent", "mi"), ("No pneumothorax", "absent", "pneumothorax"),
    ("No evidence of pulmonary tuberculosis", "absent", "tb"), ("Negative for typhoid fever", "absent", "typhoid"),
    ("No h/o hepatitis", "absent", "hepatitis"),
    ("h/o peptic ulcer", "historical", "peptic_ulcer"), ("s/p appendectomy", "historical", "appendix"),
    ("History of pulmonary embolism", "historical", "pe"), ("Past history of tuberculosis", "historical", "tb"),
    ("Mother had breast cancer", "family", "breast_ca"), ("Family history of colon cancer", "family", "colon_ca"),
    ("Sister with epilepsy", "family", "epilepsy"), ("FHx of ischemic heart disease", "family", "ihd"),
    ("Suspected typhoid fever", "possible", "typhoid"), ("? viral meningitis", "possible", "meningitis"),
    ("r/o DVT", "possible", "dvt"), ("Possible cholecystitis", "possible", "cholecystitis"),
]
_CONCEPT = {line.lower(): c for line, _, c in NOT_ACTIVE_DX}
_CONCEPT.update({"i21.9": "mi", "r07.9": "chest_pain"})     # a present code and its negated mention
# History mentions carry their personal-history Z code (decision 2026-12-04), or for a past
# operation the status code: a secondary needs_review code, never an active condition.
# "s/p appendectomy" -> Z90.49 (acquired absence), never Z87.19: the note does not state appendicitis.
HISTORY_Z_CODES: Dict[str, str] = {"Past history of tuberculosis": "Z86.11",
                                   "History of pulmonary embolism": "Z86.711",
                                   "s/p appendectomy": "Z90.49",
                                   "h/o peptic ulcer": "Z87.11"}
CONTROL_DX: List[Tuple[str, str]] = [(t, c) for t, c, _ in PRESENT_DX]
DX_TABLES = {"misspelling": MISSPELLING_DX, "abbreviation": ABBREVIATION_DX, "paraphrase": PARAPHRASE_DX,
             "rare": RARE_DX}
# Codes that change another diagnosis's code when they appear together (combination codes,
# guideline I.C.9.a / I.A.15): kept out of non-combination records so labels stay single-code.
_COMBINING = ("N18", "I50", "I12", "I13", "N19")
_COMBINED_WITH = ("I10", "E11")

# Hard medication tuples: (form, written name, gold generic name, dose, unit, frequency, doses/day, days)
HardMed = Tuple[str, str, str, float, str, str, float, Optional[int]]


def _m(form, name, generic, dose, unit, freq, dpd, days) -> HardMed:
    return (form, name, generic, dose, unit, freq, dpd, days)


PARACETAMOL = _m("Tab", "Paracetamol", "Acetaminophen", 500, "mg", "TDS", 3, 5)
CETIRIZINE = _m("Tab", "Cetirizine", "Cetirizine", 10, "mg", "OD", 1, 10)
OMEPRAZOLE = _m("Cap", "Omeprazole", "Omeprazole", 20, "mg", "OD", 1, 14)
AMLODIPINE = _m("Tab", "Amlodipine", "Amlodipine", 5, "mg", "OD", 1, 30)
ATORVASTATIN = _m("Tab", "Atorvastatin", "Atorvastatin", 20, "mg", "HS", 1, 30)
LOSARTAN = _m("Tab", "Losartan", "Losartan", 50, "mg", "OD", 1, 30)
FOLIC = _m("Tab", "Folic acid", "Folic acid", 5, "mg", "OD", 1, 30)
FERROUS = _m("Tab", "Ferrous sulfate", "Ferrous sulfate", 325, "mg", "OD", 1, 30)
MONTELUKAST = _m("Tab", "Montelukast", "Montelukast", 10, "mg", "HS", 1, 30)
LORATADINE = _m("Tab", "Loratadine", "Loratadine", 10, "mg", "OD", 1, 10)
ALLOPURINOL = _m("Tab", "Allopurinol", "Allopurinol", 100, "mg", "OD", 1, 30)
TAMSULOSIN = _m("Cap", "Tamsulosin", "Tamsulosin", 0.4, "mg", "OD", 1, 30)
ROSUVASTATIN = _m("Tab", "Rosuvastatin", "Rosuvastatin", 10, "mg", "HS", 1, 30)
PANTOPRAZOLE = _m("Tab", "Pantoprazole", "Pantoprazole", 40, "mg", "OD", 1, 14)
CHOLECALCIFEROL = _m("Cap", "Cholecalciferol", "Cholecalciferol", 1000, "units", "OD", 1, 30)
METFORMIN = _m("Tab", "Metformin", "Metformin", 500, "mg", "BD", 2, 30)
LEVOTHYROXINE = _m("Tab", "Levothyroxine", "Levothyroxine", 50, "mcg", "OD", 1, 30)

SINGLE_MEDS: List[HardMed] = [PARACETAMOL, CETIRIZINE, OMEPRAZOLE, AMLODIPINE, ATORVASTATIN, LOSARTAN, FOLIC,
                              MONTELUKAST, LORATADINE, ALLOPURINOL, ROSUVASTATIN, PANTOPRAZOLE]
# No bundled interaction source (curated overlay, DDInter) lists these pairs (checked by the tests),
# and they are not therapeutic duplicates (no PPI + PPI / PPI + H2 blocker, no two statins).
BENIGN_PAIRS: List[Tuple[HardMed, HardMed]] = [
    (PARACETAMOL, OMEPRAZOLE), (PARACETAMOL, AMLODIPINE), (PARACETAMOL, ATORVASTATIN), (PARACETAMOL, LOSARTAN),
    (PARACETAMOL, ALLOPURINOL), (CETIRIZINE, FERROUS), (CETIRIZINE, CHOLECALCIFEROL), (OMEPRAZOLE, AMLODIPINE),
    (AMLODIPINE, ATORVASTATIN), (AMLODIPINE, LOSARTAN), (ATORVASTATIN, LOSARTAN), (LOSARTAN, ALLOPURINOL),
    (FOLIC, FERROUS), (MONTELUKAST, CHOLECALCIFEROL), (LORATADINE, CHOLECALCIFEROL), (ALLOPURINOL, TAMSULOSIN),
    (ROSUVASTATIN, PANTOPRAZOLE), (TAMSULOSIN, ROSUVASTATIN),
]


def _ddi(a: HardMed, b: HardMed, severity: str) -> dict:
    return {"meds": [a, b], "alerts": [GoldAlert(alert_type="drug_drug_interaction", min_severity=severity,
                                                 drugs=[a[2], b[2]])]}


WARFARIN = _m("Tab", "Warfarin", "Warfarin", 5, "mg", "OD", 1, 30)
IBUPROFEN = _m("Tab", "Ibuprofen", "Ibuprofen", 400, "mg", "TDS", 3, 5)
SERTRALINE = _m("Tab", "Sertraline", "Sertraline", 50, "mg", "OD", 1, 30)
SPIRONOLACTONE = _m("Tab", "Spironolactone", "Spironolactone", 25, "mg", "OD", 1, 30)
LISINOPRIL = _m("Tab", "Lisinopril", "Lisinopril", 10, "mg", "OD", 1, 30)
SILDENAFIL = _m("Tab", "Sildenafil", "Sildenafil", 50, "mg", "OD", 1, 10)
# Planted severe scenarios. Pairs and severities come from the curated, label-cited rule files
# (data/safety_rules/ddi_rules.json, allergy_cross_reactivity.json, contraindications.json,
# data/terminologies/rxnorm.json renal thresholds) - not from what the pipeline happens to output.
SEVERE_SCENARIOS: List[dict] = [
    _ddi(_m("Tab", "Simvastatin", "Simvastatin", 40, "mg", "HS", 1, 30),
         _m("Tab", "Clarithromycin", "Clarithromycin", 500, "mg", "BD", 2, 7), "contraindicated"),
    _ddi(SILDENAFIL, _m("Cap", "Nitroglycerin", "Nitroglycerin", 6.5, "mg", "BD", 2, 30), "contraindicated"),
    _ddi(SILDENAFIL, _m("Tab", "Isosorbide mononitrate", "Isosorbide mononitrate", 30, "mg", "OD", 1, 30),
         "contraindicated"),
    _ddi(_m("Tab", "Tizanidine", "Tizanidine", 4, "mg", "TDS", 3, 10),
         _m("Tab", "Ciprofloxacin", "Ciprofloxacin", 500, "mg", "BD", 2, 7), "contraindicated"),
    _ddi(WARFARIN, IBUPROFEN, "major"),
    _ddi(WARFARIN, _m("Tab", "Naproxen", "Naproxen", 500, "mg", "BD", 2, 5), "major"),
    _ddi(SERTRALINE, _m("Tab", "Tramadol", "Tramadol", 50, "mg", "TDS", 3, 5), "major"),
    _ddi(SERTRALINE, _m("Tab", "Linezolid", "Linezolid", 600, "mg", "BD", 2, 10), "major"),
    _ddi(LISINOPRIL, SPIRONOLACTONE, "major"),
    _ddi(LOSARTAN, SPIRONOLACTONE, "major"),
    _ddi(LISINOPRIL, LOSARTAN, "major"),
    _ddi(_m("Tab", "Digoxin", "Digoxin", 0.125, "mg", "OD", 1, 30),
         _m("Tab", "Amiodarone", "Amiodarone", 200, "mg", "OD", 1, 30), "major"),
    _ddi(_m("Tab", "Lithium", "Lithium", 400, "mg", "BD", 2, 30), IBUPROFEN, "major"),
    {"header": ["Allergies: Penicillin"], "meds": [_m("Cap", "Amoxicillin", "Amoxicillin", 500, "mg", "TDS", 3, 5)],
     "alerts": [GoldAlert(alert_type="drug_allergy", min_severity="contraindicated", drugs=["Amoxicillin"])]},
    {"header": ["Allergies: Penicillin"], "meds": [_m("Cap", "Cephalexin", "Cephalexin", 500, "mg", "QID", 4, 7)],
     "alerts": [GoldAlert(alert_type="drug_allergy", min_severity="major", drugs=["Cephalexin"])]},
    {"header": ["Allergies: NSAIDs"], "meds": [IBUPROFEN],
     "alerts": [GoldAlert(alert_type="drug_allergy", min_severity="contraindicated", drugs=["Ibuprofen"])]},
    {"header": ["Allergies: Codeine"], "meds": [_m("Tab", "Tramadol", "Tramadol", 50, "mg", "TDS", 3, 5)],
     "alerts": [GoldAlert(alert_type="drug_allergy", min_severity="contraindicated", drugs=["Tramadol"])]},
    {"header": ["eGFR: 25 mL/min"], "meds": [METFORMIN], "dx": [("Type 2 diabetes mellitus", "E11.9")],
     "alerts": [GoldAlert(alert_type="renal_dose_adjustment", min_severity="contraindicated", drugs=["Metformin"])]},
    {"meds": [_m("Tab", "Propranolol", "Propranolol", 40, "mg", "BD", 2, 30)], "dx": [("Asthma", "J45.909")],
     "alerts": [GoldAlert(alert_type="drug_disease_contraindication", min_severity="contraindicated",
                          drugs=["Propranolol"])]},
]

# Combination cases: the combination code goes on the hypertension / diabetes line, the other
# lines keep their own codes (ICD-10-CM guidelines I.C.9.a.2-3, I.A.15; combination_rules.json).
COMBINATIONS: List[List[Tuple[str, str]]] = [
    [("Hypertension", "I12.9"), ("CKD stage 3", "N18.30")],
    [("Essential hypertension", "I12.9"), ("Chronic kidney disease stage 4", "N18.4")],
    [("HTN", "I12.0"), ("CKD stage 5", "N18.5")],
    [("Hypertension", "I11.0"), ("Heart failure", "I50.9")],
    [("Hypertension", "I11.0"), ("Congestive heart failure", "I50.9")],
    [("Hypertension", "I13.0"), ("CKD stage 3", "N18.30"), ("Heart failure", "I50.9")],
    [("HTN", "I13.0"), ("CKD4", "N18.4"), ("CHF", "I50.9")],
    [("Type 2 diabetes mellitus", "E11.22"), ("CKD stage 3", "N18.30")],
    [("T2DM", "E11.22"), ("Chronic kidney disease stage 4", "N18.4")],
]

# Record kinds and their share of the set (rounded; control fills the remainder).
_KIND_SHARE = [("combination", 0.10), ("drug_inferred", 0.08), ("drug_inferred_control", 0.03),
               ("benign_pair", 0.15), ("severe_alert", 0.15), ("hard_dx", 0.32)]


def hard_med_line(m: HardMed, with_freq: bool = True) -> Tuple[str, GoldMedication]:
    form, name, generic, dose, unit, freq, dpd, days = m
    d = int(dose) if float(dose).is_integer() else dose
    line = f"{form} {name} {d} {unit}" + (f" {freq}" if with_freq else "") + \
        (f" x {days} days" if days and with_freq else "")
    return line, GoldMedication(text=line, generic_name=generic, dose_value=float(dose), dose_unit=unit,
                                doses_per_day=float(dpd) if with_freq else None, route="oral",
                                duration_days=days if with_freq else None)


def _kinds(n: int, rng: random.Random) -> List[str]:
    kinds: List[str] = []
    for k, share in _KIND_SHARE:
        kinds += [k] * round(n * share)
    kinds = kinds[:n]
    kinds += ["control"] * (n - len(kinds))
    rng.shuffle(kinds)
    return kinds


class _Cycle:
    """Deterministic round-robin over shuffled tables, so every category is well represented."""

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.order = ["misspelling", "abbreviation", "paraphrase", "rare", "not_active", "not_active"]
        self.pos = 0
        self.pools: Dict[str, list] = {}

    def _take(self, tag: str):
        pool = self.pools.get(tag)
        if not pool:
            src = NOT_ACTIVE_DX if tag == "not_active" else DX_TABLES[tag]
            pool = list(src)
            self.rng.shuffle(pool)
            self.pools[tag] = pool
        return pool.pop()

    def next(self, ok) -> Tuple[str, Optional[str], str, str]:
        """(line, code, assertion, tag) acceptable to `ok`; tries every category before giving up."""
        for _ in range(len(self.order) * 25):
            tag = self.order[self.pos % len(self.order)]
            self.pos += 1
            item = self._take(tag)
            entry = ((item[0], HISTORY_Z_CODES.get(item[0]), item[1], tag) if tag == "not_active"
                     else (item[0], item[1], "present", tag))
            if ok(entry):
                return entry
        raise RuntimeError("no compatible diagnosis left")


def _concept(line: str, code: Optional[str]) -> Optional[str]:
    return _CONCEPT.get(line.lower()) or (_CONCEPT.get(code.lower()) if code else None)


def _compatible(chosen: List[Tuple[str, Optional[str], str, str]]):
    """No repeated line, code or concept; no pair of codes that would form a combination code
    (e.g. hypertension + CKD -> I12.9) outside the combination records."""
    lines = {c[0].lower() for c in chosen}
    codes = {c[1] for c in chosen if c[1]}
    concepts = {_concept(c[0], c[1]) for c in chosen} - {None}

    def ok(entry) -> bool:
        line, code, _, _ = entry
        if line.lower() in lines or (code and code in codes) or _concept(line, code) in concepts:
            return False
        if code and code.startswith(_COMBINING) and any(x.startswith(_COMBINED_WITH) for x in codes):
            return False
        if code and code.startswith(_COMBINED_WITH) and any(x.startswith(_COMBINING) for x in codes):
            return False
        return True
    return ok


def _hard_record(i: int, kind: str, rng: random.Random, cyc: _Cycle) -> GoldRecord:
    young = kind in ("benign_pair", "severe_alert")          # no geriatric (Beers) labels to argue about
    age = rng.randint(18, 64) if young or rng.random() < 0.8 else rng.randint(65, 85)
    sex = rng.choice(["Female", "Male"])
    dos = (HARD_DATE_START + timedelta(days=rng.randrange(HARD_DATE_DAYS))).isoformat()
    header = [f"Date: {dos}", f"Age: {age} years", f"Sex: {sex}"]
    dx: List[Tuple[str, Optional[str], str, str]] = []       # (line, code, assertion, tag)
    meds: List[HardMed] = []
    alerts: List[GoldAlert] = []
    suggestions: List[str] = []
    tags = [kind]
    missing_freq = False

    if kind == "combination":
        for line, code in rng.choice(COMBINATIONS):
            dx.append((line, code, "present", "combination"))
        if rng.random() < 0.5:
            dx.append(cyc.next(lambda e: e[3] == "not_active" and _compatible(dx)(e)))
        meds = [rng.choice([AMLODIPINE, PARACETAMOL, ATORVASTATIN])]
    elif kind in ("drug_inferred", "drug_inferred_control"):
        drug, code, line = rng.choice([(METFORMIN, "E11.9", "Type 2 diabetes mellitus"),
                                       (LEVOTHYROXINE, "E03.9", "Hypothyroidism")])
        meds = [drug]
        if kind == "drug_inferred":
            suggestions = [code]
            # one unrelated diagnosis; nothing that documents (or negates) diabetes / thyroid disease
            dx.append(cyc.next(lambda e: e[3] in ("rare", "not_active") and _compatible(dx)(e)))
        else:
            dx.append((line, code, "present", "control"))
    elif kind == "benign_pair":
        a, b = rng.choice(BENIGN_PAIRS)
        meds = [a, b]
        for _ in range(rng.randint(1, 2)):
            dx.append(cyc.next(_compatible(dx)))
    elif kind == "severe_alert":
        sc = rng.choice(SEVERE_SCENARIOS)
        header += sc.get("header", [])
        meds = list(sc["meds"])
        alerts = list(sc["alerts"])
        for line, code in sc.get("dx", []):
            dx.append((line, code, "present", "control"))
        dx.append(cyc.next(_compatible(dx)))
    elif kind == "hard_dx":
        for _ in range(rng.randint(2, 3)):
            dx.append(cyc.next(_compatible(dx)))
        meds = [rng.choice(SINGLE_MEDS)]
    else:  # control: exact official wording, one routine drug, sometimes a missing frequency
        for line, code in rng.sample(CONTROL_DX, rng.randint(1, 2)):
            if _compatible(dx)((line, code, "present", "control")):
                dx.append((line, code, "present", "control"))
        meds = [rng.choice(SINGLE_MEDS)]
        missing_freq = rng.random() < 0.15

    if not any(h.startswith("Allergies:") for h in header) and rng.random() < 0.7:
        header.append("Allergies: NKDA")

    lines = header + ["Diagnosis:"]
    dx_at = []
    for line, *_ in dx:
        dx_at.append(len(lines))
        lines.append(line)
    lines.append("Rx:")
    med_at, gold_meds = [], []
    for j, m in enumerate(meds):
        line, gm = hard_med_line(m, with_freq=not (missing_freq and j == len(meds) - 1))
        med_at.append(len(lines))
        lines.append(line)
        gold_meds.append(gm)
    if missing_freq:
        tags.append("missing_frequency")
    text = "\n".join(lines)
    starts = [0]
    for ln in lines[:-1]:
        starts.append(starts[-1] + len(ln) + 1)

    gold_dx = [GoldDiagnosis(text=line, start=starts[k], end=starts[k] + len(line), code=code,
                             assertion=assertion, tag=tag)
               for k, (line, code, assertion, tag) in zip(dx_at, dx)]
    for k, gm in zip(med_at, gold_meds):
        gm.start, gm.end = starts[k], starts[k] + len(gm.text)
    for t in sorted({d[3] for d in dx} - {"control"}):
        if t not in tags:
            tags.append(t)
    band = "65+" if age >= 65 else "40-64" if age >= 40 else "18-39"
    return GoldRecord(
        record_id=f"hard-{i:05d}", patient_key=f"hp{i:05d}", doctor_key=f"hd{rng.randint(1, 10)}",
        provenance="synthetic_generated", text=text, date_of_service=dos,
        strata={"age_band": band, "sex": sex[0], "language": "en", "handwriting_quality": "printed",
                "specialty": "general_medicine", "site": rng.choice(["site_a", "site_b", "site_c"])},
        diagnoses=gold_dx, medications=gold_meds, expected_alerts=alerts, expected_suggestions=suggestions,
        tags=tags, annotators=["generator"], adjudicated=False,
        notes="Hard synthetic record (synthetic_v1); engineer-constructed labels, not clinically reviewed.")


def generate_hard(n: int, seed: int = HARD_SEED) -> List[GoldRecord]:
    rng = random.Random(seed)
    cyc = _Cycle(rng)
    return [_hard_record(i + 1, kind, rng, cyc) for i, kind in enumerate(_kinds(n, rng))]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.evaluation.synthetic")
    ap.add_argument("--profile", choices=["basic", "hard"], default="basic")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=None, help="default: 7 (basic), 2026 (hard)")
    ap.add_argument("--out", default=None, help="default: data/eval/synthetic_generated.jsonl (basic), "
                                                "data/eval/synthetic_v1.jsonl (hard)")
    a = ap.parse_args(argv)
    hard = a.profile == "hard"
    seed = a.seed if a.seed is not None else (HARD_SEED if hard else 7)
    out = Path(a.out or ("data/eval/synthetic_v1.jsonl" if hard else "data/eval/synthetic_generated.jsonl"))
    out.parent.mkdir(parents=True, exist_ok=True)
    recs = generate_hard(a.n, seed) if hard else generate(a.n, seed)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for r in recs:
            f.write(json.dumps(r.model_dump(exclude_none=False), ensure_ascii=False) + "\n")
    print(f"wrote {a.n} synthetic records ({a.profile}, seed {seed}) to {out}")


if __name__ == "__main__":
    main()
