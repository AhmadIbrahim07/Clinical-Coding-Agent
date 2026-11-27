"""
Phase G5: break-glass access (client decision 2026-11-25: "single patient/document, authorised
roles, mandatory reason, extra audit entry, compliance alert, auto-expiry").

- Admins can restrict a patient (all of their documents) or a single document. A restricted record
  is closed to everyone except the clinician who submitted that document: 403
  {"error": "restricted", "break_glass_available": <role allowed?>}. Worklists show it without
  details; tenant exports skip it.
- Authorised roles (BREAK_GLASS_ROLES, default doctor + pharmacist) may open ONE document or ONE
  patient with a reason code and a justification of at least 20 characters. The grant expires
  after BREAK_GLASS_MINUTES (default 60) or when ended.
- Audit: BREAK_GLASS_GRANTED, plus BREAK_GLASS_ACCESS for every request made under the grant.
- Compliance: each grant is an open monitoring alert until an auditor acknowledges it (auditors can
  read the encrypted justification); optionally also POSTed to COMPLIANCE_WEBHOOK_URL with no PHI.
"""
import json
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import update

from src.config import settings
from src.security import break_glass
from src.storage.db import BreakGlassGrant, session, utcnow
from tests.helpers import auth_client

JUST = "Patient arrived unconscious in ED; need allergy and medication list now."


@pytest.fixture
def world():
    t = f"t_g5_{uuid.uuid4().hex[:6]}"
    sub = auth_client(roles=("doctor", "coder", "pharmacist"), username=f"submitter-{t}", tenant=t)
    p1 = f"Patient/vip-{t}"
    docs = []
    for i, pat in enumerate((p1, p1, f"Patient/other-{t}")):
        r = sub.post("/v1/documents", json={"text": f"Diagnosis: Essential hypertension\nRx:\nTab Amlodipine 5 mg OD\nRef {uuid.uuid4().hex}",
                                            "patient_id": pat})
        docs.append(r.json()["document_id"])
    admin = auth_client(roles=("admin",), username=f"admin-{t}", tenant=t)
    assert admin.post("/v1/admin/restrictions", json={"patient_ref": p1}).status_code == 200
    return {"tenant": t, "submitter": sub, "admin": admin, "patient": p1, "docs": docs,
            "doctor": auth_client(roles=("doctor",), username=f"er-doc-{t}", tenant=t),
            "coder": auth_client(roles=("coder",), username=f"coder-{t}", tenant=t),
            "auditor": auth_client(roles=("auditor",), username=f"auditor-{t}", tenant=t)}


def test_restricted_patient_is_closed(world):
    a, _, other = world["docs"]
    r = world["doctor"].get(f"/v1/documents/{a}/result")
    assert r.status_code == 403 and r.json()["detail"] == {"error": "restricted", "break_glass_available": True}
    assert world["coder"].get(f"/v1/documents/{a}/result").json()["detail"]["break_glass_available"] is False
    assert world["doctor"].get(f"/v1/documents/{other}/result").status_code == 200
    assert world["submitter"].get(f"/v1/documents/{a}/result").status_code == 200     # own submission


def test_grant_needs_role_reason_and_single_scope(world):
    a = world["docs"][0]
    assert world["coder"].post("/v1/break-glass", json={"document_id": a, "reason_code": "emergency_treatment",
                                                        "justification": JUST}).status_code == 403
    assert world["doctor"].post("/v1/break-glass", json={"document_id": a, "reason_code": "emergency_treatment",
                                                         "justification": "urgent"}).status_code == 422
    assert world["doctor"].post("/v1/break-glass", json={"document_id": a, "patient_ref": world["patient"],
                                                         "reason_code": "emergency_treatment",
                                                         "justification": JUST}).status_code == 422


