"""
Phase F4: random audit sampling (FSD M8): a share of accepted "ready for quick approval" documents
(tenant setting audit_sample_rate, default 5%) is queued for a second, independent review to
detect automation bias. The second reviewer must be a different person; disagreement is counted.
"""
import uuid

import pytest

from tests.helpers import auth_client

from src.terminology.loader import get_icd_catalog

# The stub catalog flags every document (icd_stub_catalog_in_use), so nothing reaches quick approval.
store_only = pytest.mark.skipif(get_icd_catalog().current.edition == "STUB",
                                reason="needs the ICD-10-CM store (python -m src.terminology.ingest icd)")

QUICK = "Diagnosis: Essential hypertension\nAllergies: NKDA\nRx:\nTab Amlodipine 5 mg OD x 30 days\nRef {}"


@pytest.fixture
def tenant():
    t = f"t_f4_{uuid.uuid4().hex[:6]}"
    return t


def _set_rate(tenant, rate):
    admin = auth_client(roles=("admin",), tenant=tenant)
    cfg = admin.get("/v1/admin/config").json()["tenant"]
    cfg["audit_sample_rate"] = rate
    r = admin.put("/v1/admin/config", json=cfg)
    assert r.status_code == 200, r.text


def _accepted_quick_doc(c):
    r = c.post("/v1/documents", json={"text": QUICK.format(uuid.uuid4().hex), "date_of_service": "2026-11-01"})
    body = r.json()
    assert body["overall_status"] == "ready_for_quick_approval", body["result"]["routing_reasons"]
    assert c.post(f"/v1/documents/{body['document_id']}/review", json={"action": "accept"}).status_code == 200
    return body["document_id"]


def test_default_rate_is_five_percent():
    from src.storage.tenants import TenantSettings
    assert TenantSettings().audit_sample_rate == 0.05
    with pytest.raises(ValueError):
        TenantSettings(audit_sample_rate=1.5)


@store_only
def test_sampled_document_gets_independent_second_review(tenant):
    _set_rate(tenant, 1.0)
    first = auth_client(roles=("coder",), username=f"first-{tenant}", tenant=tenant)
    did = _accepted_quick_doc(first)
    auditor = auth_client(roles=("auditor",), tenant=tenant)
    pending = auditor.get("/v1/audit-samples?status=pending").json()["samples"]
    assert [s["document_id"] for s in pending] == [did]
    assert pending[0]["original_reviewer"] == f"first-{tenant}"

    # the original reviewer cannot audit their own decision
    r = first.post(f"/v1/audit-samples/{did}/complete", json={"agrees": True})
    assert r.status_code == 409

    second = auth_client(roles=("pharmacist",), username=f"second-{tenant}", tenant=tenant)
    r = second.post(f"/v1/audit-samples/{did}/complete", json={"agrees": False, "comments": "dose not verified"})
    assert r.status_code == 200, r.text
    assert second.post(f"/v1/audit-samples/{did}/complete", json={"agrees": True}).status_code == 409  # once only

    stats = auditor.get("/v1/audit-samples/stats").json()
    assert stats == {"tenant_id": tenant, "sample_rate": 1.0, "sampled": 1, "completed": 1, "pending": 0,
                     "disagreements": 1, "disagreement_rate": 1.0}


@store_only
def test_rate_zero_never_samples(tenant):
    _set_rate(tenant, 0.0)
    _accepted_quick_doc(auth_client(roles=("coder",), tenant=tenant))
    assert auth_client(roles=("auditor",), tenant=tenant).get("/v1/audit-samples").json()["samples"] == []


def test_mandatory_review_and_rejections_are_not_sampled(tenant):
    _set_rate(tenant, 1.0)
    c = auth_client(roles=("coder",), tenant=tenant)
    r = c.post("/v1/documents", json={"text": f"Diagnosis: Essential hypertension\nRef {uuid.uuid4().hex}"})
    did = r.json()["document_id"]
    assert r.json()["overall_status"] != "ready_for_quick_approval"
    c.post(f"/v1/documents/{did}/review", json={"action": "accept"})
    r2 = c.post("/v1/documents", json={"text": QUICK.format(uuid.uuid4().hex), "date_of_service": "2026-11-01"})
    c.post(f"/v1/documents/{r2.json()['document_id']}/review", json={"action": "reject"})
    assert auth_client(roles=("auditor",), tenant=tenant).get("/v1/audit-samples").json()["samples"] == []


@store_only
def test_samples_are_tenant_scoped_and_audited(tenant):
    _set_rate(tenant, 1.0)
    did = _accepted_quick_doc(auth_client(roles=("coder",), tenant=tenant))
    other = auth_client(roles=("auditor",), tenant=f"{tenant}_other")
    assert other.get("/v1/audit-samples").json()["samples"] == []
    other_reviewer = auth_client(roles=("pharmacist",), tenant=f"{tenant}_other")
    assert other_reviewer.post(f"/v1/audit-samples/{did}/complete", json={"agrees": True}).status_code == 404
    log = auth_client(roles=("auditor",), tenant=tenant).get("/v1/audit/logs?limit=300").json()["recent_entries"]
    assert any(e["event_type"] == "AUDIT_SAMPLE_SELECTED" and e["document_id"] == did for e in log)


def test_doctor_cannot_list_samples(tenant):
    assert auth_client(roles=("doctor",), tenant=tenant).get("/v1/audit-samples").status_code == 403
