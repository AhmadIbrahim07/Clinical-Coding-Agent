"""
Version-aware duplicates and re-analysis (user request 2026-11-26).

Problem: re-submitting identical bytes returned a result produced by an older pipeline.
- Every result carries a fingerprint of what produced it: pipeline version, rules version,
  knowledge-base label and revision (approved pharmacist rules), RxNorm release, and a hash of the
  extraction / coding / safety code and rule files (a code fix changes it even if nobody bumps a
  version number).
- A duplicate whose stored fingerprint matches is returned as before (no reprocessing).
- A duplicate with a different fingerprint is reprocessed; the old result is kept in history.
- A document with a human review is never reprocessed automatically: the reviewed result is what a
  person signed off (and may have been pushed to the EHR). The response says it is stale instead.
- Re-analyze (UI button / POST /v1/documents/{id}/reanalyze) is for development and test
  environments: refused in production, refused for reviewed documents, audited, history kept.
"""
import pytest

from src.config import settings
from src.pipeline import versioning
from tests.helpers import auth_client, unique_text

DOC = "Allergies: NKDA\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5mg OD x 30 days"


@pytest.fixture
def clin():
    return auth_client()


def _submit(c, text):
    r = c.post("/v1/documents", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


def _bump_rules(monkeypatch):
    monkeypatch.setattr(settings, "RULES_VERSION", settings.RULES_VERSION + "-next")


def test_fingerprint_covers_versions_kb_and_code():
    v = versioning.current_versions()
    assert {"pipeline", "rules", "knowledge_base", "kb_revision", "build", "rxnorm"} <= set(v)
    assert len(v["build"]) == 16 and versioning.fingerprint(v) == versioning.fingerprint(dict(v))
    for key in ("pipeline", "rules", "knowledge_base", "kb_revision", "build", "rxnorm"):
        assert versioning.fingerprint({**v, key: "changed"}) != versioning.fingerprint(v), key


def test_result_records_its_fingerprint(clin):
    r = _submit(clin, unique_text(DOC))["result"]
    assert r["versions"]["fingerprint"] == versioning.fingerprint(versioning.current_versions())
    assert r["versions"]["build"] and "kb_revision" in r["versions"]


def test_same_version_duplicate_is_not_reprocessed(clin):
    text = unique_text(DOC)
    a = _submit(clin, text)
    b = _submit(clin, text)
    assert b["duplicate"] is True and b["reprocessed"] is False and b["stale"] is False
    assert a["result"]["created_at"] == b["result"]["created_at"]
    assert clin.get(f"/v1/documents/{a['document_id']}/history").json()["history"] == []


def test_new_version_duplicate_is_reprocessed_and_history_kept(clin, monkeypatch):
    text = unique_text(DOC)
    a = _submit(clin, text)
    old_fp = a["result"]["versions"]["fingerprint"]
    _bump_rules(monkeypatch)
    b = _submit(clin, text)
    assert b["document_id"] == a["document_id"] and b["duplicate"] is True and b["reprocessed"] is True
    assert b["result"]["versions"]["rules"].endswith("-next") and b["result"]["versions"]["fingerprint"] != old_fp
    hist = clin.get(f"/v1/documents/{a['document_id']}/history").json()["history"]
    assert len(hist) == 1 and hist[0]["fingerprint"] == old_fp and hist[0]["reason"] == "version_changed"
    assert hist[0]["result"]["created_at"] == a["result"]["created_at"]
    log = auth_client(roles=("auditor",)).get("/v1/audit/logs?limit=30").json()["recent_entries"]
    ev = [e for e in log if e["event_type"] == "DOCUMENT_REPROCESSED" and e["document_id"] == a["document_id"]]
    assert ev and ev[-1]["payload"]["reason"] == "version_changed"


def test_reviewed_document_is_not_reprocessed_but_marked_stale(clin, monkeypatch):
    text = unique_text(DOC)
    a = _submit(clin, text)
    assert clin.post(f"/v1/documents/{a['document_id']}/review", json={"action": "reject"}).status_code == 200
    _bump_rules(monkeypatch)
    b = _submit(clin, text)
    assert b["reprocessed"] is False and b["stale"] is True and b["reprocess_blocked"] == "reviewed"
    assert b["result"]["created_at"] == a["result"]["created_at"]


def test_reanalyze_in_development(clin):
    a = _submit(clin, unique_text(DOC))
    r = clin.post(f"/v1/documents/{a['document_id']}/reanalyze")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reprocessed"] is True and body["result"]["created_at"] != a["result"]["created_at"]
    hist = clin.get(f"/v1/documents/{a['document_id']}/history").json()["history"]
    assert len(hist) == 1 and hist[0]["reason"] == "reanalyze"


def test_reanalyze_refused_for_reviewed_and_in_production(clin, monkeypatch):
    a = _submit(clin, unique_text(DOC))
    clin.post(f"/v1/documents/{a['document_id']}/review", json={"action": "hold"})
    r = clin.post(f"/v1/documents/{a['document_id']}/reanalyze")
    assert r.status_code == 409 and "review" in r.text
    b = _submit(clin, unique_text(DOC))
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert clin.post(f"/v1/documents/{b['document_id']}/reanalyze").status_code == 403


def test_reanalyze_and_history_respect_tenants(clin):
    a = _submit(clin, unique_text(DOC))
    other = auth_client(("doctor",), username="reanalyze-other", tenant="tenant_reanalyze")
    assert other.post(f"/v1/documents/{a['document_id']}/reanalyze").status_code == 404
    assert other.get(f"/v1/documents/{a['document_id']}/history").status_code == 404


def test_async_mode_queues_the_reprocess(clin, monkeypatch):
    text = unique_text(DOC)
    a = _submit(clin, text)
    _bump_rules(monkeypatch)
    monkeypatch.setattr(settings, "PROCESSING_MODE", "async")
    r = clin.post("/v1/documents", json={"text": text})
    assert r.status_code == 202 and r.json()["reprocessed"] is True and r.json()["status"] == "queued"


def test_ui_has_reanalyze():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "frontend"
    assert 'id="reanalyzeBtn"' in (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    assert "/reanalyze" in js and "reprocess_blocked" in js
