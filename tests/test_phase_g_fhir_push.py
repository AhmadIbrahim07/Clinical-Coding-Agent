"""
Phase G4: FHIR R4 REST push of approved results (client decision 2026-11-25: "Build FHIR R4 REST
push first"; BR-030: nothing reaches a system of record before explicit human approval).

- Only an "accept" decision queues a push; hold / reject / no review never do. Off by default.
- One FHIR transaction Bundle per document. Patients and encounters are never created in the EHR:
  resources reference the EHR's own Patient / Encounter ("Patient/123" as received, or a
  conditional reference on the MRN when FHIR_PATIENT_IDENTIFIER_SYSTEM is set). Without a usable
  patient reference nothing is sent (failed: no_patient_reference).
- Approved diagnoses go as verificationStatus=confirmed with a human-reviewed tag; medications stay
  draft proposals (never orders). Every resource gets a stable identifier and a conditional create
  (ifNoneExist), so a retried transaction does not duplicate data. fullUrls are real urn:uuid UUIDs.
- Failures retry with backoff, then dead-letter; every attempt is audited (status codes, counts).
- Auth: none, a static bearer token, or OAuth2 client credentials (token cached until expiry).
"""
import json
import re
import uuid

import httpx
import pytest

from tests.helpers import PRODUCTION_BASE as PB

from src.config import Settings, settings
from src.integration import fhir_push
from tests.helpers import auth_client

BASE = "https://fhir.hospital.example/r4"
NOTE = "Diagnosis: Essential hypertension\nAllergies: Sulfa\nPulse 80\nRx:\nTab Amlodipine 5 mg OD x 30 days\nRef {}"


class FakeFhir:
    def __init__(self):
        self.requests = []
        self.status = 200
        self.token_requests = 0

    def __call__(self, request: httpx.Request):
        if request.url.path.endswith("/token"):
            self.token_requests += 1
            return httpx.Response(200, json={"access_token": "tok-cc", "expires_in": 300, "token_type": "bearer"})
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"resourceType": "OperationOutcome"})
        body = json.loads(request.content)
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "transaction-response", "entry": [
            {"response": {"status": "201 Created", "location": f"{e['request']['url']}/{i}/_history/1"}}
            for i, e in enumerate(body["entry"])]})


@pytest.fixture
def fhir(monkeypatch):
    srv = FakeFhir()
    monkeypatch.setattr(settings, "FHIR_PUSH_ENABLED", True)
    monkeypatch.setattr(settings, "FHIR_PUSH_BASE_URL", BASE)
    monkeypatch.setattr(settings, "FHIR_PUSH_AUTH", "bearer")
    monkeypatch.setattr(settings, "FHIR_PUSH_TOKEN", "static-token")
    monkeypatch.setattr(settings, "FHIR_PATIENT_IDENTIFIER_SYSTEM", None)
    monkeypatch.setattr(fhir_push, "_transport", httpx.MockTransport(srv))
    return srv


def _accepted(c, patient="Patient/p-9", encounter="Encounter/e-4", action="accept"):
    r = c.post("/v1/documents", json={"text": NOTE.format(uuid.uuid4().hex), "patient_id": patient,
                                      "encounter_id": encounter, "date_of_service": "2026-11-01"})
    body = r.json()
    reasons = {a["id"]: {"reason_code": "monitoring_in_place", "justification": "ok"}
               for a in body["result"]["safety_alerts"] if a["severity"] in ("contraindicated", "major")}
    rv = c.post(f"/v1/documents/{body['document_id']}/review", json={"action": action, "override_reasons": reasons})
    assert rv.status_code == 200, rv.text
    return body["document_id"]


def test_accept_pushes_a_transaction_bundle(fhir):
    c = auth_client()
    did = _accepted(c)
    assert c.get(f"/v1/documents/{did}/fhir-push").json()["status"] == "sent"
    req = fhir.requests[-1]
    assert str(req.url).rstrip("/") == BASE and req.method == "POST"
    assert req.headers["authorization"] == "Bearer static-token"
    assert req.headers["content-type"].startswith("application/fhir+json")
    b = json.loads(req.content)
    assert b["resourceType"] == "Bundle" and b["type"] == "transaction"
    types = [e["resource"]["resourceType"] for e in b["entry"]]
    assert "Patient" not in types and "Encounter" not in types
    assert {"Condition", "MedicationRequest", "AllergyIntolerance", "Observation", "DocumentReference", "Provenance"} <= set(types)
    for e in b["entry"]:
        assert re.fullmatch(r"urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", e["fullUrl"])
        assert e["request"]["method"] == "POST" and e["request"]["url"] == e["resource"]["resourceType"]
        if e["resource"]["resourceType"] != "Provenance":
            assert e["request"]["ifNoneExist"].startswith("identifier=urn:clinical-agent:resource|")
    cond = next(e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "Condition")
    assert cond["verificationStatus"]["coding"][0]["code"] == "confirmed"
    assert cond["subject"] == {"reference": "Patient/p-9"} and cond["encounter"] == {"reference": "Encounter/e-4"}
    assert cond["meta"]["tag"][0]["code"] == "human-reviewed"
    med = next(e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "MedicationRequest")
    assert med["status"] == "draft" and med["intent"] == "proposal"
    prov = next(e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "Provenance")
    assert any("coder" in a["who"].get("display", "") or "doctor" in a["who"].get("display", "") for a in prov["agent"])
    text = json.dumps(b)
    assert "urn:uuid:patient-" not in text and "urn:uuid:encounter-" not in text
    status = c.get(f"/v1/documents/{did}/fhir-push").json()
    assert status["server_locations"] and status["attempts"] == 1


