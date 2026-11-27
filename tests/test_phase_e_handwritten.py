"""
Regressions found by running a real handwritten emergency slip through OCR (Phase E follow-up).
All inputs here are synthetic re-creations of the OCR output; no patient data.
"""
import pytest

from src.pipeline.orchestrator import ClinicalPipelineOrchestrator


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def test_text_without_words_is_never_coded(orch):
    # OCR of score marks beside handwritten letters gave "+ 7" / "+ 5", which retrieval had coded
    # as R29.707 / R29.705 (NIHSS scores). A mention with no alphabetic word must not get a code.
    r = orch.process_document("Provisional Diagnosis:\nKW T + +\n+ 7\n+ 5\nRx:\nTab Amlodipine 5mg OD")
    coded = [(d.documented_text, d.codes[0].code) for d in r.diagnoses if d.codes]
    assert not coded, coded


def test_unrecognised_drug_in_treatment_section_is_kept_not_dropped(orch):
    r = orch.process_document("Presenting Complaints:\nFever - 2 days\nTreatment:\nCiprofloxeuin oS\n")
    assert r.medications, "a probable drug line must not be silently dropped"
    m = r.medications[0]
    assert "unresolved_drug" in m.parse_flags
    assert any(c["generic_name"].lower() == "ciprofloxacin" for c in m.normalization_candidates)
    assert r.overall_status.value == "hold_verify_prescriber"


def test_instruction_lines_in_treatment_section_stay_advice(orch):
    r = orch.process_document("Treatment:\nReview after 5 days\nTab Paracetamol 500mg TDS\n")
    assert [m.generic_name for m in r.medications] == ["Acetaminophen"]


def test_presenting_complaints_symptoms_extracted(orch):
    from src.terminology.loader import get_icd_catalog
    if not get_icd_catalog().current.get_code("R50.9"):
        pytest.skip("needs the built ICD-10-CM store (symptom lexicon)")
    r = orch.process_document("Presenting Complaints:\nPain in abdomen 3 days\nFever - 2 days\nNausea + Vomiting\n"
                              "Examination:\nTenderness in RIF\nProvisional Diagnosis:\nAcute appendicitis\n")
    texts = " | ".join(d.documented_text.lower() for d in r.diagnoses)
    assert "fever" in texts and "nausea" in texts
    assert not any("tenderness" in d.documented_text.lower() for d in r.diagnoses)   # exam finding, not coded
    if get_icd_catalog().current.get_code("K35.80"):
        assert any(d.codes and d.codes[0].code.startswith("K35") for d in r.diagnoses)


def test_footer_identifier_lines_are_not_medications(orch):
    r = orch.process_document("Treatment:\nCiprofloxeuin oS\nDichar owet8y SHC&ME,Pun 222026-57094827\n")
    assert [m.raw_text for m in r.medications] == ["Ciprofloxeuin oS"]
