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


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.evaluation.synthetic")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="data/eval/synthetic_generated.jsonl")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for r in generate(a.n, a.seed):
            f.write(json.dumps(r.model_dump(exclude_none=False), ensure_ascii=False) + "\n")
    print(f"wrote {a.n} synthetic records to {out}")


if __name__ == "__main__":
    main()
