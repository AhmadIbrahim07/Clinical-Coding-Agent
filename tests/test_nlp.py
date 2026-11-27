"""
Unit Tests for Clinical NLP, Preprocessor, Assertion, and Medication Parser
"""

from src.nlp.preprocessor import TextPreprocessor
from src.nlp.assertion import AssertionDetector
from src.nlp.med_parser import MedicationParser
from src.nlp.ner import ClinicalNER
from src.schemas.canonical import AssertionType


def test_abbreviation_expansion():
    prep = TextPreprocessor()
    text = "Pt with T2DM and HTN prescribed Tab Metformin 500mg BD x 30d."
    expanded = prep.expand_abbreviations(text)
    assert "Type 2 diabetes mellitus" in expanded
    assert "Hypertension" in expanded
    assert "twice daily" in expanded
    assert "Tablet" in expanded


def test_assertion_negation_detection():
    detector = AssertionDetector()
    text = "Patient denies chest pain. Diagnosis: Essential hypertension. No fever or cough."

    # "chest pain" is negated
    cp_start = text.find("chest pain")
    cp_end = cp_start + len("chest pain")
    assert detector.detect_assertion(text, cp_start, cp_end) == AssertionType.ABSENT

    # "Essential hypertension" is present
    htn_start = text.find("Essential hypertension")
    htn_end = htn_start + len("Essential hypertension")
    assert detector.detect_assertion(text, htn_start, htn_end) == AssertionType.PRESENT

    # "fever" is negated
    fever_start = text.find("fever")
    fever_end = fever_start + len("fever")
    assert detector.detect_assertion(text, fever_start, fever_end) == AssertionType.ABSENT


def test_assertion_history_and_family():
    detector = AssertionDetector()
    text = "Family history of CAD. Patient has past medical history of asthma. Current complaint: knee pain."

    cad_start = text.find("CAD")
    assert detector.detect_assertion(text, cad_start, cad_start + 3) == AssertionType.FAMILY

    asthma_start = text.find("asthma")
    assert detector.detect_assertion(text, asthma_start, asthma_start + 6) == AssertionType.HISTORICAL


def test_medication_parsing():
    parser = MedicationParser()
    med = parser.parse_line("Tab Metformin 500mg BD x 30d after meals")

    assert med is not None
    assert med.generic_name == "Metformin"
    assert med.dose.value == 500
    assert med.dose.unit == "mg"
    assert med.frequency_standardized == "Twice daily"
    assert med.duration_days == 30
    assert med.instructions == "after meals"
    assert med.dose_form == "Tablet"
    assert med.rxnorm_cui == "6809"
    assert med.atc_code == "A10BA02"


def test_clinical_ner_extraction():
    ner = ClinicalNER()
    doc = """
    Patient: 65 yo male
    Diagnosis:
    1. Type 2 diabetes mellitus
    2. Essential hypertension

    Rx:
    1. Tab Glucophage 500mg BD
    2. Tab Lisinopril 10mg once daily
    """
    res = ner.extract_entities(doc)
    assert len(res["diagnoses"]) == 2
    assert len(res["medications"]) == 2
    assert res["vitals_labs"]["age"] == 65
    assert res["vitals_labs"]["gender"] == "Male"

    # Glucophage brand normalized to Metformin generic
    assert res["medications"][0].generic_name == "Metformin"
    assert res["medications"][0].extracted_brand == "Glucophage"


if __name__ == "__main__":
    test_abbreviation_expansion()
    test_assertion_negation_detection()
    test_assertion_history_and_family()
    test_medication_parsing()
    test_clinical_ner_extraction()
    print("All NLP tests passed successfully!")
