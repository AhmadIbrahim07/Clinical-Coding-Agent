"""
Unit Tests for HIPAA Safe Harbor PHI De-identification Engine
"""

from src.nlp.deid import PHIDeidentifier


def test_phi_masking_and_restoration():
    deid = PHIDeidentifier()
    sample_text = """
    Patient: Johnathan Doe
    DOB: 10/24/1964
    Phone: (555) 867-5309
    MRN: MRN-98765432
    Provider: Dr. Robert Vance
    Email: jdoe@example.com

    Clinical Assessment:
    Patient presents with uncontrolled Type 2 diabetes mellitus and hypertension.
    Prescription:
    1. Tab Metformin 500mg BD
    """

    result = deid.mask_phi(sample_text)

    # 1. Verify all PHI categories are masked
    assert "[PATIENT_NAME_1]" in result.deidentified_text
    assert "Johnathan Doe" not in result.deidentified_text
    assert "[DOB_1]" in result.deidentified_text
    assert "10/24/1964" not in result.deidentified_text
    assert "[PHONE_1]" in result.deidentified_text
    assert "(555) 867-5309" not in result.deidentified_text
    assert "[MRN_1]" in result.deidentified_text
    assert "MRN-98765432" not in result.deidentified_text
    assert "[PROVIDER_NAME_1]" in result.deidentified_text
    assert "[EMAIL_1]" in result.deidentified_text

    # 2. Verify clinical facts are completely preserved intact!
    assert "Type 2 diabetes mellitus" in result.deidentified_text
    assert "hypertension" in result.deidentified_text
    assert "Tab Metformin 500mg BD" in result.deidentified_text

    # 3. Verify reversible restoration
    restored = deid.restore_phi(result.deidentified_text, result.surrogate_map)
    assert "Johnathan Doe" in restored
    assert "MRN-98765432" in restored


if __name__ == "__main__":
    test_phi_masking_and_restoration()
    print("All PHI De-identification tests passed successfully!")
