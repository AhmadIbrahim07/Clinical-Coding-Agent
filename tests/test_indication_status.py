"""
Indication status (user request 2026-11-26), general:

- supported / plausible: the knowledge base lists an indication matching a documented diagnosis;
- unknown: the drug is in the catalogue but the knowledge base has no entry linking it to the
  documented diagnoses (absence of evidence is not evidence of a mismatch) -> no review reason by itself;
- unsupported: ONLY when the knowledge base explicitly says the drug is not indicated for a documented
  diagnosis ("not_indicated_for" in the drug's knowledge entry) -> review reason, as before.
Development data: amoxicillin lists urinary tract infection (US prescribing information, genitourinary
tract infections).
"""
import pytest

from src.pipeline.orchestrator import ClinicalPipelineOrchestrator


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def _run(orch, dx, rx):
    return orch.process_document(f"Age: 40 years\nSex: Male\nAllergies: NKDA\nDiagnosis:\n{dx}\nRx:\n{rx}\n",
                                 date_of_service="2026-11-03")


@pytest.mark.parametrize("dx,rx,expected", [
    ("Urinary tract infection", "Cap Amoxicillin 500mg TDS x 7d", "supported"),
    ("UTI", "Cap Amoxicillin 500mg TDS x 7d", "supported"),
    ("Essential hypertension", "Tab Lisinopril 10mg OD", "supported"),
    ("Osteoarthritis", "Tab Metformin 500mg BD", "unknown"),          # in catalogue, no KB link to OA
    ("Headache", "Tab Atorvastatin 20mg OD", "unknown"),
    ("Essential hypertension", "Tab Omeprazole 20mg OD", "unknown"),
])
def test_status_per_drug_diagnosis_pair(orch, dx, rx, expected):
    r = _run(orch, dx, rx)
    assert r.medications[0].rxnorm_cui
    assert r.medications[0].indication_check.value == expected, (dx, rx)


def test_unknown_adds_no_review_reason(orch):
    r = _run(orch, "Osteoarthritis", "Tab Metformin 500mg BD")
    assert not any(x.startswith("indication_") for x in r.routing_reasons), r.routing_reasons


def test_unsupported_only_when_the_knowledge_base_says_so(orch, monkeypatch):
    cat = orch.indication_checker.catalog
    real = cat.get_drug_by_generic

    def with_negative(name):
        e = real(name)
        if e is not None and name.lower().startswith("metformin"):
            e = dict(e, not_indicated_for=["osteoarthritis"])
        return e
    monkeypatch.setattr(cat, "get_drug_by_generic", with_negative)
    r = _run(orch, "Osteoarthritis", "Tab Metformin 500mg BD")
    m = r.medications[0]
    assert m.indication_check.value == "unsupported" and m.matched_diagnosis_id == r.diagnoses[0].id
    assert any(x.startswith("indication_unsupported:Metformin") for x in r.routing_reasons)
    r = _run(orch, "Type 2 diabetes mellitus", "Tab Metformin 500mg BD")    # a listed indication still wins
    assert r.medications[0].indication_check.value == "supported"


def test_no_documented_diagnosis_is_unknown(orch):
    r = orch.process_document("Allergies: NKDA\nRx:\nTab Lisinopril 10mg OD\n", date_of_service="2026-11-03")
    assert r.medications[0].indication_check.value == "unknown"
    assert not any(x.startswith("indication_") for x in r.routing_reasons)
