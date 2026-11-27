"""
Audit chain anchors (Phase H3; BR-032 tamper-evident audit, HIPAA 45 CFR 164.312(b) and (c)(1)).

The hash chain proves that no record was changed in place, but someone with full database rights
could replace the whole chain with a new, internally consistent one. An anchor is a copy of the
chain head kept where that person cannot write:

    {"chain_id": <genesis entry_hash>, "sequence": n, "entry_hash": <hash of record n>, "anchored_at": ...}

Anchors contain hashes, a sequence number and a time only: no PHI, no user names. They go to
AUDIT_ANCHOR_FILE (append-only JSONL; put it on another host, a WORM share or object storage with
object lock) and/or AUDIT_ANCHOR_WEBHOOK_URL (an internal SIEM / anchoring service), every
AUDIT_ANCHOR_INTERVAL_MINUTES. Verification checks that every anchored sequence is still in the
chain with the same hash and the same genesis, which catches rewrites and truncation.

    python -m src.audit.anchor export
    python -m src.audit.anchor verify [--anchors path]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.audit.logger import get_audit_logger
from src.config import settings

EVENT = "AUDIT_ANCHOR_EXPORTED"
_transport = None                    # tests inject httpx.MockTransport
_state: Dict[str, Any] = {}          # cached last successful export time (per process)
_guard = threading.Lock()


def _destinations() -> bool:
    return bool(settings.AUDIT_ANCHOR_FILE or settings.AUDIT_ANCHOR_WEBHOOK_URL)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def make_anchor(logger=None) -> Dict[str, Any]:
    lg = logger or get_audit_logger()
    records = lg.read_records()
    head = records[-1]
    return {"chain_id": records[0]["entry_hash"], "sequence": head["sequence"], "entry_hash": head["entry_hash"],
            "anchored_at": _now().isoformat().replace("+00:00", "Z")}


def _write_file(anchor: Dict[str, Any]) -> bool:
    path = Path(settings.AUDIT_ANCHOR_FILE)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(anchor, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return True
    except OSError:
        return False


def _post_webhook(anchor: Dict[str, Any]) -> bool:
    import httpx
    try:
        with httpx.Client(transport=_transport, timeout=10) as c:
            r = c.post(settings.AUDIT_ANCHOR_WEBHOOK_URL, json=anchor)
        return 200 <= r.status_code < 300
    except Exception:
        return False


def export_anchor(logger=None) -> Dict[str, Any]:
    """Export the current head to every configured destination, then audit the export."""
    lg = logger or get_audit_logger()
    with _guard:
        anchor = make_anchor(lg)
        delivered: Dict[str, bool] = {}
        if settings.AUDIT_ANCHOR_FILE:
            delivered["file"] = _write_file(anchor)
        if settings.AUDIT_ANCHOR_WEBHOOK_URL:
            delivered["webhook"] = _post_webhook(anchor)
        lg.log_event(EVENT, None, {"sequence": anchor["sequence"], "entry_hash": anchor["entry_hash"],
                                   "delivered": delivered})
        if delivered and any(delivered.values()):
            _state["last_success"] = _parse(anchor["anchored_at"])
        else:
            _state["last_failure"] = _parse(anchor["anchored_at"])
    return {"anchor": anchor, "delivered": delivered}


def _last_success(logger=None) -> Optional[datetime]:
    if "last_success" not in _state:
        lg = logger or get_audit_logger()
        _state["last_success"] = None
        for rec in reversed(lg.read_records()):
            if rec["event_type"] == EVENT and any(rec["payload"].get("delivered", {}).values()):
                _state["last_success"] = _parse(rec["timestamp"])
                break
    return _state["last_success"]


def is_due(now: Optional[datetime] = None) -> bool:
    if not _destinations():
        return False
    last = _last_success()
    return last is None or (now or _now()) - last >= timedelta(minutes=settings.AUDIT_ANCHOR_INTERVAL_MINUTES)


def alerts(now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Monitoring alert when no anchor has been delivered for two intervals (or never, after a failure)."""
    if not _destinations():
        return []
    now = now or _now()
    last = _last_success()
    overdue = timedelta(minutes=2 * settings.AUDIT_ANCHOR_INTERVAL_MINUTES)
    if (last is None and "last_failure" in _state) or (last is not None and now - last > overdue):
        return [{"type": "audit_anchor_overdue", "severity": "high",
                 "last_success": last.isoformat() if last else None,
                 "message": "The audit chain head has not been exported to its anchor destination; "
                            "check AUDIT_ANCHOR_FILE / AUDIT_ANCHOR_WEBHOOK_URL."}]
    return []


def read_anchors(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    p = Path(path or settings.AUDIT_ANCHOR_FILE)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def verify_anchors(path: Optional[Path] = None, logger=None) -> Dict[str, Any]:
    lg = logger or get_audit_logger()
    records = lg.read_records()
    chain = lg.verify_integrity_detailed()
    by_seq = {r["sequence"]: r["entry_hash"] for r in records}
    chain_id = records[0]["entry_hash"] if records else None
    anchors = read_anchors(path)
    problems = [] if chain["valid"] else [f"chain check failed: {chain['reason']} at {chain['first_bad_sequence']}"]
    for a in anchors:
        seq = a["sequence"]
        if a["chain_id"] != chain_id:
            problems.append(f"anchor {seq} ({a['anchored_at']}): chain_id differs, the chain was replaced")
        elif seq not in by_seq:
            problems.append(f"anchor {seq} ({a['anchored_at']}): sequence missing, the chain was truncated")
        elif by_seq[seq] != a["entry_hash"]:
            problems.append(f"anchor {seq} ({a['anchored_at']}): entry_hash differs, records were rewritten")
    return {"valid": not problems, "anchors_checked": len(anchors), "problems": problems, "chain": chain}


def start_scheduler(stop: threading.Event, check_seconds: float = 60.0) -> Optional[threading.Thread]:
    """Background thread for the API process; the standalone worker exports from its own loop."""
    if not _destinations():
        return None

    def loop():
        while not stop.is_set():
            try:
                if is_due():
                    export_anchor()
            except Exception:
                pass                                   # the overdue alert reports a persistent failure
            stop.wait(check_seconds)
    t = threading.Thread(target=loop, name="audit-anchor", daemon=True)
    t.start()
    return t


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.audit.anchor")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("export")
    v = sub.add_parser("verify")
    v.add_argument("--anchors", type=Path, default=None, help="anchor JSONL (default AUDIT_ANCHOR_FILE)")
    a = ap.parse_args(argv)
    if a.cmd == "export":
        if not _destinations():
            print("error: set AUDIT_ANCHOR_FILE or AUDIT_ANCHOR_WEBHOOK_URL", file=sys.stderr)
            sys.exit(2)
        out = export_anchor()
        print(json.dumps(out, indent=2))
        sys.exit(0 if any(out["delivered"].values()) else 1)
    if not (a.anchors or settings.AUDIT_ANCHOR_FILE):
        print("error: pass --anchors or set AUDIT_ANCHOR_FILE", file=sys.stderr)
        sys.exit(2)
    out = verify_anchors(a.anchors)
    print(json.dumps({k: out[k] for k in ("valid", "anchors_checked", "problems")}, indent=2))
    sys.exit(0 if out["valid"] else 1)


if __name__ == "__main__":
    main()
