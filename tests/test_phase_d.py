"""Phase D: persistence + queue (D1), auth (D2), de-identification (D3), config (D5), feedback governance (D6), metrics/logging (D4)."""
import io
import json
import logging
import os
import stat
from datetime import timedelta

import pytest

from tests.helpers import PRODUCTION_BASE as PB
from fastapi.testclient import TestClient

from src.api.app import app
from src.config import Settings, settings
from tests.helpers import PASSWORD, auth_client, ensure_user, unique_text

DOC = "Allergies: NKDA\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5mg OD"
SEVERE = "Allergic to penicillin.\nDiagnosis: UTI\nRx:\nCap Amoxicillin 500mg TDS x 5d"


@pytest.fixture(scope="module")
def clin():
    return auth_client(("doctor", "coder", "pharmacist"))


# ------------------------------------------------------------------ D1
def test_raw_store_is_write_once_and_tamper_evident(tmp_path):
    from src.storage.raw_store import RawStore, RawStoreIntegrityError
    rs = RawStore(tmp_path)
    sha, p, created = rs.put(b"hello")
    assert created and not (os.stat(p).st_mode & stat.S_IWRITE)
    assert rs.put(b"hello")[2] is False
    os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    p.write_bytes(b"tampered")
    with pytest.raises(RawStoreIntegrityError):
        rs.get(sha)


def test_ingest_is_idempotent_by_checksum(clin):
    text = unique_text(DOC)
    a = clin.post("/v1/documents", json={"text": text}).json()
    b = clin.post("/v1/documents", json={"text": text}).json()
    assert a["document_id"] == b["document_id"] and b["duplicate"] is True and a["duplicate"] is False


def test_result_persisted_and_survives_new_service(clin):
    from src.storage.documents import DocumentService
    did = clin.post("/v1/documents", json={"text": unique_text(DOC)}).json()["document_id"]
    r = DocumentService().result(did, "default_tenant")
    assert r is not None and r.document_id == did


def test_async_mode_queue_and_worker(clin, monkeypatch):
    from src.api import routes
    from src.storage.documents import Worker
    monkeypatch.setattr(settings, "PROCESSING_MODE", "async")
    r = clin.post("/v1/documents", json={"text": unique_text(DOC)})
    assert r.status_code == 202 and r.json()["status"] == "queued"
    did = r.json()["document_id"]
    assert clin.get(f"/v1/documents/{did}/result").status_code == 409
    w = Worker(routes.documents)
    while w.process_once():
        pass
    st = clin.get(f"/v1/documents/{did}/status").json()
    assert st["status"] == "completed" and st["job_status"] == "completed"
    assert clin.get(f"/v1/documents/{did}/result").status_code == 200


def test_retry_then_dead_letter_then_requeue(monkeypatch):
    from src.storage.documents import DocumentService

    class Boom:
        def process_document(self, **k):
            raise ValueError("contains PHI: John Doe")  # message must never be stored

    monkeypatch.setattr(settings, "JOB_RETRY_BACKOFF_SECONDS", 0)
    svc = DocumentService(orchestrator=Boom())
    doc, _ = svc.ingest(unique_text(DOC).encode(), tenant_id="t-dlq")
    for _ in range(settings.JOB_MAX_ATTEMPTS):
        svc.process_now(doc.id)
    d = svc.get(doc.id, "t-dlq")
    assert d.status == "dead_letter" and d.error_code == "ValueError"
    j = svc.job(doc.id)
    assert j.status == "dead_letter" and "John" not in (j.last_error or "")
    assert svc.requeue_dead_letter(doc.id) and svc.get(doc.id, "t-dlq").status == "queued"


def test_tenant_isolation(clin):
    other = auth_client(("doctor",), tenant="tenant_b")
    did = clin.post("/v1/documents", json={"text": unique_text(DOC)}).json()["document_id"]
    assert other.get(f"/v1/documents/{did}/result").status_code == 404
    # same text in another tenant is a separate document
    t = unique_text(DOC)
    assert clin.post("/v1/documents", json={"text": t}).json()["document_id"] != \
        other.post("/v1/documents", json={"text": t}).json()["document_id"]


# ------------------------------------------------------------------ D2
def test_unauthenticated_and_wrong_role():
    anon = TestClient(app)
    assert anon.post("/v1/documents", json={"text": DOC}).status_code == 401
    assert anon.get("/health").status_code == 200 and anon.get("/cds-services").status_code == 200
    assert auth_client(("auditor",)).post("/v1/documents", json={"text": DOC}).status_code == 403
    assert auth_client(("doctor",)).get("/v1/audit/logs").status_code == 403


def test_reviewer_identity_from_token_not_body(clin):
    did = clin.post("/v1/documents", json={"text": unique_text(DOC)}).json()["document_id"]
    r = clin.post(f"/v1/documents/{did}/review", json={"reviewer_id": "SOMEONE-ELSE", "action": "reject"})
    assert r.status_code == 200 and clin.username in r.json()["message"] and "SOMEONE-ELSE" not in r.json()["message"]
    audit = auth_client(("auditor",)).get("/v1/audit/logs?limit=200").json()["recent_entries"]
    ev = [e for e in audit if e.get("event_type") == "HUMAN_REVIEW_DECISION" and e.get("document_id") == did][-1]
    assert clin.username in ev["user_id"]