def test_document_grant_opens_only_that_document_and_is_audited(world):
    a, b, _ = world["docs"]
    g = world["doctor"].post("/v1/break-glass", json={"document_id": a, "reason_code": "emergency_treatment",
                                                      "justification": JUST})
    assert g.status_code == 200, g.text
    assert world["doctor"].get(f"/v1/documents/{a}/result").status_code == 200
    assert world["doctor"].get(f"/v1/documents/{b}/result").status_code == 403
    log = world["auditor"].get("/v1/audit/logs?limit=300").json()["recent_entries"]
    kinds = [(e["event_type"], e["document_id"]) for e in log]
    assert ("BREAK_GLASS_GRANTED", a) in kinds and ("BREAK_GLASS_ACCESS", a) in kinds
    granted = next(e for e in log if e["event_type"] == "BREAK_GLASS_GRANTED" and e["document_id"] == a)
    assert JUST not in json.dumps(granted)                                            # justification not in the log


def test_patient_grant_opens_that_patients_documents_only(world):
    a, b, other = world["docs"]
    world["admin"].post(f"/v1/admin/documents/{other}/restrict", json={"restricted": True})
    world["doctor"].post("/v1/break-glass", json={"patient_ref": world["patient"], "reason_code": "patient_safety",
                                                  "justification": JUST})
    assert world["doctor"].get(f"/v1/documents/{a}/result").status_code == 200
    assert world["doctor"].get(f"/v1/documents/{b}/result").status_code == 200
    assert world["doctor"].get(f"/v1/documents/{other}/result").status_code == 403


def test_grants_expire_and_can_be_ended(world):
    a, b, _ = world["docs"]
    g = world["doctor"].post("/v1/break-glass", json={"document_id": a, "reason_code": "emergency_treatment",
                                                      "justification": JUST}).json()
    with session() as s:
        s.execute(update(BreakGlassGrant).where(BreakGlassGrant.id == g["grant_id"])
                  .values(expires_at=utcnow() - timedelta(seconds=1)))
        s.commit()
    assert world["doctor"].get(f"/v1/documents/{a}/result").status_code == 403
    g2 = world["doctor"].post("/v1/break-glass", json={"document_id": b, "reason_code": "emergency_treatment",
                                                       "justification": JUST}).json()
    assert world["doctor"].post(f"/v1/break-glass/{g2['grant_id']}/end").status_code == 200
    assert world["doctor"].get(f"/v1/documents/{b}/result").status_code == 403


def test_compliance_alert_until_acknowledged(world, monkeypatch):
    sent = []
    monkeypatch.setattr(settings, "COMPLIANCE_WEBHOOK_URL", "https://compliance.hospital.example/hook")
    monkeypatch.setattr(break_glass, "_transport", httpx.MockTransport(
        lambda r: (sent.append(json.loads(r.content)), httpx.Response(204))[1]))
    a = world["docs"][0]
    gid = world["doctor"].post("/v1/break-glass", json={"document_id": a, "reason_code": "emergency_treatment",
                                                        "justification": JUST}).json()["grant_id"]
    assert sent and sent[-1]["event"] == "break_glass_granted" and sent[-1]["grant_id"] == gid
    assert world["patient"] not in json.dumps(sent) and JUST not in json.dumps(sent)  # no PHI in the alert
    alerts = world["auditor"].get("/v1/monitoring/alerts").json()["alerts"]
    assert any(x.get("type") == "break_glass" and x.get("grant_id") == gid for x in alerts)
    grants = world["auditor"].get("/v1/break-glass").json()["grants"]
    assert next(x for x in grants if x["grant_id"] == gid)["justification"] == JUST
    assert world["auditor"].post(f"/v1/break-glass/{gid}/acknowledge").status_code == 200
    alerts = world["auditor"].get("/v1/monitoring/alerts").json()["alerts"]
    assert not any(x.get("grant_id") == gid for x in alerts)


def test_worklist_and_exports_hide_restricted_details(world):
    a = world["docs"][0]
    items = {i["document_id"]: i for i in world["doctor"].get("/v1/documents?queue=all").json()["items"]}
    assert items[a]["restricted"] is True and items[a]["patient_ref"] is None and items[a]["diagnoses_count"] is None
    rows = world["coder"].get("/v1/exports/results.csv").text
    assert a not in rows


def test_only_admin_restricts(world):
    assert world["doctor"].post("/v1/admin/restrictions", json={"patient_ref": "Patient/x"}).status_code == 403
    log = world["auditor"].get("/v1/audit/logs?limit=300").json()["recent_entries"]
    assert any(e["event_type"] == "RESTRICTION_ADDED" for e in log)
