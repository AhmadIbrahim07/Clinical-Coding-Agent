"""
Retention enforcement (F9, FSD §7 "retention per law").

    python -m src.storage.retention [--dry-run]

- RETENTION_RESULT_DAYS (0 = keep): documents received before the cutoff lose their result and OCR
  text (both contain document text); id, checksum, routing status and review history stay.
  Status becomes "purged"; the API answers 410 Gone for the content.
- RETENTION_RAW_DOCUMENT_DAYS (0 = keep): the original bytes and OCR crops of those documents are
  deleted from the write-once store, unless a document received after the cutoff (any tenant)
  still uses the same bytes (the store is content-addressed).
- The audit trail is never edited here. RETENTION_AUDIT_DAYS is a floor for how long it must be
  kept (production: 0 = keep, or at least six years); archiving old chain segments is a manual,
  verified export.
- Each run is audited with counts and the cutoffs only (no document text).
"""
from __future__ import annotations

import argparse
import json
from datetime import timedelta
from typing import Dict, List

from sqlalchemy import select, update

from src.audit.logger import get_audit_logger
from src.config import settings
from src.ocr.processor import DocumentIntakeResult
from src.storage.db import Document, session, utcnow
from src.storage.raw_store import RawStore


def _crops(ocr_json: str) -> List[str]:
    try:
        intake = DocumentIntakeResult.model_validate_json(ocr_json)
    except Exception:
        return []
    return [t.crop_id for t in intake.tokens if t.crop_id]


def purge(dry_run: bool = True, raw_store: RawStore = None) -> Dict:
    store = raw_store or RawStore()
    now = utcnow()
    report: Dict = {"dry_run": dry_run, "results_purged": [], "raw_objects_deleted": 0, "raw_objects_kept_shared": 0}
    res_days, raw_days = settings.RETENTION_RESULT_DAYS, settings.RETENTION_RAW_DOCUMENT_DAYS
    with session() as s:
        # raw first: the crop list lives in ocr_json, which the result purge clears
        if raw_days > 0:
            cutoff = now - timedelta(days=raw_days)
            report["raw_cutoff"] = cutoff.isoformat()
            old = list(s.scalars(select(Document).where(Document.received_at < cutoff)))
            recent = {d.sha256 for d in s.scalars(select(Document).where(Document.received_at >= cutoff))}
            seen = set()
            for d in old:
                objects = [d.sha256] + (_crops(d.ocr_json) if d.ocr_json else [])
                for sha in objects:
                    if sha in seen:
                        continue
                    seen.add(sha)
                    if sha in recent:
                        report["raw_objects_kept_shared"] += 1
                    elif store.exists(sha):
                        report["raw_objects_deleted"] += 1
                        if not dry_run:
                            store.delete(sha)
        if res_days > 0:
            cutoff = now - timedelta(days=res_days)
            report["result_cutoff"] = cutoff.isoformat()
            old = list(s.scalars(select(Document).where(Document.received_at < cutoff, Document.status != "purged")))
            report["results_purged"] = [d.id for d in old]
            if not dry_run and old:
                s.execute(update(Document).where(Document.id.in_([d.id for d in old]))
                          .values(result_json=None, ocr_json=None, status="purged"))
        if not dry_run:
            s.commit()
    if not dry_run and (report["results_purged"] or report["raw_objects_deleted"]):
        get_audit_logger().log_event("RETENTION_PURGE", None, {
            "documents_purged": len(report["results_purged"]), "raw_objects_deleted": report["raw_objects_deleted"],
            "raw_objects_kept_shared": report["raw_objects_kept_shared"], "result_cutoff": report.get("result_cutoff"),
            "raw_cutoff": report.get("raw_cutoff")}, user_id="system:retention")
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.storage.retention")
    ap.add_argument("--dry-run", action="store_true", help="report what would be purged; change nothing")
    a = ap.parse_args(argv)
    r = purge(dry_run=a.dry_run)
    print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in r.items()}, indent=2))


if __name__ == "__main__":
    main()
