"""Phase 2 lab extraction (src/nlp/labs.py, ADR 0007): labels, units, D1 unit inference, and what must NOT be read."""
import pytest

from src.config import settings
from src.nlp.labs import extract_labs, lab_only_lines, select_values


def labs(text):
    return extract_labs(text)


def one(text, analyte):
    got = [x for x in labs(text) if x.analyte == analyte]
    assert len(got) == 1, (text, [(x.analyte, x.value, x.flags) for x in labs(text)])
    return got[0]


@pytest.mark.parametrize("text,analyte,value", [
    ("K 5.4", "potassium", 5.4), ("K+: 5.4 mmol/L", "potassium", 5.4), ("Serum potassium 5.4", "potassium", 5.4),
    ("K+ 5.4 mEq/L (3.5-5.0)", "potassium", 5.4), ("K = 5.4", "potassium", 5.4), ("K5.4", "potassium", 5.4),
    ("S. potassium - 5.4 meq/l", "potassium", 5.4), ("Potassium was 5.4 today.", "potassium", 5.4),
    ("| Potassium | 5.4 | mmol/L | 3.5-5.0 |", "potassium", 5.4), ("Potassium\t5.4\tmmol/L\t3.5 - 5.0", "potassium", 5.4),
    ("K+ 5.4 H mmol/L", "potassium", 5.4), ("Potassium (3.5-5.0): 5.4", "potassium", 5.4),
    ("Na+ 124", "sodium", 124), ("Serum Na 124 mmol/L", "sodium", 124),
    ("Creatinine 1.8 mg/dL", "creatinine", 1.8), ("S.Cr 160 µmol/L", "creatinine", 1.81), ("SCr 160 umol/l", "creatinine", 1.81),
    ("eGFR 22 mL/min/1.73m2", "egfr", 22), ("GFR: 22", "egfr", 22), ("eGFR (CKD-EPI 2021) 22 ml/min/1.73 m²", "egfr", 22),
    ("CrCl 28 mL/min", "crcl", 28), ("Creatinine clearance: 28", "crcl", 28),
    ("RBS 240 mg/dL", "glucose", 240), ("FBS 7.2 mmol/L", "glucose", 129.7), ("Random blood sugar: 240", "glucose", 240),
    ("HbA1c 8.1%", "hba1c", 8.1), ("A1c 65 mmol/mol", "hba1c", 8.1), ("Hb A1c: 8.1 %", "hba1c", 8.1),
    ("INR 4.8", "inr", 4.8), ("PT/INR: 4.8", "inr", 4.8), ("INR came back at 4.8.", "inr", 4.8),
    ("SGPT 320 IU/L", "alt", 320), ("ALT (SGPT): 320", "alt", 320), ("SGOT = 98 U/L", "ast", 98), ("ALT 1,250 U/L", "alt", 1250),
    ("Platelets 45 x10^9/L", "platelets", 45), ("PLT 45,000/µL", "platelets", 45), ("Platelet count 1.5 lakh/cumm", "platelets", 150),
    ("Platelets 250 K/uL", "platelets", 250), ("PLT 45 x 10⁹/L", "platelets", 45), ("Platelets 210 10*3/uL", "platelets", 210),
    ("Hb 8.2 g/dL", "hemoglobin", 8.2), ("Haemoglobin 82 g/L", "hemoglobin", 8.2), ("Hb% 8.2", "hemoglobin", 8.2),
    ("QTc 520 ms", "qtc", 520), ("QTc: 0.52 s", "qtc", 520),
])
def test_reads_labels_formats_and_units(text, analyte, value):
    x = one(text, analyte)
    assert x.used and x.value == pytest.approx(value, abs=0.06), x
    assert text[x.evidence.start:x.evidence.end] == x.evidence.text and x.evidence.text


def test_inline_list_reads_every_value_with_its_own_span():
    text = "Labs today: K 5.4, Na 130, Cr 1.8 mg/dL; ALT/AST 120/98 U/L"
    got = {x.analyte: x.value for x in labs(text)}
    assert got == {"potassium": 5.4, "sodium": 130, "creatinine": 1.8, "alt": 120, "ast": 98}
    assert {x.analyte: x.value for x in labs("K 5.4 Na 130 Cr 1.8")} == {"potassium": 5.4, "sodium": 130, "creatinine": 1.8}
    assert {x.analyte: x.value for x in labs("Na/K 130/5.4")} == {"sodium": 130, "potassium": 5.4}


@pytest.mark.parametrize("text", [
    "Vitamin K 5 mg", "Inj Vit K 10 mg IV", "Vit. K 1.5", "KCl 600 mg BD", "Tab KCl 600", "CKD4", "CKD stage 4", "Vit K2 100 mcg",
    "Potassium chloride 600 mg", "Potassium 20 mEq PO BD", "Sodium valproate 500 mg", "Sodium chloride 0.9%", "Glucose 5% 500 mL",
    "target INR 2-3", "Target INR 2.5", "INR 2-3", "Goal INR: 2.5", "keep K 4.5", "INR target 2.5", "Potassium 3.5-5.0",
    "Stop spironolactone if K > 5.5", "hold for K >5.5", "if INR 4.5 or more stop warfarin", "Repeat INR in 5 days",
    "Repeat K 5 days", "Check INR 2 weeks", "Metformin CR 500 mg", "Paroxetine CR 12.5 OD", "Diltiazem CR 120 OD",
    "Urine sodium 40 mmol/L", "Urinary creatinine 80 mg/dL", "Albumin/creatinine ratio 30", "BUN/Cr 20", "K 5,4", "INR 12/11/2026",
    "ALT 3x ULN", "Low sodium diet 2 g", "Tab Sodium bicarbonate 650 mg", "Pregnancy test not done", "Hepatitis B",
    "Grade K 5 student", "Platelet transfusion 2 units", "Creatinine", "Iron 325 mg", "Na", "LFT normal",
])
def test_not_a_lab_result(text):
    assert labs(text) == [], [(x.analyte, x.raw_value, x.flags) for x in labs(text)]


