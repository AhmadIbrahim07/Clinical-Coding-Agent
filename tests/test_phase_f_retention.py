"""
Phase F9: data retention is enforced (FSD §7 "retention per law"). The settings existed but
nothing applied them.

- RETENTION_RAW_DOCUMENT_DAYS: original files (and OCR crops) older than the limit are deleted
  from the write-once store, unless a newer document still uses the same bytes.
- RETENTION_RESULT_DAYS: results and OCR text are removed; the document keeps its id, checksum,
  routing status and review history (reviews hold no PHI). The API answers 410 Gone.
- 0 = keep forever. --dry-run reports without changing anything. Every purge is audited.
- The audit trail itself is never edited. Production refuses an audit retention under six years
  (HIPAA 45 CFR 164.316(b)(2)(i)); 0 (keep) is allowed.
"""
import uuid
from datetime import timedelta

import pytest

from tests.helpers import PRODUCTION_BASE as PB
from sqlalchemy import update

from src.config import Settings, settings
from src.storage.db import Document, session, utcnow
from src.storage.raw_store import RawStore
from src.storage.retention import purge
from tests.helpers import auth_client


def _doc(c, text=None):
    r = c.post("/v1/documents", json={"text": text or f"Diagnosis: Essential hypertension\nRef {uuid.uuid4().hex}"})
    assert r.status_code == 200, r.text
    return r.json()


def _age(doc_id, days):
    with session() as s:
        s.execute(update(Document).where(Document.id == doc_id).values(received_at=utcnow() - timedelta(days=days)))
        s.commit()


@pytest.fixture
def limits(monkeypatch):
    def _set(raw=0, result=0):
        monkeypatch.setattr(settings, "RETENTION_RAW_DOCUMENT_DAYS", raw)
        monkeypatch.setattr(settings, "RETENTION_RESULT_DAYS", result)
    return _set


def test_old_documents_are_purged_new_ones_kept(limits):
    limits(raw=30, result=30)
    c = auth_client(tenant="t_f9_a")
    old, new = _doc(c), _doc(c)
    _age(old["document_id"], 40)
    report = purge(dry_run=False)
    assert old["document_id"] in report["results_purged"] and new["document_id"] not in report["results_purged"]
    assert not RawStore().exists(old["sha256"]) and RawStore().exists(new["sha256"])
    assert c.get(f"/v1/documents/{old['document_id']}/result").status_code == 410
    assert c.get(f"/v1/documents/{old['document_id']}/status").json()["status"] == "purged"
    assert c.get(f"/v1/documents/{new['document_id']}/result").status_code == 200
    log = auth_client(roles=("auditor",), tenant="t_f9_a").get("/v1/audit/logs?limit=50").json()["recent_entries"]
    assert any(e["event_type"] == "RETENTION_PURGE" for e in log)


def test_shared_bytes_are_kept_while_a_newer_document_uses_them(limits):
    limits(raw=30, result=30)
    text = f"Diagnosis: Asthma\nRef {uuid.uuid4().hex}"
    a = _doc(auth_client(tenant="t_f9_b1"), text)
    b = _doc(auth_client(tenant="t_f9_b2"), text)          # same bytes, other tenant, recent
    _age(a["document_id"], 40)
    purge(dry_run=False)
    assert RawStore().exists(a["sha256"])
    assert auth_client(tenant="t_f9_b2").get(f"/v1/documents/{b['document_id']}/result").status_code == 200


def test_dry_run_changes_nothing(limits):
    limits(raw=30, result=30)
    c = auth_client(tenant="t_f9_c")
    d = _doc(c)
    _age(d["document_id"], 40)
    report = purge(dry_run=True)
    assert d["document_id"] in report["results_purged"] and report["dry_run"] is True
    assert RawStore().exists(d["sha256"]) and c.get(f"/v1/documents/{d['document_id']}/result").status_code == 200


def test_zero_means_keep(limits):
    limits(raw=0, result=0)
    c = auth_client(tenant="t_f9_d")
    d = _doc(c)
    _age(d["document_id"], 4000)
    assert purge(dry_run=False)["results_purged"] == []
    assert RawStore().exists(d["sha256"])


def test_production_audit_retention_floor():
    # G3 precondition: production also needs a named licensed knowledge base
    base = {k: v for k, v in PB.items() if k != "RETENTION_AUDIT_DAYS"}
    with pytest.raises(ValueError):
        Settings(**base, RETENTION_AUDIT_DAYS=365)
    Settings(**base, RETENTION_AUDIT_DAYS=0)
    Settings(**base, RETENTION_AUDIT_DAYS=2190)
