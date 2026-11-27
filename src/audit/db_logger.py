"""
Database-backed hash-chained audit trail (G7; AUDIT_BACKEND=database).

Same record format, hashing and verification as the file chain (src/audit/logger.py), stored in
the audit_events table so several API / worker hosts sharing one PostgreSQL database write one
chain. Appends are race-safe without locks: sequence is the primary key, so when two writers read
the same head only one INSERT succeeds; the other re-reads the head and retries.

Operational hardening for PostgreSQL (outside the code): grant the application role INSERT and
SELECT only on audit_events (no UPDATE / DELETE), and periodically export the head entry_hash to
a separate system so even a database administrator cannot rewrite the chain unnoticed.
"""
from __future__ import annotations

import json
import secrets
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError

from src.audit.logger import GENESIS_PREVIOUS_HASH, AuditIntegrityError, AuditLogger, _canonical, _sha256, compute_entry_hash
from src.storage.db import AuditEvent, session

MAX_RETRIES = 200


def _to_record(e: AuditEvent) -> Dict[str, Any]:
    return {"sequence": e.sequence, "timestamp": e.timestamp, "event_type": e.event_type,
            "document_id": e.document_id, "user_id": e.user_id, "previous_hash": e.previous_hash,
            "payload_hash": e.payload_hash, "payload": json.loads(e.payload_json), "entry_hash": e.entry_hash}


class DatabaseAuditLogger:
    _now = staticmethod(AuditLogger._now)

    def __init__(self):
        self._ensure_init()

    def _insert(self, record: Dict[str, Any]) -> None:
        with session() as s:
            s.add(AuditEvent(sequence=record["sequence"], timestamp=record["timestamp"],
                             event_type=record["event_type"], document_id=record["document_id"],
                             user_id=record["user_id"], previous_hash=record["previous_hash"],
                             payload_hash=record["payload_hash"], payload_json=_canonical(record["payload"]),
                             entry_hash=record["entry_hash"]))
            s.commit()

    def _ensure_init(self) -> None:
        with session() as s:
            if s.scalar(select(func.count()).select_from(AuditEvent)):
                return
        payload = {"nonce": secrets.token_hex(16), "chain": "clinical-agent-audit-v2", "backend": "database"}
        genesis = {"sequence": 0, "timestamp": self._now(), "event_type": "GENESIS", "document_id": None,
                   "user_id": "SYSTEM", "previous_hash": GENESIS_PREVIOUS_HASH,
                   "payload_hash": _sha256(_canonical(payload)), "payload": payload}
        genesis["entry_hash"] = compute_entry_hash(genesis)
        try:
            self._insert(genesis)
        except IntegrityError:
            pass                                          # another process created it first

    def log_event(self, event_type: str, document_id: Optional[str], payload: Dict[str, Any],
                  user_id: Optional[str] = "SYSTEM") -> Dict[str, Any]:
        payload_norm = json.loads(_canonical(payload))
        for attempt in range(MAX_RETRIES):
            with session() as s:
                head = s.scalar(select(AuditEvent).order_by(AuditEvent.sequence.desc()).limit(1))
            if head is None:
                raise AuditIntegrityError("Audit chain is empty (genesis record missing).")
            record = {"sequence": head.sequence + 1, "timestamp": self._now(), "event_type": event_type,
                      "document_id": document_id, "user_id": user_id, "previous_hash": head.entry_hash,
                      "payload_hash": _sha256(_canonical(payload_norm)), "payload": payload_norm}
            record["entry_hash"] = compute_entry_hash(record)
            try:
                self._insert(record)
                return record
            except (IntegrityError, OperationalError):   # lost the race (or SQLite busy): re-read the head
                time.sleep(min(0.05, 0.001 * (attempt + 1)))
        raise AuditIntegrityError("could not append to the audit chain (contention)")

    def read_records(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        with session() as s:
            if limit:
                rows = list(s.scalars(select(AuditEvent).order_by(AuditEvent.sequence.desc()).limit(limit)))[::-1]
            else:
                rows = list(s.scalars(select(AuditEvent).order_by(AuditEvent.sequence)))
            return [_to_record(e) for e in rows]

    def verify_integrity_detailed(self) -> Dict[str, Any]:
        def bad(seq, reason, n):
            return {"valid": False, "records": n, "first_bad_sequence": seq, "reason": reason}
        prev_hash, expected, count = None, 0, 0
        for rec in self.read_records():
            seq = rec["sequence"]
            if seq != expected:
                return bad(expected, f"sequence gap or reorder (found {seq})", count)
            if rec["payload_hash"] != _sha256(_canonical(rec["payload"])):
                return bad(seq, "payload_hash mismatch", count)
            if rec["entry_hash"] != compute_entry_hash(rec):
                return bad(seq, "entry_hash mismatch", count)
            if seq == 0:
                if rec["event_type"] != "GENESIS" or rec["previous_hash"] != GENESIS_PREVIOUS_HASH:
                    return bad(0, "invalid genesis record", count)
            elif rec["previous_hash"] != prev_hash:
                return bad(seq, "previous_hash link broken", count)
            prev_hash, expected, count = rec["entry_hash"], expected + 1, count + 1
        if count == 0:
            return bad(0, "empty chain", 0)
        return {"valid": True, "records": count, "first_bad_sequence": None, "reason": None}

    def verify_integrity(self) -> bool:
        return self.verify_integrity_detailed()["valid"]
