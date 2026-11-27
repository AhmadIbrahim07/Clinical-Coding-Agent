"""
Phase G7: database-backed audit chain (client decision: PostgreSQL). The file chain is safe on one
host; with several API / worker hosts sharing PostgreSQL, the chain must live in the database.

- AUDIT_BACKEND=database stores the same records (same hashing, same genesis-with-nonce, same
  verification) in the audit_events table. Default stays "file".
- Concurrent writers: the sequence number is the primary key, so two writers that read the same
  head cannot both append; the loser re-reads and retries. No lock file, works across hosts.
- Tampering with any stored field, deleting a row or reordering is detected by verification.
"""
import threading

import pytest
from sqlalchemy import delete, update

from src.audit import logger as audit_mod
from src.audit.db_logger import DatabaseAuditLogger
from src.storage.db import AuditEvent, session


@pytest.fixture
def chain():
    with session() as s:
        s.execute(delete(AuditEvent))
        s.commit()
    return DatabaseAuditLogger()


def test_genesis_append_and_verify(chain):
    rec = chain.log_event("TEST_EVENT", "doc-1", {"k": "v"}, user_id="tester")
    assert rec["sequence"] == 1 and rec["previous_hash"] == chain.read_records()[0]["entry_hash"]
    v = chain.verify_integrity_detailed()
    assert v == {"valid": True, "records": 2, "first_bad_sequence": None, "reason": None}
    assert chain.read_records()[0]["event_type"] == "GENESIS" and len(chain.read_records(limit=1)) == 1


def test_concurrent_writers_keep_a_valid_chain(chain):
    def work(n):
        for i in range(25):
            chain.log_event("CONCURRENT", None, {"worker": n, "i": i})
    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    v = chain.verify_integrity_detailed()
    assert v["valid"] and v["records"] == 201


@pytest.mark.parametrize("tamper", ["payload", "user", "delete", "hash"])
def test_tampering_is_detected(chain, tamper):
    for i in range(5):
        chain.log_event("E", None, {"i": i}, user_id="u")
    with session() as s:
        if tamper == "payload":
            s.execute(update(AuditEvent).where(AuditEvent.sequence == 3).values(payload_json='{"i":99}'))
        elif tamper == "user":
            s.execute(update(AuditEvent).where(AuditEvent.sequence == 3).values(user_id="someone-else"))
        elif tamper == "delete":
            s.execute(delete(AuditEvent).where(AuditEvent.sequence == 3))
        else:
            s.execute(update(AuditEvent).where(AuditEvent.sequence == 3).values(entry_hash="0" * 64))
        s.commit()
    v = chain.verify_integrity_detailed()
    assert not v["valid"] and v["first_bad_sequence"] == 3


def test_backend_is_selected_by_setting(monkeypatch):
    from src.config import settings
    monkeypatch.setattr(settings, "AUDIT_BACKEND", "database")
    monkeypatch.setattr(audit_mod, "_audit_instance", None)
    assert isinstance(audit_mod.get_audit_logger(), DatabaseAuditLogger)
    monkeypatch.setattr(audit_mod, "_audit_instance", None)
    monkeypatch.setattr(settings, "AUDIT_BACKEND", "file")
    assert isinstance(audit_mod.get_audit_logger(), audit_mod.AuditLogger)


def test_api_audit_view_works_on_the_database_chain(chain, monkeypatch):
    from src.api import routes
    from tests.helpers import auth_client
    monkeypatch.setattr(routes, "audit_logger", chain)
    auth_client().post("/v1/documents", json={"text": "Diagnosis: Asthma\nRef g7-db"})
    body = auth_client(roles=("auditor",)).get("/v1/audit/logs?limit=20").json()
    assert body["chain_integrity_verified"] is True
    assert any(e["event_type"] == "DOCUMENT_RECEIVED" for e in body["recent_entries"])
