"""
Integration Tests for FastAPI Endpoints and FHIR Generation
"""

# Phase D (D2): endpoints require authentication; tests log in via tests.helpers.auth_client.
from fastapi.testclient import TestClient
from src.api.app import app
from tests.helpers import auth_client

client = auth_client()
auditor = auth_client(("auditor",))


def test_health_endpoint():
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "healthy"
    assert "pipeline_version" in data


def test_root_redirect_to_ui():
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "/ui/"


def test_favicon_no_content():
    resp = client.get("/favicon.ico")
    assert resp.status_code == 204


def test_submit_document_and_review():
    doc_text = """
    Patient: 62 yo male
    Vitals: eGFR: 28 mL/min
    Diagnosis:
    1. Type 2 diabetes mellitus with CKD stage 3
    Prescriptions:
    1. Tab Metformin 500mg BD
    """
    # 1. Submit document
    resp = client.post("/v1/documents", json={"text": doc_text, "patient_id": "P-999"})
    assert resp.status_code == 200
    data = resp.json()
    doc_id = data["document_id"]
    assert doc_id is not None
    assert data["overall_status"] == "mandatory_review"

    # 2. Get FHIR R4 Bundle
    fhir_resp = client.get(f"/v1/documents/{doc_id}/fhir")
    assert fhir_resp.status_code == 200
    bundle = fhir_resp.json()
    assert bundle["resourceType"] == "Bundle"
    assert bundle["total"] > 0

    # 3. Submit review with mandatory per-alert override justification (BRU-4).
    # Changed in Phase A (A10): general `comments` no longer satisfy BRU-4; every severe
    # alert needs its own override_reasons[alert_id] entry with a reason code.
    severe_ids = [a["id"] for a in data["result"]["safety_alerts"]
                  if a["severity"] in ("contraindicated", "major")]
    assert severe_ids
    comments_only = client.post(f"/v1/documents/{doc_id}/review", json={
        "reviewer_id": "DR-ANAND-01", "reviewer_role": "doctor", "action": "accept",
        "comments": "Benefits outweigh risks; patient closely monitored by nephrologist."
    })
    assert comments_only.status_code == 422
    rev_resp = client.post(f"/v1/documents/{doc_id}/review", json={
        "reviewer_id": "DR-ANAND-01",
        "reviewer_role": "doctor",
        "action": "accept",
        "override_reasons": {aid: {"reason_code": "monitoring_in_place",
                                   "justification": "Patient closely monitored by nephrologist."}
                             for aid in severe_ids},
        "comments": "Benefits outweigh risks; patient closely monitored by nephrologist."
    })
    assert rev_resp.status_code == 200
    rev_data = rev_resp.json()
    assert rev_data["status"] == "success"

    # 4. Check Audit Trail
    audit_resp = auditor.get("/v1/audit/logs")
    assert audit_resp.status_code == 200
    audit_data = audit_resp.json()
    assert audit_data["chain_integrity_verified"] is True
    assert audit_data["total_records"] >= 2


def test_search_codes():
    resp = client.get("/v1/codes/search?q=hypertension")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["results"]) > 0
    assert any(c["code"] == "I10" for c in data["results"])


def test_normalize_drug():
    resp = client.post("/v1/drugs/normalize", json={"query": "Lipitor"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["generic_name"] == "Atorvastatin"
    assert data["rxnorm_cui"] == "83367"


if __name__ == "__main__":
    test_health_endpoint()
    test_submit_document_and_review()
    test_search_codes()
    test_normalize_drug()
    print("All FastAPI API endpoint tests passed successfully!")
