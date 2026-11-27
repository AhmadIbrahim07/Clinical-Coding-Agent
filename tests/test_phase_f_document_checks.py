"""
Phase F7: document-level edge cases from FSD §12.

- Multiple patients on one page: two different patient names / IDs, or two different ages, mean
  the medications, allergies and safety checks may belong to different people. The document is
  held (hold_verify_prescriber) with the reason, never silently merged.
- Mixed language: extraction is English-only (BR-003 multilingual is a configurable extension).
  Text in another script (Urdu/Arabic, Devanagari, ...) is flagged for mandatory review so the
  reviewer reads that part themselves.
"""
import uuid

from src.nlp.document_checks import multiple_patients, other_scripts
from tests.helpers import auth_client


def test_two_patient_names_are_detected():
    t = "Patient name: Ali Khan\nRx: Tab Amlodipine 5 mg OD\n\nPatient name: Sara Ahmed\nRx: Tab Warfarin 5 mg OD"
    assert multiple_patients(t) == "patient_name"


def test_repeated_header_for_same_patient_is_fine():
    t = "Patient name: Ali Khan\nRx: Tab Amlodipine 5 mg OD\n--- page 2 ---\nPatient Name: ALI KHAN\nAdvice: diet"
    assert multiple_patients(t) is None


def test_two_ids_or_two_ages_are_detected():
    assert multiple_patients("MRN: 12345\nAge: 45 years\nMRN: 67890") == "patient_id"
    assert multiple_patients("Age: 45 years\nDiagnosis: HTN\nAge: 7 years\nDiagnosis: Otitis") == "age"
    assert multiple_patients("Age: 45 years. Female, age 45") is None


def test_doctor_name_is_not_a_second_patient():
    assert multiple_patients("Patient: Ali Khan\nDoctor name: Dr Imran\nConsultant: Dr Sana") is None


def test_other_scripts_detected():
    assert other_scripts("Diagnosis: Fever\nمریض کو تین دن سے بخار ہے\nRx: Tab Paracetamol 500 mg TDS") == ["ARABIC"]
    assert other_scripts("बुखार तीन दिन से\nDiagnosis: Fever") == ["DEVANAGARI"]
    assert other_scripts("Diagnosis: Fever 38.5 °C, β-blocker held, dose 5 µg") == []


def _post(text, **kw):
    r = auth_client().post("/v1/documents", json={"text": text + f"\nRef {uuid.uuid4().hex}", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_multiple_patients_document_is_held():
    body = _post("Patient name: Ali Khan\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5 mg OD\n"
                 "Patient name: Sara Ahmed\nDiagnosis: Atrial fibrillation\nRx:\nTab Warfarin 5 mg OD")
    assert body["overall_status"] == "hold_verify_prescriber"
    assert "multiple_patients_suspected:patient_name" in body["result"]["routing_reasons"]


def test_other_script_routes_to_mandatory_review():
    body = _post("Diagnosis: Essential hypertension\nAllergies: NKDA\nRx:\nTab Amlodipine 5 mg OD x 30 days\n"
                 "مریض کو نمک کم کھانے کی ہدایت", date_of_service="2026-11-01")
    assert body["overall_status"] == "mandatory_review"
    assert "language_not_supported:ARABIC" in body["result"]["review_flags"]