def test_reviewer_role_must_belong_to_token():
    doc_only = auth_client(("doctor",))
    did = doc_only.post("/v1/documents", json={"text": unique_text(DOC)}).json()["document_id"]
    assert doc_only.post(f"/v1/documents/{did}/review", json={"reviewer_role": "pharmacist", "action": "reject"}).status_code == 403


def test_admin_requires_mfa():
    secret = ensure_user("mfa-admin", ("admin",))
    c = TestClient(app)
    assert c.post("/v1/auth/login", json={"username": "mfa-admin", "password": PASSWORD}).status_code == 401
    from src.auth.security import totp
    assert c.post("/v1/auth/login", json={"username": "mfa-admin", "password": PASSWORD, "otp": totp(secret)}).status_code == 200


def test_lockout_after_failed_logins():
    ensure_user("lockme", ("coder",))
    c = TestClient(app)
    for _ in range(5):
        c.post("/v1/auth/login", json={"username": "lockme", "password": "wrong-password-123"})
    r = c.post("/v1/auth/login", json={"username": "lockme", "password": PASSWORD})
    assert r.status_code == 401 and "locked" in r.json()["detail"]


def test_logout_revokes_and_idle_timeout():
    from src.storage.db import SessionRow, User, session, utcnow
    c = auth_client(("coder",), username="timeout-user")
    assert c.get("/v1/auth/me").status_code == 200
    with session() as s:  # age only this user's sessions (other module fixtures stay valid)
        for row in s.query(SessionRow).join(User, SessionRow.user_id == User.id).filter(User.username == "timeout-user"):
            row.last_seen = utcnow() - timedelta(minutes=settings.SESSION_IDLE_TIMEOUT_MINUTES + 1)
        s.commit()
    r = c.get("/v1/auth/me")
    assert r.status_code == 401 and "idle" in r.json()["detail"]
    c2 = auth_client(("coder",), username="logout-user")
    assert c2.post("/v1/auth/logout").status_code == 200
    assert c2.get("/v1/auth/me").status_code == 401


