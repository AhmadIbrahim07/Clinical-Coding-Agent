"""Renal dosing by CrCl or eGFR as the label does, saying starting or maintenance dose (Phase 2, ADR 0007)."""
import pytest

from src.safety.clinical_checks import ClinicalChecks
from src.safety.dose_checker import DoseAndContraindicationChecker
from src.schemas.canonical import NormalizedMedication


def check(drug, **vitals):
    m = NormalizedMedication(raw_text=drug, generic_name=drug, rxnorm_cui="1")
    return [a for a in DoseAndContraindicationChecker().check_all([m], [], vitals)
            if a.alert_type.value == "renal_dose_adjustment"]


@pytest.mark.parametrize("drug, vitals, severity", [
    ("Metformin", {"egfr": 25.0}, "contraindicated"), ("Metformin", {"egfr": 40.0}, "moderate"),
    ("Metformin", {"crcl": 22.0}, "contraindicated"),                         # no eGFR documented: CrCl stands in
    ("Spironolactone", {"egfr": 22.0}, "contraindicated"), ("Spironolactone", {"egfr": 50.0}, "moderate"),
    ("Eplerenone", {"crcl": 30.0}, "contraindicated"),
    ("Lisinopril", {"crcl": 30.0}, "moderate"), ("Enalapril", {"egfr": 20.0}, "moderate"),
    ("Sulfamethoxazole / Trimethoprim", {"crcl": 14.0}, "major"),
    ("Sulfamethoxazole / Trimethoprim", {"crcl": 20.0}, "moderate"),
    ("Naproxen", {"egfr": 25.0, "crcl": 41.0}, "contraindicated"),            # a severe rule uses the lower of the two
    ("Ibuprofen", {"egfr": 45.0}, "moderate"), ("Simvastatin", {"crcl": 20.0}, "moderate"),
    ("Metformin", {"egfr": 30.0, "egfr_comparator": "<"}, "contraindicated"),
])
def test_renal_severity(drug, vitals, severity):
    out = check(drug, **vitals)
    assert [a.severity.value for a in out] == [severity]
    assert "pending pharmacist review" in out[0].source_reference


@pytest.mark.parametrize("drug, vitals", [
    ("Losartan", {"egfr": 20.0}),                                             # the label asks for no adjustment
    ("Metformin", {"egfr": 60.0}), ("Metformin", {"egfr": 60.0, "egfr_comparator": ">"}), ("Metformin", {}),
    ("Lisinopril", {"egfr": 25.0, "crcl": 45.0}), ("Sulfamethoxazole / Trimethoprim", {"crcl": 31.0}),
])
def test_no_renal_alert(drug, vitals):
    assert check(drug, **vitals) == []


def test_the_alert_says_which_dose_and_when_egfr_stands_in_for_crcl():
    a = check("Lisinopril", egfr=22.0)[0]
    assert "starting dose" in a.message.lower() and "eGFR is used in place of" in a.message
    assert "maintenance" in check("Tramadol", crcl=20.0)[0].message.lower()
    assert "in place of" not in check("Tramadol", crcl=20.0)[0].message


@pytest.mark.parametrize("sex, expected", [("Male", 35.0), ("Female", 29.8)])
def test_cockcroft_gault_needs_age_sex_weight_and_creatinine(sex, expected):
    v = {"creatinine": 2.0, "creatinine_unit": "mg/dl", "age_years": 70, "gender": sex, "weight_kg": 72}
    ClinicalChecks().enrich_vitals(v)
    assert v["crcl"] == expected and v["crcl_source"] == "calculated_cockcroft_gault"
    assert v["egfr_source"] == "calculated_ckd_epi_2021"
    for missing in ("age_years", "gender", "weight_kg", "creatinine"):
        w = {k: x for k, x in v.items() if k not in (missing, "crcl", "crcl_source", "egfr", "egfr_source")}
        ClinicalChecks().enrich_vitals(w)
        assert "crcl" not in w


def test_an_egfr_from_an_inferred_creatinine_unit_goes_to_review():
    v = {"creatinine": 1.8, "creatinine_unit": "mg/dl", "units_inferred": ["creatinine"], "age_years": 70, "gender": "Male"}
    assert ClinicalChecks().enrich_vitals(v) == ["egfr_from_inferred_creatinine_unit"]