@pytest.mark.parametrize("text,analyte,value,unit", [
    ("Hb 12.5", "hemoglobin", 12.5, "g/dL"), ("Creatinine 1.8", "creatinine", 1.8, "mg/dL"),
    ("Creatinine 160", "creatinine", 1.81, "umol/L"), ("Glucose 126", "glucose", 126, "mg/dL"),
    ("RBS 7.8", "glucose", 140.5, "mmol/L"), ("HbA1c 8.1", "hba1c", 8.1, "%"), ("HbA1c 65", "hba1c", 8.1, "mmol/mol"),
    ("Platelets 250", "platelets", 250, "x10^9/L"), ("PLT 250000", "platelets", 250, "/uL"), ("Hb 125", "hemoglobin", 12.5, "g/L"),
])
def test_single_plausible_unit_is_inferred_and_flagged(text, analyte, value, unit):
    x = one(text, analyte)
    assert x.used and x.value == pytest.approx(value, abs=0.06)
    assert x.unit_source == "inferred" and x.unit_read_as == unit and "unit_inferred" in x.flags


@pytest.mark.parametrize("text", ["Creatinine 18", "Glucose 30", "Hb 22", "Platelets 10"])
def test_two_plausible_units_are_flagged_and_not_used(text):
    (x,) = labs(text)
    assert not x.used and x.value is None and "unit_unclear" in x.flags
    assert select_values([x]) == {}


def test_strict_setting_never_infers(monkeypatch):
    monkeypatch.setattr(settings, "LAB_UNIT_INFERENCE", False)
    (x,) = labs("Creatinine 1.8")
    assert not x.used and "unit_unclear" in x.flags
    assert one("Creatinine 1.8 mg/dL", "creatinine").used
    # units that leave no choice are not an inference
    assert one("K 5.4", "potassium").used and one("INR 4.8", "inr").used and one("ALT 320", "alt").used


@pytest.mark.parametrize("text", ["K 54", "K+ 0.4 mmol/L", "Na 13 mmol/L", "INR 48", "Creatinine 160 mg/dL", "HbA1c 230", "Hb 125 g/dL"])
def test_implausible_value_is_flagged_and_not_used(text):
    (x,) = labs(text)
    assert not x.used and "implausible" in x.flags


def test_unknown_unit_is_flagged_and_not_used():
    (x,) = labs("Potassium 21 mg/dL")
    assert not x.used and "unit_not_recognised" in x.flags


@pytest.mark.parametrize("text,value", [
    ("Urine pregnancy test: positive", 1), ("UPT +ve", 1), ("Beta-hCG: Positive", 1), ("Pregnancy test came back positive", 1),
    ("positive pregnancy test", 1), ("UPT negative", 0), ("Pregnancy test: -ve", 0), ("Negative UPT", 0),
    ("| Urine pregnancy test | positive |", 1)])
def test_pregnancy_test(text, value):
    x = one(text, "pregnancy_test")
    assert x.used and x.value == value


def test_quantitative_hcg_is_kept_but_not_interpreted():
    (x,) = labs("Beta-hCG 2500 mIU/mL")
    assert x.analyte == "pregnancy_test" and not x.used and "not_interpreted" in x.flags


def test_reference_range_and_comparator():
    x = one("ALT 180 U/L (0-56)", "alt")
    assert (x.ref_low, x.ref_high) == (0, 56)
    assert one("ALT 180 (ref <35)", "alt").ref_high == 35
    x = one("eGFR <30 mL/min", "egfr")
    assert (x.comparator, x.value) == ("<", 30)
    assert one("eGFR >90", "egfr").comparator == ">"


def test_conflicting_values_keep_the_more_dangerous_one_and_are_flagged():
    vals = labs("K 4.1\nPotassium 6.2 mmol/L\nNa 138\nsodium 124")
    sel = select_values(vals)
    assert sel["potassium"].value == 6.2 and sel["sodium"].value == 124
    assert "conflicting_values" in sel["potassium"].flags and "conflicting_values" in sel["sodium"].flags
    assert "conflicting_values" not in select_values(labs("K 5.4\nPotassium 5.4 mmol/L"))["potassium"].flags


def test_value_marked_previous_gives_way_to_the_current_one():
    sel = select_values(labs("Previous K 6.2. K 4.4 today"))
    assert sel["potassium"].value == 4.4 and "conflicting_values" not in sel["potassium"].flags
    assert select_values(labs("Previous K 6.2"))["potassium"].value == 6.2


def test_trend_reads_both_values():
    assert sorted(x.value for x in labs("K 6.0 -> 4.8")) == [4.8, 6.0]


def test_lab_only_lines():
    text = "K 5.4\nALT 320\nCKD4\nHyperkalaemia K 6.1\nLabs: K 5.4, Na 130\nMg 2 today\nHypertension"
    spans = lab_only_lines(text, labs(text))
    assert [text[s:e] for s, e in sorted(spans)] == ["K 5.4", "ALT 320", "Labs: K 5.4, Na 130"]