def test_cors_no_wildcard():
    r = TestClient(app).options("/v1/documents", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") not in ("*", "https://evil.example")
    assert r.headers.get("access-control-allow-credentials") != "true"


def test_production_settings_are_enforced():
    with pytest.raises(ValueError):
        Settings(**{**PB, "JWT_SECRET": None})
    with pytest.raises(ValueError):
        Settings(**PB, AUTH_ENABLED=False)
    with pytest.raises(ValueError):
        Settings(**PB, CORS_ALLOWED_ORIGINS=["*"])
    Settings(**PB)


def test_tenant_config_formulary_and_jurisdiction():
    admin = auth_client(("admin",), username="cfg-admin", tenant="tenant_cfg")
    doctor = auth_client(("doctor",), username="cfg-doc", tenant="tenant_cfg")
    assert admin.put("/v1/admin/config", json={"jurisdiction": "US", "formulary": ["acetaminophen"]}).status_code == 200
    r = doctor.post("/v1/documents", json={"text": unique_text(DOC)}).json()["result"]
    assert any(x.startswith("non_formulary:") for x in r["routing_reasons"])
    assert admin.put("/v1/admin/config", json={"jurisdiction": "XX"}).status_code == 422
    assert doctor.get("/v1/admin/config").status_code == 403
    assert "JWT_SECRET" in admin.get("/v1/admin/config").json()["global"]
    assert admin.get("/v1/admin/config").json()["global"]["JWT_SECRET"] in (None, "***")


# ------------------------------------------------------------------ D3
NOTE = ("Patient: Ramesh Kumar, 92 years old male\nDOB: 03/05/1934  UHID: AP-2026-00981  Mobile: 98765 43210\n"
        "Address: 12 MG Road, Chennai, PIN: 600034\nSeen on 12 March 2026 by Dr. Anita Rao.\n"
        "Diagnosis: Parkinson disease; Type 2 diabetes mellitus\nRx: Tab Metformin 500mg BD x 30 days.\n"
        "Insurance policy no: STAR-99812345. Email ramesh.k@example.com")


def test_deid_masks_identifiers_and_keeps_clinical_content():
    from src.nlp.deid import PHIDeidentifier
    out = PHIDeidentifier().mask_phi(NOTE).deidentified_text
    for phi in ["Ramesh Kumar", "03/05/1934", "AP-2026-00981", "98765 43210", "12 MG Road", "600034",
                "12 March 2026", "Anita Rao", "STAR-99812345", "ramesh.k@example.com", "92 years"]:
        assert phi not in out, phi
    for keep in ["Parkinson disease", "Type 2 diabetes mellitus", "Tab Metformin 500mg BD x 30 days"]:
        assert keep in out, keep


def test_deid_api_stores_map_encrypted_and_restore_is_controlled(clin):
    m = clin.post("/v1/deid/mask", json={"text": NOTE}).json()
    assert "surrogate_map" not in m and m["map_id"].startswith("map-") and m["validation_status"] == "not_validated"
    from src.storage.db import DeidMap, session
    with session() as s:
        assert "Ramesh" not in s.get(DeidMap, m["map_id"]).map_enc
    coder = auth_client(("coder",))
    assert coder.post("/v1/deid/restore", json={"deidentified_text": m["deidentified_text"], "map_id": m["map_id"]}).status_code == 403
    other = auth_client(("doctor",), username="doc-b", tenant="tenant_b")
    assert other.post("/v1/deid/restore", json={"deidentified_text": m["deidentified_text"], "map_id": m["map_id"]}).status_code == 404
    restored = clin.post("/v1/deid/restore", json={"deidentified_text": m["deidentified_text"], "map_id": m["map_id"]}).json()
    assert "Ramesh Kumar" in restored["restored_text"]


def test_deid_coverage_is_honest():
    from src.nlp.deid import SAFE_HARBOR_COVERAGE
    assert len(SAFE_HARBOR_COVERAGE) == 18
    assert SAFE_HARBOR_COVERAGE["16_biometric_identifiers"].startswith("NOT")
    assert SAFE_HARBOR_COVERAGE["17_full_face_photographs"].startswith("NOT")


# ------------------------------------------------------------------ D6
def test_feedback_reason_codes_identity_and_deidentified_export(clin):
    did = clin.post("/v1/documents", json={"text": unique_text(DOC)}).json()["document_id"]
    base = {"document_id": did, "item_type": "diagnosis_code", "original_value": "I10", "corrected_value": "I11.9",
            "source_text_span": "Patient: Ramesh Kumar has hypertensive heart disease", "reviewer_id": "FAKE"}
    assert clin.post("/v1/feedback", json={**base, "reason_code": "BECAUSE_I_SAID"}).status_code == 422
    assert clin.post("/v1/feedback", json={**base, "reason_code": "MORE_SPECIFIC_CODE"}).status_code == 200
    admin = auth_client(("admin",), username="fb-admin")
    export = admin.get("/v1/feedback/export").json()
    assert export["deidentified"] and export["dataset"]
    blob = json.dumps(export)
    assert "Ramesh Kumar" not in blob and "FAKE" not in blob and "hypertensive heart disease" in blob
    dash = admin.get("/v1/feedback/dashboard").json()
    assert {"routing_by_week", "hold_rate_spike", "routing_drift", "overrides_by_reason"} <= set(dash)


def test_feedback_for_other_tenant_document_rejected(clin):
    did = clin.post("/v1/documents", json={"text": unique_text(DOC)}).json()["document_id"]
    other = auth_client(("coder",), username="coder-b", tenant="tenant_b")
    r = other.post("/v1/feedback", json={"document_id": did, "item_type": "diagnosis_code", "original_value": "a",
                                          "corrected_value": "b", "reason_code": "OTHER"})
    assert r.status_code == 404


def test_psi():
    from src.feedback.store import _psi
    assert _psi({"a": 50, "b": 50}, {"a": 50, "b": 50}) == 0
    assert _psi({"a": 90, "b": 10}, {"a": 10, "b": 90}) > 0.25


# ------------------------------------------------------------------ D4 / D5
def test_metrics_and_logs_contain_no_phi(clin, capsys):
    did = clin.post("/v1/documents", json={"text": unique_text("Patient: Zebulon Quartermaine\n" + DOC)}).json()["document_id"]
    clin.get(f"/v1/documents/{did}/result")
    out = capsys.readouterr().out
    m = TestClient(app).get("/metrics").text
    assert "http_requests_total" in m and "documents_processed_total" in m
    assert "/v1/documents/{doc_id}/result" in m
    for blob in (m, out):
        assert "Zebulon" not in blob and did not in blob


def test_settings_paths_follow_base_dir(tmp_path):
    s = Settings(BASE_DIR=tmp_path, RUNTIME_DIR=None, AUDIT_LOG_DIR=None, DATABASE_URL=None)
    assert s.DATA_DIR == tmp_path / "data" and s.BUILD_DIR == tmp_path / "data" / "build"
    assert s.DATABASE_URL.startswith("sqlite:///") and str(tmp_path.as_posix()) in s.DATABASE_URL


def test_deid_name_pattern_does_not_swallow_clinical_words():
    # Regression: a global (?i) flag made the capitalised-name pattern match "has hypertensive".
    from src.nlp.deid import PHIDeidentifier
    out = PHIDeidentifier().mask_phi("Patient: Ramesh Kumar has hypertensive heart disease").deidentified_text
    assert "Ramesh" not in out and "Kumar" not in out
    assert "has hypertensive heart disease" in out
