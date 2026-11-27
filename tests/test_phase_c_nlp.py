"""C1: sentence-level extraction independent of section headers (+ optional LLM ensemble)."""
import json

import pytest

from src.config import settings
from src.nlp.ner import ClinicalNER

STORE = settings.TERMINOLOGY_BACKEND != "stub" and (settings.BUILD_DIR / "manifest.json").exists() and \
    json.loads((settings.BUILD_DIR / "manifest.json").read_text()).get("rxnorm")
store = pytest.mark.skipif(not STORE, reason="needs built ICD/RxNorm stores (dictionaries)")


@pytest.fixture(scope="module")
def ner():
    return ClinicalNER()


FREE_TEXT = ("Complains of cough and fever for 3 days. No chest pain. "
             "Started Cap Amoxicillin 500mg TDS x 5 days.")


def _by_text(res):
    return {(d.concept_text or d.documented_text).lower(): d for d in res["diagnoses"]}


@store
def test_free_text_note_symptoms_and_meds(ner):
    res = ner.extract_entities(FREE_TEXT)
    d = _by_text(res)
    assert d["cough"].assertion.value == "present" and d["fever"].assertion.value == "present"
    assert d["chest pain"].assertion.value == "absent"
    assert len(res["medications"]) == 1
    m = res["medications"][0]
    assert (m.generic_name, m.dose.value, m.dose.unit, m.frequency_standardized, m.duration_days) == \
           ("Amoxicillin", 500.0, "mg", "Three times daily", 5)


@store
def test_spans_point_at_source_text(ner):
    res = ner.extract_entities(FREE_TEXT)
    for d in res["diagnoses"]:
        e = d.evidence[0]
        assert FREE_TEXT[e.start:e.end] == e.text and e.page == 1
    m = res["medications"][0].evidence[0]
    assert FREE_TEXT[m.start:m.end] == m.text and "Amoxicillin" in m.text


@pytest.mark.parametrize("text", [
    "Allergies: NKDA\nDiagnosis: Hypertension\nRx:\nTab Amlodipine 5mg OD\nReview after 5 days",
    "Allergies: NKDA\nPatient advised to drink plenty of water and rest.\nDiagnosis: Fever",
    "Allergic to amoxicillin.\nDiagnosis: UTI",
    "Stopped metformin last month because of GI upset.\nDiagnosis: Hypertension",
])
def test_prose_never_becomes_a_medication(ner, text):
    names = [m.generic_name.lower() for m in ner.extract_entities(text)["medications"]]
    assert all("review" not in n and "water" not in n and "amoxicillin" not in n and "metformin" not in n
               for n in names), names


def test_rx_section_instruction_goes_to_advice(ner):
    res = ner.extract_entities("Rx:\nTab Amlodipine 5mg OD\nReview after 5 days")
    assert len(res["medications"]) == 1
    assert any("Review after 5 days" in a for a in res["advice"])


@store
def test_history_and_family_sections_set_assertion(ner):
    res = ner.extract_entities("Past medical history: asthma\nFamily history: diabetes\nHPI: Complains of cough.")
    d = _by_text(res)
    assert d["asthma"].assertion.value == "historical"
    assert d["diabetes"].assertion.value == "family"
    assert d["cough"].assertion.value == "present"


@store
def test_no_double_counting_between_section_and_prose(ner):
    res = ner.extract_entities("HPI: Known hypertension, on treatment.\nDiagnosis: Hypertension\nRx:\nTab Amlodipine 5mg OD")
    htn = [d for d in res["diagnoses"] if (d.concept_text or d.documented_text).lower() == "hypertension"]
    assert len(htn) == 1


@store
def test_prose_medication_without_dose_is_held_not_guessed(ner):
    res = ner.extract_entities("Patient is on metformin for diabetes.")
    m = res["medications"][0]
    assert m.generic_name == "Metformin" and "missing_dose" in m.parse_flags and "missing_frequency" in m.parse_flags


def test_symptom_entity_type():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    if not STORE:
        pytest.skip("needs ICD store")
    r = ClinicalPipelineOrchestrator().process_document("Allergies: NKDA\nComplains of fever for 2 days.")
    fever = [d for d in r.diagnoses if (d.concept_text or "").lower() == "fever"][0]
    assert fever.entity_type == "symptom" and fever.codes[0].code == "R50.9"


# ------------------------------------------------------------------ LLM ensemble (fake provider)
def test_llm_ensemble_is_constrained_to_text_and_vocabularies(ner, monkeypatch):
    from src.llm import provider as P
    fake = P.FakeProvider(responses=[json.dumps({"entities": [
        {"type": "diagnosis", "text": "fever", "assertion": "present"},
        {"type": "diagnosis", "text": "malaria", "assertion": "present"},          # not in the text
        {"type": "medication", "text": "Zzzfakedrug", "assertion": "present"},     # not in RxNorm
    ]})])
    monkeypatch.setattr(P, "get_provider", lambda: fake)
    monkeypatch.setattr(settings, "LLM_EXTRACTION_ENSEMBLE", True)
    res = ner.extract_entities("Patient reports fever. Zzzfakedrug mentioned in passing.")
    texts = [(d.concept_text or d.documented_text).lower() for d in res["diagnoses"]]
    assert "malaria" not in texts
    assert not any(m.generic_name == "Zzzfakedrug" for m in res["medications"])
    assert fake.calls and fake.calls[0]["temperature"] == 0
