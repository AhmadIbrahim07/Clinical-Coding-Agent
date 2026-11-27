"""
Phase F8 (back end): reviewer worklist and reviewer code edits (FSD §11 "queue management",
"inline edit with code search").

- GET /v1/documents lists the caller's tenant: "to_review" (completed, no human decision yet)
  ordered hold > mandatory review > quick approval, oldest first within each.
- A reviewer may replace a suggested code, but only with a code that exists in the ICD edition
  for that document's date of service (closed vocabulary); unknown codes / diagnosis ids are 422.
  The chosen code becomes the first code, marked confirmed, and is what the exports show.
"""
import csv
import io
import uuid

import pytest

from tests.helpers import auth_client

from src.terminology.loader import get_icd_catalog

# The stub catalog flags every document (icd_stub_catalog_in_use), so nothing reaches quick approval.
store_only = pytest.mark.skipif(get_icd_catalog().current.edition == "STUB",
                                reason="needs the ICD-10-CM store (python -m src.terminology.ingest icd)")

HOLD = "Diagnosis: Essential hypertension\nRx:\nTab Amlodipine\nRef {}"                        # no dose -> hold
REVIEW = "Diagnosis: Essential hypertension\nRx:\nTab Amlodipine 5 mg OD\nRef {}"
QUICK = "Diagnosis: Essential hypertension\nAllergies: NKDA\nRx:\nTab Amlodipine 5 mg OD x 30 days\nRef {}"


@pytest.fixture
def client():
    return auth_client(roles=("coder", "pharmacist"), tenant=f"t_f8_{uuid.uuid4().hex[:6]}")


def _post(c, tpl, **kw):
    r = c.post("/v1/documents", json={"text": tpl.format(uuid.uuid4().hex), **kw})
    assert r.status_code == 200, r.text
    return r.json()


@store_only
def test_worklist_orders_by_priority_and_hides_reviewed(client):
    q = _post(client, QUICK, date_of_service="2026-11-01")
    m = _post(client, REVIEW)
    h = _post(client, HOLD)
    done = _post(client, REVIEW)
    client.post(f"/v1/documents/{done['document_id']}/review", json={"action": "reject"})
    items = client.get("/v1/documents?queue=to_review").json()["items"]
    assert [i["document_id"] for i in items] == [h["document_id"], m["document_id"], q["document_id"]]
    assert items[0]["overall_status"] == "hold_verify_prescriber" and items[0]["has_review"] is False
    assert {"received_at", "medications_count", "severe_alerts_count"} <= set(items[0])
    reviewed = client.get("/v1/documents?queue=reviewed").json()["items"]
    assert [i["document_id"] for i in reviewed] == [done["document_id"]] and reviewed[0]["review_action"] == "reject"


def test_worklist_is_tenant_scoped(client):
    d = _post(client, REVIEW)
    other = auth_client(roles=("coder",), tenant="t_f8_other")
    assert d["document_id"] not in {i["document_id"] for i in other.get("/v1/documents?queue=all").json()["items"]}


def _diag(body):
    return next(d for d in body["result"]["diagnoses"] if d["codes"])


def test_reviewer_code_edit_is_validated_and_applied(client):
    body = _post(client, REVIEW)
    did, diag = body["document_id"], _diag(body)
    bad = client.post(f"/v1/documents/{did}/review", json={"action": "accept", "modified_codes": [
        {"diagnosis_id": diag["id"], "code": "Z99.ZZZ"}]})
    assert bad.status_code == 422 and bad.json()["detail"]["error"] == "unknown_code"
    bad = client.post(f"/v1/documents/{did}/review", json={"action": "accept", "modified_codes": [
        {"diagnosis_id": "nope", "code": "I10"}]})
    assert bad.status_code == 422 and bad.json()["detail"]["error"] == "unknown_diagnosis_id"

    ok = client.post(f"/v1/documents/{did}/review", json={"action": "accept", "modified_codes": [
        {"diagnosis_id": diag["id"], "code": "I11.9"}]})
    assert ok.status_code == 200, ok.text
    res = client.get(f"/v1/documents/{did}/result").json()
    d = next(x for x in res["diagnoses"] if x["id"] == diag["id"])
    assert d["codes"][0]["code"] == "I11.9" and d["codes"][0]["status"] == "confirmed"
    assert "reviewer_selected" in d["codes"][0]["rule_flags"]
    assert d["codes"][1]["code"] == diag["codes"][0]["code"]                   # the AI suggestion is kept as an alternative
    rows = list(csv.DictReader(io.StringIO(client.get(f"/v1/documents/{did}/export.csv").text.lstrip("\ufeff"))))
    assert any(r["code"] == "I11.9" for r in rows)


def test_code_edit_requires_accept_or_edit(client):
    body = _post(client, REVIEW)
    r = client.post(f"/v1/documents/{body['document_id']}/review", json={"action": "reject", "modified_codes": [
        {"diagnosis_id": _diag(body)["id"], "code": "I10"}]})
    assert r.status_code == 422
