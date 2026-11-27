"""
Immutable Hash-Chained Audit Trail Logger
Complies with FSD §7 (Audit & Provenance) and BRD §8.4 (BR-032).

Tamper-evident, append-only JSONL chain:
- entry_hash = SHA-256 over the canonical JSON of EVERY stored field except entry_hash
  itself (sequence, timestamp, event_type, document_id, user_id, previous_hash,
  payload_hash, payload). payload_hash = SHA-256 of the canonical payload JSON.
- verify_integrity() recomputes both hashes and the previous_hash link for every
  record, checks sequence continuity, and reports the first bad sequence.
- Appends are atomic: a process-level lock plus an OS-level file lock, with
  read-last-entry-then-write inside the lock (safe across threads and processes).
- Genesis record carries a random nonce, so chains are not interchangeable.
- Audit is always on; there is no configuration switch to disable it.
- Trailing blank lines are ignored. A corrupt (unparsable) line fails verification;
  appending after a corrupt last line raises AuditIntegrityError (fail closed) rather
  than silently chaining onto bad data.
"""

import hashlib
import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Optional, List
from src.config import settings

GENESIS_PREVIOUS_HASH = "0" * 64


class AuditIntegrityError(RuntimeError):
    pass


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def compute_entry_hash(record: Dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "entry_hash"}
    return _sha256(_canonical(body))


# One in-process lock per chain file (several AuditLogger instances may share a file).
_PATH_LOCKS: Dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _path_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _PATH_LOCKS_GUARD:
        if key not in _PATH_LOCKS:
            _PATH_LOCKS[key] = threading.Lock()
        return _PATH_LOCKS[key]


class _FileLock:
    """Cross-process exclusive lock on a sidecar .lock file (msvcrt on Windows, fcntl elsewhere)."""

    def __init__(self, path: Path, timeout_s: float = 30.0):
        self.path = path
        self.timeout_s = timeout_s
        self._fh = None

    def __enter__(self):
        self._fh = open(self.path, "a+b")
        deadline = time.monotonic() + self.timeout_s
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        self._fh.close()
                        raise TimeoutError(f"Could not lock audit chain {self.path}")
                    time.sleep(0.005)
        else:
            import fcntl
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


