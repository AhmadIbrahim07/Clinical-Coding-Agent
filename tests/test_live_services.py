"""
Live-service checks (opt-in). Skipped unless the service is named in the environment:

  CLINICAL_AGENT_LIVE_CLAMD=127.0.0.1:3310          real ClamAV daemon (clamav/clamav image)
  CLINICAL_AGENT_LIVE_FHIR=http://127.0.0.1:8080/fhir  real HAPI FHIR R4 server (hapiproject/hapi image)
  CLINICAL_AGENT_LIVE_PG_ADMIN_URL=postgresql+psycopg://cds:pw@127.0.0.1:15432/cds  PostgreSQL owner login (H2)

PostgreSQL needs no test of its own: run the whole suite with CLINICAL_AGENT_DATABASE_URL and
CLINICAL_AGENT_AUDIT_BACKEND=database (see README / CI).
"""
import json
import os
import uuid

import httpx
import pytest

from src.config import settings

CLAMD = os.environ.get("CLINICAL_AGENT_LIVE_CLAMD")
FHIR = os.environ.get("CLINICAL_AGENT_LIVE_FHIR")
EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


# ------------------------------------------------------------------ ClamAV
@pytest.fixture
def clamd(monkeypatch):
    host, port = CLAMD.split(":")
    monkeypatch.setattr(settings, "MALWARE_SCANNER", "clamd")
    monkeypatch.setattr(settings, "CLAMD_HOST", host)
    monkeypatch.setattr(settings, "CLAMD_PORT", int(port))


@pytest.mark.skipif(not CLAMD, reason="set CLINICAL_AGENT_LIVE_CLAMD=host:port")
def test_real_clamav_detects_eicar_and_passes_clean_files(clamd):
    from src.security.malware import Infected, scan
    assert scan(b"Diagnosis: Asthma\nRx:\nTab Cetirizine 10 mg OD") == {"scanner": "clamd", "result": "clean"}
    with pytest.raises(Infected) as e:
        scan(EICAR)
    assert "Eicar" in e.value.signature


@pytest.mark.skipif(not CLAMD, reason="set CLINICAL_AGENT_LIVE_CLAMD=host:port")
def test_real_clamav_blocks_infected_upload(clamd):
    from tests.helpers import auth_client
    c = auth_client()
    bad = c.post("/v1/documents/upload", files={"file": ("x.txt", EICAR, "text/plain")})
    assert bad.status_code == 422 and bad.json()["detail"]["status"] == "rejected_malware"
    ok = c.post("/v1/documents/upload", files={"file": ("rx.txt", f"Diagnosis: Asthma {uuid.uuid4().hex}".encode(), "text/plain")})
    assert ok.status_code == 200, ok.text


# ------------------------------------------------------------------ HAPI FHIR
@pytest.fixture
def hapi(monkeypatch):
    from src.integration import fhir_push
    monkeypatch.setattr(settings, "FHIR_PUSH_ENABLED", True)
    monkeypatch.setattr(settings, "FHIR_PUSH_BASE_URL", FHIR)
    monkeypatch.setattr(settings, "FHIR_PUSH_AUTH", "none")
    monkeypatch.setattr(settings, "FHIR_PATIENT_IDENTIFIER_SYSTEM", None)
    monkeypatch.setattr(fhir_push, "_transport", None)
    return httpx.Client(base_url=FHIR, timeout=60, headers={"Accept": "application/fhir+json"})


def _ehr_patient_and_encounter(fhir: httpx.Client):
    """The EHR already holds the patient and encounter; the agent only references them."""
    pid, eid = f"p-{uuid.uuid4().hex[:10]}", f"e-{uuid.uuid4().hex[:10]}"
    hdr = {"Content-Type": "application/fhir+json"}
    assert fhir.put(f"/Patient/{pid}", content=json.dumps({"resourceType": "Patient", "id": pid, "gender": "female"}),
                    headers=hdr).status_code in (200, 201)
    assert fhir.put(f"/Encounter/{eid}", content=json.dumps({
        "resourceType": "Encounter", "id": eid, "status": "finished",
        "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "AMB"},
        "subject": {"reference": f"Patient/{pid}"}}), headers=hdr).status_code in (200, 201)
    return f"Patient/{pid}", f"Encounter/{eid}"