@pytest.mark.parametrize("action", ["hold", "reject"])
def test_only_accept_pushes(fhir, action):
    c = auth_client()
    did = _accepted(c, action=action)
    assert fhir.requests == [] and c.get(f"/v1/documents/{did}/fhir-push").json()["status"] == "not_queued"


def test_disabled_by_default(monkeypatch):
    assert settings.FHIR_PUSH_ENABLED is False
    c = auth_client()
    did = _accepted(c)
    assert c.get(f"/v1/documents/{did}/fhir-push").json()["status"] == "not_queued"


def test_mrn_uses_conditional_reference_or_blocks(fhir, monkeypatch):
    c = auth_client()
    did = _accepted(c, patient="MRN12345", encounter=None)
    st = c.get(f"/v1/documents/{did}/fhir-push").json()
    assert st["status"] == "failed" and st["error"] == "no_patient_reference" and fhir.requests == []
    monkeypatch.setattr(settings, "FHIR_PATIENT_IDENTIFIER_SYSTEM", "urn:oid:2.16.840.1.113883.19.5")
    did = _accepted(c, patient="MRN67890", encounter=None)
    b = json.loads(fhir.requests[-1].content)
    cond = next(e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "Condition")
    assert cond["subject"]["reference"] == "Patient?identifier=urn:oid:2.16.840.1.113883.19.5|MRN67890"
    assert "encounter" not in cond


def test_failure_retries_then_dead_letters(fhir, monkeypatch):
    monkeypatch.setattr(settings, "FHIR_PUSH_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(settings, "FHIR_PUSH_BACKOFF_SECONDS", 0)
    fhir.status = 503
    c = auth_client()
    did = _accepted(c)
    st = c.get(f"/v1/documents/{did}/fhir-push").json()
    assert st["status"] == "retry" and st["attempts"] == 1 and st["last_http_status"] == 503
    fhir_push.service().process_due()
    assert c.get(f"/v1/documents/{did}/fhir-push").json()["status"] == "dead_letter"
    admin = auth_client(roles=("admin",))
    fhir.status = 200
    assert admin.post(f"/v1/admin/fhir-push/{did}/retry").json()["status"] == "sent"
    log = auth_client(roles=("auditor",)).get("/v1/audit/logs?limit=100").json()["recent_entries"]
    kinds = [e["event_type"] for e in log if e["document_id"] == did]
    assert "FHIR_PUSH_FAILED" in kinds and "FHIR_PUSH_SENT" in kinds


def test_client_credentials_token_is_cached(fhir, monkeypatch):
    monkeypatch.setattr(settings, "FHIR_PUSH_AUTH", "client_credentials")
    monkeypatch.setattr(settings, "FHIR_PUSH_TOKEN_URL", "https://auth.hospital.example/token")
    monkeypatch.setattr(settings, "FHIR_PUSH_CLIENT_ID", "cds-agent")
    monkeypatch.setattr(settings, "FHIR_PUSH_CLIENT_SECRET", "s3cret")
    fhir_push.service()._token = None
    c = auth_client()
    _accepted(c)
    _accepted(c)
    assert fhir.token_requests == 1 and fhir.requests[-1].headers["authorization"] == "Bearer tok-cc"


def test_production_requires_https_fhir_endpoint():
    base = PB
    with pytest.raises(ValueError):
        Settings(**base, FHIR_PUSH_ENABLED=True, FHIR_PUSH_BASE_URL="http://ehr.local/fhir")
    Settings(**base, FHIR_PUSH_ENABLED=True, FHIR_PUSH_BASE_URL="https://ehr.local/fhir")


def test_provenance_recorded_is_a_valid_fhir_instant(fhir):
    # Found by HAPI's $validate on a live server: FHIR "instant" requires a time zone.
    did = _accepted(auth_client())
    b = json.loads(fhir.requests[-1].content)
    prov = next(e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "Provenance")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})", prov["recorded"]), prov["recorded"]