class AuditLogger:
    def __init__(self, log_dir: Optional[Path] = None):
        self.log_dir = Path(log_dir or settings.AUDIT_LOG_DIR)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = self.log_dir / "audit_chain.jsonl"
        self.lock_file = self.log_dir / "audit_chain.lock"
        self._lock = _path_lock(self.log_file)
        self._ensure_init()

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def _ensure_init(self):
        with self._lock, _FileLock(self.lock_file):
            payload: Dict[str, Any] = {"nonce": secrets.token_hex(16), "chain": "clinical-agent-audit-v2"}
            if self.log_file.exists() and self.log_file.stat().st_size > 0:
                legacy = self._archive_if_legacy()
                if legacy is None:
                    return
                payload["supersedes_legacy_chain"] = legacy
            genesis = {
                "sequence": 0,
                "timestamp": self._now(),
                "event_type": "GENESIS",
                "document_id": None,
                "user_id": "SYSTEM",
                "previous_hash": GENESIS_PREVIOUS_HASH,
                "payload_hash": _sha256(_canonical(payload)),
                "payload": payload,
            }
            genesis["entry_hash"] = compute_entry_hash(genesis)
            with open(self.log_file, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(genesis, ensure_ascii=False, default=str) + "\n")
                f.flush()
                os.fsync(f.fileno())

    def _archive_if_legacy(self) -> Optional[Dict[str, str]]:
        """
        A v1 chain (genesis without a hashed payload) cannot be verified under v2. It is
        archived unchanged (never deleted) and referenced by hash from the new genesis.
        Returns the archive reference, or None if the file is already a v2 chain.
        """
        with open(self.log_file, "r", encoding="utf-8") as f:
            first = f.readline()
        try:
            genesis = json.loads(first)
        except json.JSONDecodeError:
            return None  # corrupt v2 chain: leave it for verify_integrity to report
        if isinstance(genesis, dict) and "payload" in genesis:
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        archive = self.log_dir / f"audit_chain.legacy-v1-{stamp}.jsonl"
        digest = hashlib.sha256(self.log_file.read_bytes()).hexdigest()
        os.replace(self.log_file, archive)
        return {"file": archive.name, "sha256": digest}

    def _read_last_line(self) -> Optional[str]:
        """Last non-blank line, read from the end of the file (O(line length))."""
        with open(self.log_file, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            buf = b""
            while pos > 0:
                step = min(4096, pos)
                pos -= step
                f.seek(pos)
                buf = f.read(step) + buf
                stripped = buf.rstrip(b"\r\n \t")
                nl = stripped.rfind(b"\n")
                if nl != -1:
                    return stripped[nl + 1:].decode("utf-8")
            stripped = buf.strip()
            return stripped.decode("utf-8") if stripped else None

    def _get_last_entry(self) -> Dict[str, Any]:
        line = self._read_last_line()
        if not line:
            raise AuditIntegrityError("Audit chain is empty (genesis record missing).")
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as e:
            raise AuditIntegrityError(f"Audit chain last record is corrupt: {e}") from e
        if not isinstance(rec, dict) or "entry_hash" not in rec or "sequence" not in rec:
            raise AuditIntegrityError("Audit chain last record is malformed.")
        return rec

    # ------------------------------------------------------------------ public API
    def log_event(self, event_type: str, document_id: Optional[str], payload: Dict[str, Any],
                  user_id: Optional[str] = "SYSTEM") -> Dict[str, Any]:
        """Atomically appends an event to the hash chain."""
        # Normalise payload through JSON once so the stored and hashed forms are identical.
        payload_norm = json.loads(_canonical(payload))
        with self._lock, _FileLock(self.lock_file):
            last_entry = self._get_last_entry()
            record = {
                "sequence": int(last_entry["sequence"]) + 1,
                "timestamp": self._now(),
                "event_type": event_type,
                "document_id": document_id,
                "user_id": user_id,
                "previous_hash": last_entry["entry_hash"],
                "payload_hash": _sha256(_canonical(payload_norm)),
                "payload": payload_norm,
            }
            record["entry_hash"] = compute_entry_hash(record)
            line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
            # Make sure we start on a fresh line even if the file lacks a trailing newline.
            with open(self.log_file, "rb") as rf:
                rf.seek(0, os.SEEK_END)
                needs_nl = False
                if rf.tell() > 0:
                    rf.seek(-1, os.SEEK_END)
                    needs_nl = rf.read(1) != b"\n"
            with open(self.log_file, "a", encoding="utf-8", newline="\n") as f:
                f.write(("\n" if needs_nl else "") + line)
                f.flush()
                os.fsync(f.fileno())
        return record

    def verify_integrity_detailed(self) -> Dict[str, Any]:
        """
        Recomputes payload_hash, entry_hash and the previous_hash link for every record.
        Returns {"valid": bool, "records": n, "first_bad_sequence": int|None, "reason": str|None}.
        """
        def bad(seq, reason, n):
            return {"valid": False, "records": n, "first_bad_sequence": seq, "reason": reason}

        with self._lock, _FileLock(self.lock_file):
            with open(self.log_file, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()

        prev_hash = None
        expected_seq = 0
        count = 0
        for idx, line in enumerate(lines):
            if not line.strip():
                continue  # tolerate blank lines (e.g. trailing newlines)
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                return bad(expected_seq, f"unparsable record at line {idx + 1}", count)
            if not isinstance(rec, dict):
                return bad(expected_seq, f"malformed record at line {idx + 1}", count)
            seq = rec.get("sequence")
            if seq != expected_seq:
                return bad(expected_seq, f"sequence gap or reorder at line {idx + 1} (found {seq})", count)
            if "payload" not in rec or rec.get("payload_hash") != _sha256(_canonical(rec["payload"])):
                return bad(seq, "payload_hash mismatch", count)
            if rec.get("entry_hash") != compute_entry_hash(rec):
                return bad(seq, "entry_hash mismatch", count)
            if seq == 0:
                if rec.get("event_type") != "GENESIS" or rec.get("previous_hash") != GENESIS_PREVIOUS_HASH:
                    return bad(0, "invalid genesis record", count)
            elif rec.get("previous_hash") != prev_hash:
                return bad(seq, "previous_hash link broken", count)
            prev_hash = rec["entry_hash"]
            expected_seq += 1
            count += 1

        if count == 0:
            return bad(0, "empty chain", 0)
        return {"valid": True, "records": count, "first_bad_sequence": None, "reason": None}

    def verify_integrity(self) -> bool:
        return self.verify_integrity_detailed()["valid"]

    def read_records(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Parsed records (corrupt lines are returned as {'corrupt_line': n})."""
        out: List[Dict[str, Any]] = []
        with open(self.log_file, "r", encoding="utf-8") as f:
            for n, line in enumerate(f, start=1):
                if not line.strip():
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    out.append({"corrupt_line": n})
        return out[-limit:] if limit else out


_audit_instance = None
_audit_guard = threading.Lock()


def get_audit_logger():
    """File chain (default) or database chain (AUDIT_BACKEND=database, G7); same interface."""
    global _audit_instance
    with _audit_guard:
        if _audit_instance is None:
            if settings.AUDIT_BACKEND == "database":
                from src.audit.db_logger import DatabaseAuditLogger
                _audit_instance = DatabaseAuditLogger()
            else:
                _audit_instance = AuditLogger()
    return _audit_instance
