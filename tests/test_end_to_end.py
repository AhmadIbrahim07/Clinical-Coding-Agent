"""
End-to-End Clinical Pipeline and FHIR R4 Validation Tests
Complies with FSD §9, §13 and BRD §14.
"""

from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.schemas.fhir import build_fhir_bundle
from src.audit.logger import get_audit_logger


def test_full_pipeline_clinical_case():
    orchestrator = ClinicalPipelineOrchestrator()
    sample_note = """
    Date: 2026-10-24
    Patient: John Doe (Male, 62 yo)
    Vitals: eGFR: 25 mL/min, BP: 140/90 mmHg
    Allergies: NKDA

    Diagnosis:
    1. Type 2 diabetes mellitus with CKD stage 3
    2. Essential hypertension

    Rx:
    1. Tab Metformin 500mg BD x 30d
    2. Tab Lisinopril 20mg once daily

    Advice:
    - Low sodium diet
    - Renal diabetic follow-up
    """

    result = orchestrator.process_document(sample_note, document_id="TEST-E2E-001")

    # Assertions on pipeline output
    assert result.document_id == "TEST-E2E-001"
    assert len(result.diagnoses) >= 2
    assert len(result.medications) >= 2

    # Check combination code resolution (E11.22)
    t2dm_diag = next((d for d in result.diagnoses if "diabetes" in d.documented_text.lower()), None)
    assert t2dm_diag is not None
    assert t2dm_diag.codes[0].code == "E11.22"

    # Check Metformin safety alert (eGFR 25 < 30)
    metformin_alert = next((a for a in result.safety_alerts if "Metformin" in a.implicated_drugs), None)
    assert metformin_alert is not None
    assert metformin_alert.severity.value == "contraindicated"

    # Overall routing status must be mandatory review due to severe alert
    assert result.overall_status.value == "mandatory_review"

    # Validate FHIR R4 Bundle assembly
    bundle = build_fhir_bundle(result)
    assert bundle["resourceType"] == "Bundle"
    assert bundle["type"] == "collection"
    assert bundle["total"] > 0

    resource_types = [entry["resource"]["resourceType"] for entry in bundle["entry"]]
    assert "Patient" in resource_types
    assert "Encounter" in resource_types
    assert "Condition" in resource_types
    assert "MedicationRequest" in resource_types
    assert "DetectedIssue" in resource_types
    assert "CarePlan" in resource_types
    assert "Provenance" in resource_types


def test_audit_chain_integrity():
    audit_logger = get_audit_logger()
    assert audit_logger.verify_integrity() is True


if __name__ == "__main__":
    test_full_pipeline_clinical_case()
    test_audit_chain_integrity()
    print("All End-to-End and FHIR validation tests passed successfully!")
