"""
Unit Tests for Medication Safety, DDI, Allergy, and Dose Limits
Complies with FSD §13 (Safety test pack of known severe DDIs/allergy/renal cases).
"""

from src.nlp.med_parser import MedicationParser
from src.safety.ddi_checker import DDIChecker
from src.safety.allergy_checker import AllergyChecker
from src.safety.dose_checker import DoseAndContraindicationChecker
from src.schemas.canonical import CodedDiagnosis, AlertSeverity


def test_ddi_severe_interactions():
    parser = MedicationParser()
    ddi = DDIChecker()

    # Case 1: Simvastatin + Clarithromycin (Contraindicated CYP3A4 rhabdomyolysis)
    med1 = parser.parse_line("Tab Simvastatin 40mg once daily at bedtime")
    med2 = parser.parse_line("Tab Clarithromycin 500mg BD x 7d")
    alerts = ddi.check_interactions([med1, med2])

    assert len(alerts) > 0
    simva_alert = next((a for a in alerts if "Simvastatin" in a.implicated_drugs), None)
    assert simva_alert is not None
    assert simva_alert.severity == AlertSeverity.CONTRAINDICATED
    assert "rhabdomyolysis" in simva_alert.message.lower()

    # Case 2: Warfarin + Ibuprofen (Major GI bleed)
    med3 = parser.parse_line("Tab Warfarin 5mg daily")
    med4 = parser.parse_line("Tab Ibuprofen 400mg TDS")
    warf_alerts = ddi.check_interactions([med3, med4])

    assert len(warf_alerts) > 0
    assert warf_alerts[0].severity == AlertSeverity.MAJOR
    assert "hemorrhage" in warf_alerts[0].message.lower() or "bleeding" in warf_alerts[0].title.lower()


def test_drug_allergy_and_cross_reactivity():
    parser = MedicationParser()
    allergy_checker = AllergyChecker()

    med1 = parser.parse_line("Tab Augmentin 625mg TDS")
    med2 = parser.parse_line("Cap Cephalexin 500mg BD")

    # Patient with Penicillin allergy
    alerts = allergy_checker.check_allergies([med1, med2], ["Penicillin"])

    assert len(alerts) == 2
    # Augmentin is direct member -> Contraindicated
    direct_alert = next((a for a in alerts if any("Amoxicillin" in d or "Augmentin" in d for d in a.implicated_drugs)), None)
    assert direct_alert is not None
    assert direct_alert.severity == AlertSeverity.CONTRAINDICATED

    # Cephalexin is cross-reactive -> Major
    cr_alert = next((a for a in alerts if any("Cephalexin" in d for d in a.implicated_drugs)), None)
    assert cr_alert is not None
    assert cr_alert.severity == AlertSeverity.MAJOR


def test_renal_contraindication_metformin():
    parser = MedicationParser()
    dose_checker = DoseAndContraindicationChecker()

    med = parser.parse_line("Tab Metformin 500mg BD")
    diag = CodedDiagnosis(documented_text="Type 2 diabetes mellitus")

    # Patient with eGFR = 24 mL/min (below 30 threshold)
    alerts = dose_checker.check_all([med], [diag], {"egfr": 24})

    assert len(alerts) > 0
    renal_alert = next((a for a in alerts if "Metformin" in a.implicated_drugs), None)
    assert renal_alert is not None
    assert renal_alert.severity == AlertSeverity.CONTRAINDICATED
    assert "lactic acidosis" in renal_alert.message.lower() or "contraindicated" in renal_alert.message.lower()


def test_drug_disease_contraindication_propranolol_asthma():
    parser = MedicationParser()
    dose_checker = DoseAndContraindicationChecker()

    med = parser.parse_line("Tab Propranolol 40mg BD")
    diag = CodedDiagnosis(documented_text="Bronchial asthma")

    alerts = dose_checker.check_all([med], [diag], {})

    assert len(alerts) > 0
    ci_alert = next((a for a in alerts if "Propranolol" in a.implicated_drugs), None)
    assert ci_alert is not None
    assert ci_alert.severity == AlertSeverity.CONTRAINDICATED
    assert "bronchospasm" in ci_alert.message.lower()


def test_max_daily_dose_exceeded():
    parser = MedicationParser()
    dose_checker = DoseAndContraindicationChecker()

    # Metformin 2000mg BD = 4000mg/day (max daily is 2550mg)
    med = parser.parse_line("Tab Metformin 2000mg BD")
    alerts = dose_checker.check_all([med], [], {})

    assert len(alerts) > 0
    dose_alert = next((a for a in alerts if "Max Daily Dose Exceeded" in a.title), None)
    assert dose_alert is not None
    assert dose_alert.severity == AlertSeverity.MAJOR


if __name__ == "__main__":
    test_ddi_severe_interactions()
    test_drug_allergy_and_cross_reactivity()
    test_renal_contraindication_metformin()
    test_drug_disease_contraindication_propranolol_asthma()
    test_max_daily_dose_exceeded()
    print("All Safety test pack cases passed successfully!")
