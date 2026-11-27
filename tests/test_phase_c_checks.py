"""C4: clinical checks (paediatric, pregnancy, eGFR, hepatic, Beers, duplication, serotonergic, high-alert, LASA)."""
import json

import pytest

from src.config import settings
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator

STORE = settings.TERMINOLOGY_BACKEND != "stub" and (settings.BUILD_DIR / "manifest.json").exists()
store = pytest.mark.skipif(not STORE, reason="needs built RxNorm store")


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def types(r):
    return {a.alert_type.value for a in r.safety_alerts}


def test_paediatric_missing_weight_flagged_not_assumed(orch):
    r = orch.process_document("Age: 4 years\nAllergies: NKDA\nDiagnosis: Fever\nRx:\nSyp Paracetamol 250mg TDS")
    assert "weight_not_documented_for_paediatric_dosing" in r.review_flags


def test_paediatric_weight_based_max_dose(orch):
    r = orch.process_document("Age: 4 years\nWeight: 16 kg\nAllergies: NKDA\nDiagnosis: Fever\nRx:\nSyp Paracetamol 500mg QID")
    a = [a for a in r.safety_alerts if a.alert_type.value == "maximum_dose_exceeded"]
    assert a and "mg/kg" in a[0].message and a[0].severity.value == "major"


def test_paediatric_within_weight_limit_no_alert(orch):
    r = orch.process_document("Age: 4 years\nWeight: 16 kg\nAllergies: NKDA\nDiagnosis: Fever\nRx:\nSyp Paracetamol 240mg QID")
    assert "maximum_dose_exceeded" not in types(r)


def test_age_in_months_is_paediatric(orch):
    r = orch.process_document("Age: 18 months\nAllergies: NKDA\nDiagnosis: Fever\nRx:\nSyp Paracetamol 120mg TDS")
    assert r.vitals_labs["age_years"] == pytest.approx(1.5)
    assert "weight_not_documented_for_paediatric_dosing" in r.review_flags


def test_pregnancy_status_unknown_flagged_for_risk_drug(orch):
    r = orch.process_document("Female, 30 years\nAllergies: NKDA\nDiagnosis: Hypertension\nRx:\nTab Lisinopril 10mg OD")
    assert "pregnancy_status_not_documented" in r.review_flags


def test_pregnant_patient_risk_drug_alerts(orch):
    r = orch.process_document("Female, 30 years. Pregnant, 20 weeks.\nAllergies: NKDA\nDiagnosis: Hypertension\nRx:\nTab Lisinopril 10mg OD")
    assert "pregnancy_lactation_risk" in types(r)


def test_not_pregnant_or_male_no_flag(orch):
    r = orch.process_document("Male, 30 years\nAllergies: NKDA\nDiagnosis: Hypertension\nRx:\nTab Lisinopril 10mg OD")
    assert "pregnancy_status_not_documented" not in r.review_flags
    r = orch.process_document("Female, 30 years. Not pregnant.\nAllergies: NKDA\nDiagnosis: Hypertension\nRx:\nTab Lisinopril 10mg OD")
    assert "pregnancy_status_not_documented" not in r.review_flags and "pregnancy_lactation_risk" not in types(r)


def test_egfr_calculated_ckd_epi_2021(orch):
    r = orch.process_document("Female, 70 years\nCreatinine: 1.4 mg/dL\nAllergies: NKDA\nDiagnosis: Type 2 diabetes mellitus\nRx:\nTab Metformin 500mg BD")
    assert r.vitals_labs["egfr"] == pytest.approx(40, abs=1.5)
    assert r.vitals_labs["egfr_source"] == "calculated_ckd_epi_2021"
    assert "renal_dose_adjustment" in types(r)


def test_creatinine_umol_converted():
    from src.safety.clinical_checks import ckd_epi_2021, creatinine_mg_dl
    assert creatinine_mg_dl(124, "umol/l") == pytest.approx(1.40, abs=0.01)
    assert ckd_epi_2021(0.9, 50, "Male") == pytest.approx(104.0, abs=0.2)  # 142 x 0.9938^50 (Scr = kappa)


def test_documented_egfr_not_overridden(orch):
    r = orch.process_document("Female, 70 years\neGFR: 55\nCreatinine: 1.4 mg/dL\nAllergies: NKDA\nDiagnosis: Pain\nRx:\nTab Paracetamol 500mg TDS")
    assert r.vitals_labs["egfr"] == 55 and r.vitals_labs.get("egfr_source") == "documented"


def test_hepatic_caution(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis: Cirrhosis of liver\nRx:\nTab Paracetamol 500mg TDS")
    assert "hepatic_dose_adjustment" in types(r)


def test_same_ingredient_duplication(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis: Fever\nRx:\nTab Crocin 500mg TDS\nTab Dolo 650mg TDS")
    dup = [a for a in r.safety_alerts if a.alert_type.value == "therapeutic_duplication"]
    assert dup and dup[0].severity.value == "major"


def test_atc_level4_duplication(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis: Osteoarthritis\nRx:\nTab Ibuprofen 400mg TDS\nTab Naproxen 250mg BD")
    dup = [a for a in r.safety_alerts if a.alert_type.value == "therapeutic_duplication"]
    assert dup and "M01AE" in dup[0].message


@store
def test_serotonergic_combination(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis: Pain\nRx:\nTab Tramadol 50mg TDS\nTab Linezolid 600mg BD x 7 days")
    assert any("serotonin" in (a.title + a.message).lower() for a in r.safety_alerts)


def test_high_alert_and_controlled_flags(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis: Pain\nRx:\nTab Tramadol 50mg TDS")
    ha = [a for a in r.safety_alerts if a.alert_type.value == "high_alert_medication"]
    assert ha and any("controlled" in a.message.lower() for a in ha)


def test_lasa_pair_flag(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis: Pain\nRx:\nTab Tramadol 50mg TDS")
    lasa = [a for a in r.safety_alerts if a.alert_type.value == "look_alike_sound_alike"]
    assert lasa and "trazodone" in lasa[0].message.lower() and lasa[0].action_required is False


def test_check_data_cites_sources():
    d = json.loads((settings.KNOWLEDGE_DIR / "clinical_checks.json").read_text(encoding="utf-8"))
    for section, body in d.items():
        if section.startswith("_"):
            continue
        assert body.get("source_reference"), section
