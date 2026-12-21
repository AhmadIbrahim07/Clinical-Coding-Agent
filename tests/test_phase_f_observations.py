"""
Phase F3: vitals and labs as FHIR R4 Observations with LOINC codes (FSD §5.2 "Lab/vitals ->
Observation (LOINC)"), and the source document as a DocumentReference.

- LOINC codes come from data/terminologies/loinc_observations.json (cited; not hard-coded).
- A value outside the plausibility range is not recorded (FR-404) and is flagged for review.
- A documented eGFR has no stated equation, so it is exported as text only (no guessed LOINC);
  an eGFR the system calculated (CKD-EPI 2021) is marked as derived.
"""
import base64
import uuid

from src.nlp.ner import ClinicalNER
from src.schemas.fhir import build_fhir_bundle
from tests.helpers import auth_client

VITALS = ("BP 150/95 mmHg, Pulse 88 /min, Temp 38.5 C, SpO2 96%, RR 18, Weight 70 kg, Height 170 cm\n"
          "HbA1c 8.2%\nDiagnosis: Type 2 diabetes mellitus\nRx:\nTab Metformin 500 mg BD\n")


def _vitals(text):
    return ClinicalNER().extract_entities(text)["vitals_labs"]


def test_extracts_more_vital_signs_with_evidence():
    v = _vitals(VITALS)
    assert v["heart_rate"] == 88 and v["temperature_c"] == 38.5 and v["spo2"] == 96
    assert v["respiratory_rate"] == 18 and v["height_cm"] == 170
    s, e = v["evidence_spans"]["heart_rate"]
    assert VITALS[s:e].startswith("Pulse 88")


def test_fahrenheit_and_metres_are_converted():
    v = _vitals("Temp 101.3 F, Height 1.62 m")
    assert v["temperature_c"] == 38.5 and v["height_cm"] == 162


def test_implausible_values_are_not_recorded():
    v = _vitals("Pulse 400, SpO2 140%, Temp 52 C")
    assert "heart_rate" not in v and "spo2" not in v and "temperature_c" not in v
    assert set(v["implausible_values"]) == {"heart_rate", "spo2", "temperature_c"}


def test_ambiguous_route_abbreviation_is_not_a_pulse():
    assert "heart_rate" not in _vitals("Diclofenac 100 mg PR 12 hourly")


def _bundle(text, **kw):
    c = auth_client()
    r = c.post("/v1/documents", json={"text": text + f"\nRef {uuid.uuid4().hex}", **kw})
    assert r.status_code == 200, r.text
    did = r.json()["document_id"]
    return c.get(f"/v1/documents/{did}/fhir").json(), r.json()["result"]


def _obs(bundle):
    return [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Observation"]


def _loinc(o):
    return {c["code"] for c in o["code"].get("coding", []) if c["system"] == "http://loinc.org"}


def test_observations_use_loinc_and_ucum():
    bundle, _ = _bundle(VITALS, date_of_service="2026-11-01")
    obs = _obs(bundle)
    by = {next(iter(_loinc(o)), o["code"].get("text")): o for o in obs}
    bp = by["85354-9"]
    comps = {c["code"]["coding"][0]["code"]: c["valueQuantity"] for c in bp["component"]}
    assert comps["8480-6"]["value"] == 150 and comps["8462-4"]["value"] == 95 and comps["8480-6"]["code"] == "mm[Hg]"
    assert by["8867-4"]["valueQuantity"] == {"value": 88, "unit": "/min", "system": "http://unitsofmeasure.org",
                                             "code": "/min"}
    assert by["29463-7"]["valueQuantity"]["code"] == "kg" and by["8302-2"]["valueQuantity"]["code"] == "cm"
    assert by["8310-5"]["valueQuantity"]["code"] == "Cel" and by["2708-6"]["valueQuantity"]["code"] == "%"
    assert by["4548-4"]["category"][0]["coding"][0]["code"] == "laboratory"
    assert by["8867-4"]["category"][0]["coding"][0]["code"] == "vital-signs"
    for o in obs:
        assert o["status"] == "preliminary" and o["meta"]["tag"][0]["code"] == "AI-generated-pending-review"
        assert o["effectiveDateTime"] == "2026-11-01"
        patient = next(e["fullUrl"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Patient")
        assert o["subject"]["reference"] == patient                # RB-47: fullUrls are real urn:uuid UUIDs


def test_documented_egfr_has_no_guessed_loinc():
    bundle, _ = _bundle("eGFR 45\nDiagnosis: Chronic kidney disease stage 3\n")
    egfr = [o for o in _obs(bundle) if "egfr" in o["code"].get("text", "").lower()]
    assert egfr and not _loinc(egfr[0]) and egfr[0]["valueQuantity"]["value"] == 45


def test_document_reference_holds_the_analysed_text():
    bundle, result = _bundle("Diagnosis: Essential hypertension\nRx:\nTab Amlodipine 5 mg OD")
    refs = [e for e in bundle["entry"] if e["resource"]["resourceType"] == "DocumentReference"]
    assert len(refs) == 1
    att = refs[0]["resource"]["content"][0]["attachment"]
    assert base64.b64decode(att["data"]).decode("utf-8") == result["raw_text"]   # evidence offsets refer to this text
    prov = next(e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Provenance")
    assert prov["entity"][0]["what"]["reference"] == refs[0]["fullUrl"]


def test_no_vitals_means_no_observations():
    bundle, _ = _bundle("Diagnosis: Essential hypertension")
    assert _obs(bundle) == []


def test_builder_works_without_date_of_service():
    from src.schemas.canonical import PipelineResult
    b = build_fhir_bundle(PipelineResult(document_id="d1", vitals_labs={"heart_rate": 70}))
    o = _obs(b)[0]
    assert "effectiveDateTime" not in o and _loinc(o) == {"8867-4"}
