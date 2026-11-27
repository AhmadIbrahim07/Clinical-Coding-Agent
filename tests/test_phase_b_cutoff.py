"""B4: ICD candidate cut-off (minimum score + top-N), no junk candidates."""
import pytest

from src.coding.retriever import ICDRetriever
from src.config import settings
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.schemas.canonical import AssertionType, CodedDiagnosis


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def test_uti_does_not_suggest_diabetes(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis: UTI\nRx:\nCap Amoxicillin 500mg TDS x 5d")
    codes = [c.code for d in r.diagnoses for c in d.codes]
    assert "E11.9" not in codes
    assert codes and codes[0] == "N39.0"


def test_candidates_respect_min_score_and_cap():
    d = CodedDiagnosis(documented_text="Essential hypertension", assertion=AssertionType.PRESENT)
    cands = ICDRetriever().retrieve_for_diagnosis(d)
    assert 0 < len(cands) <= settings.ICD_MAX_CANDIDATES
    assert all(c.confidence >= settings.ICD_MIN_CANDIDATE_SCORE for c in cands)


def test_unmatched_text_gets_no_codes_and_is_flagged(orch):
    r = orch.process_document("Allergies: NKDA\nDiagnosis:\nPatient admitted for review\nRx:\nTab Amlodipine 5mg OD")
    d = r.diagnoses[0]
    assert d.codes == []
    assert "no_code_candidate_above_threshold" in d.rule_flags
    assert r.overall_status.value != "ready_for_quick_approval"


def test_cutoff_configurable(monkeypatch):
    monkeypatch.setattr(settings, "ICD_MAX_CANDIDATES", 2)
    d = CodedDiagnosis(documented_text="Type 2 diabetes mellitus", assertion=AssertionType.PRESENT)
    assert len(ICDRetriever().retrieve_for_diagnosis(d)) <= 2