@pytest.mark.skipif(not FHIR, reason="set CLINICAL_AGENT_LIVE_FHIR=<base url>")
def test_approved_document_lands_in_hapi_once(hapi):
    from src.integration import fhir_push
    from tests.helpers import auth_client
    pat, enc = _ehr_patient_and_encounter(hapi)
    c = auth_client()
    body = c.post("/v1/documents", json={
        "text": f"Diagnosis: Essential hypertension\nAllergies: Sulfa\nPulse 80\nRx:\nTab Amlodipine 5 mg OD x 30 days\nRef {uuid.uuid4().hex}",
        "patient_id": pat, "encounter_id": enc, "date_of_service": "2026-11-01"}).json()
    did = body["document_id"]
    assert c.post(f"/v1/documents/{did}/review", json={"action": "accept"}).status_code == 200
    st = c.get(f"/v1/documents/{did}/fhir-push").json()
    assert st["status"] == "sent", st
    assert st["server_locations"] and all(loc.split("/")[0] in (
        "Condition", "MedicationRequest", "AllergyIntolerance", "Observation", "DetectedIssue", "DocumentReference",
        "CarePlan", "Provenance") for loc in st["server_locations"])

    conds = hapi.get("/Condition", params={"subject": pat}).json()
    assert conds.get("total", len(conds.get("entry", []))) >= 1
    cond = conds["entry"][0]["resource"]
    assert cond["verificationStatus"]["coding"][0]["code"] == "confirmed"
    assert cond["encounter"]["reference"] == enc and cond["code"]["coding"][0]["code"].startswith("I10")
    meds = hapi.get("/MedicationRequest", params={"subject": pat}).json()["entry"]
    assert meds[0]["resource"]["status"] == "draft" and meds[0]["resource"]["intent"] == "proposal"

    # the same transaction again (e.g. after a lost response): conditional creates, no duplicates
    def counts():
        param = {"AllergyIntolerance": "patient"}                     # search parameter differs per type
        return {rt: hapi.get(f"/{rt}", params={param.get(rt, "subject"): pat, "_summary": "count"}).json()["total"]
                for rt in ("Condition", "MedicationRequest", "Observation", "AllergyIntolerance", "DocumentReference")}
    before = counts()
    assert all(before.values()), before
    assert fhir_push.service().retry(did) == "sent"
    after = counts()
    assert after == before, (before, after)


@pytest.mark.skipif(not FHIR, reason="set CLINICAL_AGENT_LIVE_FHIR=<base url>")
def test_unknown_patient_is_refused_by_the_server_not_invented(hapi):
    from tests.helpers import auth_client
    c = auth_client()
    body = c.post("/v1/documents", json={
        "text": f"Diagnosis: Asthma\nRx:\nTab Cetirizine 10 mg OD\nRef {uuid.uuid4().hex}",
        "patient_id": f"Patient/does-not-exist-{uuid.uuid4().hex[:6]}"}).json()
    did = body["document_id"]
    c.post(f"/v1/documents/{did}/review", json={"action": "accept"})
    st = c.get(f"/v1/documents/{did}/fhir-push").json()
    assert st["status"] == "failed" and st["last_http_status"] in (400, 404, 409, 412, 422)   # never auto-created


# ------------------------------------------------------------------ PostgreSQL least privilege (H2)
PG_ADMIN = os.environ.get("CLINICAL_AGENT_LIVE_PG_ADMIN_URL")   # e.g. postgresql+psycopg://cds:pw@127.0.0.1:15432/cds


@pytest.fixture
def scratch_pg():
    """A throw-away database and role on the live server; dropped afterwards."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    name, role, pw = f"cds_h2_{uuid.uuid4().hex[:8]}", f"cds_app_{uuid.uuid4().hex[:6]}", uuid.uuid4().hex
    root = create_engine(PG_ADMIN, isolation_level="AUTOCOMMIT")
    with root.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    admin_url = make_url(PG_ADMIN).set(database=name)
    app_url = admin_url.set(username=role, password=pw)
    yield admin_url.render_as_string(hide_password=False), app_url.render_as_string(hide_password=False), role, pw
    from src.storage import db
    db.reset_engine()
    with root.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        c.execute(text(f"DROP ROLE IF EXISTS {role}"))
    root.dispose()


@pytest.mark.skipif(not PG_ADMIN, reason="set CLINICAL_AGENT_LIVE_PG_ADMIN_URL=<owner/admin url>")
def test_app_role_cannot_rewrite_the_audit_chain(scratch_pg, monkeypatch):
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import DBAPIError
    from src.audit.db_logger import DatabaseAuditLogger
    from src.storage import db, pg_admin
    admin_url, app_url, role, pw = scratch_pg
    pg_admin.init(admin_url, role, pw)
    pg_admin.init(admin_url, role, None)                                   # idempotent (upgrade re-run)

    monkeypatch.setattr(settings, "DATABASE_URL", app_url)
    db.reset_engine()
    lg = DatabaseAuditLogger()                                             # the app role writes the chain
    for i in range(3):
        lg.log_event("LIVE", None, {"i": i})
    assert lg.verify_integrity()
    assert pg_admin.app_privilege_problems(db.get_engine()) == []

    app = create_engine(app_url)
    for stmt in ("UPDATE audit_events SET event_type = 'X' WHERE sequence = 1",
                 "DELETE FROM audit_events WHERE sequence = 1", "TRUNCATE audit_events",
                 "CREATE TABLE sneaky (x int)", "DROP TRIGGER audit_events_no_change ON audit_events"):
        with app.connect() as c, pytest.raises(DBAPIError):
            c.execute(text(stmt))
    with app.begin() as c:                                                 # ordinary tables stay writable
        c.execute(text("UPDATE documents SET status = status"))
    app.dispose()

    admin = create_engine(admin_url)                                       # the trigger binds the owner too
    with admin.connect() as c, pytest.raises(DBAPIError, match="append-only"):
        c.execute(text("DELETE FROM audit_events WHERE sequence = 1"))
    assert pg_admin.app_privilege_problems(admin)                          # owner/superuser is flagged
    admin.dispose()

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")             # startup refuses the owner login
    monkeypatch.setattr(settings, "DATABASE_URL", admin_url)
    db.reset_engine()
    with pytest.raises(RuntimeError, match="audit_events"):
        db.get_engine()
    monkeypatch.setattr(settings, "DATABASE_URL", app_url)
    db.get_engine()                                                        # and accepts the app role
