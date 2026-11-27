"""
Regression (user test, 26 Nov 2026): "Cap Amoxicillin 500mg TDS x 7d" under the header
"Prescriptions (Rx):" with a penicillin allergy produced NO medication, so the allergy alert never
fired. Cause: the header with a parenthesis was not recognised, the line stayed in the Diagnosis
section, and the diagnosis loop skipped it as "looks like Rx" without extracting it.

Rules applied (CLAUDE.md: abstain over guess; never drop a medication line silently):
- section headers may carry a short parenthetical ("Prescriptions (Rx):", "Diagnosis (provisional):");
- a medication-looking line outside the Rx section is still extracted, and the document is flagged;
- an Rx-section line that cannot be resolved but reads like a prescription (frequency / duration
  words) is kept as an unresolved medication and the document is held for the prescriber;
- combination names written with a hyphen resolve when every part is an exact ingredient.
"""
import json

import pytest

from src.config import settings
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator

NOTE = """PATIENT CLINICAL NOTE & PRESCRIPTION
Date: 2026-11-03
Patient: Omar Ali (Male, 34 yo)
Chief Complaint: Burning urination
Allergies: Allergic to penicillin (rash)

Diagnosis:
1. Urinary tract infection

Prescriptions (Rx):
1. Cap Amoxicillin 500mg TDS x 7d
"""


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def _real():
    p = settings.BUILD_DIR / "manifest.json"
    return (settings.TERMINOLOGY_BACKEND != "stub" and p.exists()
            and json.loads(p.read_text()).get("rxnorm"))


def _meds(r):
    return [m.generic_name.lower() for m in r.medications]


def test_user_note_extracts_amoxicillin_and_fires_the_penicillin_allergy_alert(orch):
    r = orch.process_document(NOTE)
    assert _meds(r) == ["amoxicillin"]
    m = r.medications[0]
    assert m.rxnorm_cui and m.dose.value == 500 and m.doses_per_day == 3
    allergy = [a for a in r.safety_alerts if a.alert_type.value == "drug_allergy"]
    assert allergy, [a.alert_type.value for a in r.safety_alerts]
    assert "Amoxicillin" in allergy[0].implicated_drugs and allergy[0].severity.value in ("contraindicated", "major")
    assert r.overall_status.value != "ready_for_quick_approval"


@pytest.mark.parametrize("header", ["Prescriptions (Rx):", "Rx (outpatient):", "Medicines:", "Meds:",
                                    "Prescription:", "Medications (current):"])
def test_rx_header_variants(orch, header):
    r = orch.process_document(f"Diagnosis: Urinary tract infection\n{header}\nCap Amoxicillin 500mg TDS x 7d\n")
    assert _meds(r) == ["amoxicillin"], header


def test_diagnosis_header_with_parenthetical(orch):
    r = orch.process_document("Diagnosis (provisional):\nUrinary tract infection\nRx:\nCap Amoxicillin 500mg TDS x 7d\n")
    assert any("urinary tract infection" in (d.documented_text or "").lower() for d in r.diagnoses)
    assert _meds(r) == ["amoxicillin"]


def test_medication_line_inside_diagnosis_section_is_kept_and_flagged(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis:\n1. Urinary tract infection\n2. Cap Amoxicillin 500mg TDS x 7d\n")
    assert _meds(r) == ["amoxicillin"]
    assert any(f.startswith("medication_line_outside_rx_section") for f in r.routing_reasons)
    assert r.overall_status.value != "ready_for_quick_approval"


@pytest.mark.parametrize("line", ["Zorblax BD x 5 days", "Tab Zorblax 20mg OD x 5d", "Zorblax 1-0-1 for 5 days"])
def test_unknown_drug_line_is_kept_unresolved_and_held(orch, line):
    r = orch.process_document(f"Allergies: NKDA\nDiagnosis: Fever\nRx:\n{line}\n")
    assert len(r.medications) == 1, line
    m = r.medications[0]
    assert m.rxnorm_cui is None and "unresolved_drug" in m.parse_flags
    assert r.overall_status.value == "hold_verify_prescriber"


@pytest.mark.parametrize("line", ["Review after 5 days", "Plenty of oral fluids", "Follow up in 1 week"])
def test_instructions_in_rx_section_are_not_medications(orch, line):
    r = orch.process_document(f"Allergies: NKDA\nDiagnosis: Fever\nRx:\nTab Paracetamol 500mg TDS x 3d\n{line}\n")
    assert _meds(r) == ["acetaminophen"] or _meds(r) == ["paracetamol"]


@pytest.mark.skipif(not _real(), reason="RxNorm store not built")
@pytest.mark.parametrize("name,parts", [
    ("Amoxicillin-Clavulanate", {"amoxicillin", "clavulanate"}),
    ("Trimethoprim-Sulfamethoxazole", {"trimethoprim", "sulfamethoxazole"}),
    ("Sulfamethoxazole/Trimethoprim", {"trimethoprim", "sulfamethoxazole"}),
])
def test_hyphenated_combinations_resolve_on_the_store(name, parts):
    from src.terminology.loader import get_rxnorm_catalog
    rec = get_rxnorm_catalog().lookup_exact(name)
    assert rec and len(rec["ingredient_rxcuis"]) == 2
    assert {p.strip().lower() for p in rec["generic_name"].split("/")} == parts


@pytest.mark.skipif(not _real(), reason="RxNorm store not built")
def test_common_antibiotics_are_recognised_on_the_store():
    from src.terminology.loader import get_rxnorm_catalog
    c = get_rxnorm_catalog()
    names = ["amoxicillin", "amoxicillin-clavulanate", "co-amoxiclav", "azithromycin", "cephalexin", "cefuroxime",
             "ceftriaxone", "cefixime", "cefdinir", "ciprofloxacin", "levofloxacin", "doxycycline", "nitrofurantoin",
             "trimethoprim-sulfamethoxazole", "co-trimoxazole", "clindamycin", "metronidazole", "penicillin v",
             "dicloxacillin", "clarithromycin", "erythromycin", "linezolid", "vancomycin", "ampicillin", "fosfomycin"]
    assert [n for n in names if not c.lookup_exact(n)] == []
    # ambiguous or not marketed in the US: never guessed (held for the prescriber instead)
    assert c.lookup_exact("penicillin") is None and c.lookup_exact("flucloxacillin") is None
