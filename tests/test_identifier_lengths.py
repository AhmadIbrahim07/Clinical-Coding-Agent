"""RB-58: patient_id / encounter_id (and patient_ref) are String(128). A longer value is a clear 422 at the API on
every backend; PostgreSQL would otherwise reject the INSERT (HTTP 500) and SQLite would silently store it. CI runs
this file on SQLite and on PostgreSQL. Identifiers here are synthetic."""
import json
import uuid

import pytest

from src.api.routes import documents

MAX = 128


def _id(n: int) -> str:
    head = f"rb58-{uuid.uuid4().hex}-"
    return head + "x" * (n - len(head))


def _client(**kw):
    from tests.helpers import auth_client
    return auth_client(**kw)


def _note() -> str:
    return f"Essential hypertension\nRef: {uuid.uuid4().hex[:8]}\n"


def _hl7(patient: str = "P1", visit: str = "V1") -> str:
    pv1 = "PV1|1|O" + "|" * 17 + visit
    return ("MSH|^~\\&|LAB|H|CDS|H|20261201||ORU^R01|m1|P|2.5\r"
            f"PID|1||{patient}||Synthetic^Test||19600101|M\r{pv1}\r"
            f"OBX|1|TX|N||Essential hypertension {uuid.uuid4().hex[:8]}\r")


def _fhir(patient: str = "Patient/p1", encounter: str = "Encounter/e1") -> str:
    import base64
    body = base64.b64encode(_note().encode()).decode()
    return json.dumps({"resourceType": "DocumentReference", "status": "current", "subject": {"reference": patient},
                       "context": {"encounter": [{"reference": encounter}]},
                       "content": [{"attachment": {"contentType": "text/plain", "data": body}}]})


@pytest.mark.parametrize("field", ["patient_id", "encounter_id"])
def test_submit_over_128_is_422(field):
    r = _client().post("/v1/documents", json={"text": _note(), field: _id(MAX + 1)})
    assert r.status_code == 422, r.text
    err = r.json()["detail"][0]
    assert err["loc"][-1] == field and str(MAX) in err["msg"]


@pytest.mark.parametrize("field", ["patient_id", "encounter_id"])
def test_upload_over_128_is_422(field):
    r = _client().post("/v1/documents/upload", params={field: _id(MAX + 1)},
                       files={"file": ("n.txt", _note().encode(), "text/plain")})
    assert r.status_code == 422, r.text
    err = r.json()["detail"][0]
    assert err["loc"][-1] == field and str(MAX) in err["msg"]


def test_exactly_128_is_stored_by_both_endpoints():
    c, pid, eid = _client(), _id(MAX), _id(MAX)
    a = c.post("/v1/documents", json={"text": _note(), "patient_id": pid, "encounter_id": eid})
    b = c.post("/v1/documents/upload", params={"patient_id": pid, "encounter_id": eid},
               files={"file": ("n.txt", _note().encode(), "text/plain")})
    for r in (a, b):
        assert r.status_code in (200, 202), r.text
        d = documents.get(r.json()["document_id"], "default_tenant")
        assert (d.patient_ref, d.encounter_ref) == (pid, eid)


def test_break_glass_and_restriction_patient_ref_over_128_is_422():
    r = _client().post("/v1/break-glass", json={"patient_ref": _id(MAX + 1), "reason_code": "emergency_treatment",
                                               "justification": "synthetic test"})
    assert r.status_code == 422 and any(e["loc"][-1] == "patient_ref" for e in r.json()["detail"]), r.text
    r = _client(roles=("admin",)).post("/v1/admin/restrictions", json={"patient_ref": _id(MAX + 1)})
    assert r.status_code == 422 and any(e["loc"][-1] == "patient_ref" for e in r.json()["detail"]), r.text


@pytest.mark.parametrize("make,field", [
    (lambda v: _hl7(patient=v), "patient_id"), (lambda v: _hl7(visit=v), "encounter_id"),
    (lambda v: _fhir(patient=v), "patient_id"), (lambda v: _fhir(encounter=v), "encounter_id")],
    ids=["hl7-pid", "hl7-visit", "fhir-subject", "fhir-encounter"])
@pytest.mark.parametrize("endpoint", ["json", "upload"])
def test_identifier_inside_a_message_over_128_is_422_and_nothing_is_stored(make, field, endpoint):
    c = _client()

    def send(message, **ids):
        if endpoint == "json":
            return c.post("/v1/documents", json={"text": message, **ids})
        return c.post("/v1/documents/upload", params=ids, files={"file": ("m", message.encode(), "text/plain")})

    long = _id(MAX + 1)
    message = make(long)
    r = send(message)
    assert r.status_code == 422, r.text
    d = r.json()["detail"]
    assert d["status"] == "identifier_too_long" and d["field"] == field and d["limit"] == MAX
    assert long not in r.text                                    # the identifier is not echoed
    # nothing was stored, so the same message is accepted once the caller supplies its own identifier
    r = send(message, **{field: "short-id"})
    assert r.status_code in (200, 202) and r.json()["duplicate"] is False, r.text
    r = send(make(_id(MAX)))
    assert r.status_code in (200, 202), r.text


def test_message_reaching_the_job_without_the_api_is_refused_not_truncated():
    """Batch ingestion does not go through the API check."""
    data = _hl7(patient=_id(MAX + 1)).encode()
    doc, _ = documents.ingest(data, tenant_id="default_tenant", content_type="hl7v2", submitted_by="batch")
    assert documents.process_now(doc.id) is None
    d = documents.get(doc.id, "default_tenant")
    assert d.status == "identifier_too_long" and d.patient_ref is None
